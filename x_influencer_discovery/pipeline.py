from __future__ import annotations

import asyncio
import inspect
import logging
import signal
import uuid
from dataclasses import dataclass, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any
from zoneinfo import ZoneInfo

from .browser import PlaywrightFetcher
from .config import Settings
from .discovery import discover_public_candidates, enqueue_public_candidates
from .embeddings import LocalEmbeddingMatcher
from .evaluation import evaluate_candidate
from .extractors import extract_x_profile_from_html
from .llm import ArticleLinkFilter, ProfileClassifier
from .local_classifier import LocalProfileClassifier
from .models import XProfile
from .storage import open_company_candidate_store, save_json
from .queueing import DurableProfileQueue, ReceivedProfileMessage, normalize_profile_url
from .worker_lock import ExclusiveLocalXWorkerLock
from .x_post_search import XPostSearcher, enqueue_x_search_results
from .x_profile_posts import RecentPostMarkupError, XRecentPostFetcher, recent_activity_from_posts

logger = logging.getLogger(__name__)
SYDNEY_TIMEZONE = ZoneInfo("Australia/Sydney")

# An authenticated X web session can begin returning a blank HTTP-200 shell
# after sustained profile/timeline requests. One short retry handles ordinary
# hydration. Failed work then redrives immediately to the DLQ rather than
# monopolising the one X worker with a long per-profile cooldown.
_TRANSIENT_X_FETCH_ATTEMPTS = 2
_TRANSIENT_X_RETRY_DELAYS_SECONDS = (5.0,)
_RETRYABLE_PROFILE_FETCH_STATUSES = {"profile_identity_mismatch", "fetch_timeout", "fetch_failed"}


class GracefulShutdownRequested(RuntimeError):
    """Raised after an operator-requested stop has released transient resources."""

    def __init__(self, signal_name: str):
        self.signal_name = signal_name
        super().__init__(f"received {signal_name}")


class PendingQueueWorkError(RuntimeError):
    """Raised when a fresh discovery command would consume unfinished work."""


def _safe_filename(query: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", query.lower()).strip("_") or "query"


def _log_funnel(stages: list[tuple[str, int]], limit: int) -> None:
    chain = " → ".join(f"{count} {name}" for name, count in stages)
    logger.debug("funnel: %s → limit %d", chain, limit)


@dataclass(frozen=True)
class FetchedProfile:
    """One sequential browser outcome for transient queue work."""

    profile: XProfile | None
    recent_posts: list[dict[str, Any]]
    technical_error: str | None = None
    immediate_retry: bool = False


class XFetchOutcomeReport:
    """Keep a compact, per-run operational funnel outside MongoDB."""

    def __init__(self, company_name: str, log_dir: Path, *, refresh_after_hours: int = 24):
        self.company_name = company_name
        self.log_dir = log_dir
        self.refresh_after_hours = refresh_after_hours
        self.run_id = uuid.uuid4().hex[:12]
        self.started_at = datetime.now(SYDNEY_TIMEZONE)
        self._source_urls = {"x_post": set(), "public_search": set()}
        self._fresh_handles: set[str] = set()
        self._rejections: dict[str, set[str]] = {}
        self._low_scores: dict[str, float] = {}
        self._eligible: dict[str, tuple[int, float]] = {}
        self._retries: dict[tuple[str, str], None] = {}
        self.last_batch_tripped_x_access_circuit_breaker = False

    @staticmethod
    def _error_key(stage: str, reason: str) -> str:
        compact_reason = " ".join(str(reason).split()) or "unknown_technical_error"
        return compact_reason if stage == "fetch" else f"{stage}: {compact_reason}"

    @staticmethod
    def _handle(profile_url: str) -> str:
        return normalize_profile_url(profile_url).rsplit("/", 1)[-1].lower()

    @staticmethod
    def _handle_entry(handle: str, **fields: Any) -> dict[str, Any]:
        """Attach the canonical X URL to every handle-level report item."""
        return {"handle": handle, "handle_url": f"https://x.com/{handle}", **fields}

    def record_discovered(self, source: str, profile_url: str) -> None:
        if source not in self._source_urls:
            raise ValueError(f"unknown discovery source: {source}")
        self._source_urls[source].add(self._handle(profile_url))

    def record_fresh_skip(self, profile_url: str) -> None:
        self._fresh_handles.add(self._handle(profile_url))

    def record_rejection(self, profile_url: str, reason: str) -> None:
        self._rejections.setdefault(self._handle(profile_url), set()).add(reason or "unknown")

    def record_low_score(self, profile_url: str, hybrid_relevance: float) -> None:
        self._low_scores[self._handle(profile_url)] = hybrid_relevance

    def record_eligible(self, profile_url: str, *, final_score: int, hybrid_relevance: float) -> None:
        self._eligible[self._handle(profile_url)] = (final_score, hybrid_relevance)

    def record_failure(self, profile_url: str | None, *, stage: str, reason: str) -> None:
        if not profile_url:
            return
        error_key = self._error_key(stage, reason)
        self._retries[(self._handle(profile_url), error_key)] = None

    def record_deferred(self, profile_url: str) -> None:
        self._retries[(self._handle(profile_url), "deferred_for_manual_resume")] = None

    def discovery_counts(self) -> dict[str, int]:
        """Return source-unique discovery counts for the console summary."""
        x_handles = self._source_urls["x_post"]
        public_handles = self._source_urls["public_search"]
        return {
            "total_unique_handles": len(x_handles | public_handles),
            "unique_from_x_post": len(x_handles),
            "unique_from_public_search": len(public_handles),
            "found_by_both_sources": len(x_handles & public_handles),
        }

    @property
    def fresh_skip_count(self) -> int:
        return len(self._fresh_handles)

    def finish_receive_batch(self, *, circuit_breaker_tripped: bool) -> None:
        self.last_batch_tripped_x_access_circuit_breaker = circuit_breaker_tripped

    def write(self, *, status: str) -> Path:
        ended_at = datetime.now(SYDNEY_TIMEZONE)
        path = self.log_dir / (
            f"{_safe_filename(self.company_name)}-"
            f"{ended_at.strftime('%Y%m%dT%H%M%S%z')}-{self.run_id}-x-fetch-report.json"
        )
        discovery = self.discovery_counts()
        save_json(
            {
                "status": status,
                "company": self.company_name,
                "started_at": self.started_at.isoformat(),
                "ended_at": ended_at.isoformat(),
                "discovery": discovery,
                "skipped_existing_fresh": {
                    "freshness_window_hours": self.refresh_after_hours,
                    "count": len(self._fresh_handles),
                    "handles": [
                        self._handle_entry(handle)
                        for handle in sorted(self._fresh_handles)
                    ],
                },
                "rejected": {
                    "count": len(self._rejections),
                    "handles": [
                        self._handle_entry(handle, reason=reason)
                        for handle, reasons in sorted(self._rejections.items())
                        for reason in sorted(reasons)
                    ],
                },
                "evaluated": {
                    "low_score": [
                        self._handle_entry(handle, hybrid_relevance=round(score, 4))
                        for handle, score in sorted(self._low_scores.items())
                    ],
                    "eligible": [
                        self._handle_entry(
                            handle,
                            final_score=final_score,
                            hybrid_relevance=round(hybrid_relevance, 4),
                        )
                        for handle, (final_score, hybrid_relevance) in sorted(self._eligible.items())
                    ],
                },
                "retry": {
                    "count": len(self._retries),
                    "handles": [
                        self._handle_entry(handle, reason=reason)
                        for handle, reason in sorted(self._retries)
                    ],
                },
            },
            path,
        )
        return path


class RunMetrics:
    """Operational run counters kept outside the permanent candidate schema."""

    def __init__(self):
        self.sources: dict[str, int] = {}
        self.degraded_sources: set[str] = set()
        # ``submitted`` is producer-side truth: a successful SQS send.  It is
        # intentionally distinct from ``received``, which counts deliveries
        # and can grow above submissions when SQS redrives a technical error.
        self.queue = {"submitted": 0, "received": 0, "deleted": 0, "retried": 0}
        self.processing = {"fetched": 0, "evaluated": 0}
        self.eligibility = {"passed": 0, "rejected": 0}
        self.leaderboard = {"inserted": 0, "updated": 0}
        self.snowball = {"submitted": 0, "following_incomplete": 0}

    def record_discovery(self, source: str, *, sent: int, degraded: bool = False) -> None:
        self.sources[source] = self.sources.get(source, 0) + sent
        self.queue["submitted"] += sent
        if degraded:
            self.degraded_sources.add(source)

    def add_batch(self, stats: dict[str, int]) -> None:
        for key in self.queue:
            self.queue[key] += stats.get(key, 0)
        self.processing["fetched"] += stats.get("fetched", 0)
        self.processing["evaluated"] += stats.get("eligible", 0) + stats.get("ineligible", 0)
        self.eligibility["passed"] += stats.get("eligible", 0)
        self.eligibility["rejected"] += stats.get("ineligible", 0)
        for key in self.leaderboard:
            self.leaderboard[key] += stats.get(key, 0)
        self.snowball["submitted"] += stats.get("snowball_submitted", 0)
        self.snowball["following_incomplete"] += stats.get("following_incomplete", 0)
        if stats.get("snowball_failed", 0):
            self.degraded_sources.add("snowball")

    def record_snowball(self, *, sent: int, incomplete_following: bool = False) -> None:
        self.snowball["submitted"] += sent
        self.snowball["following_incomplete"] += int(incomplete_following)

    def report(self, *, queue_depth: int, dead_letter_depth: int = 0) -> dict[str, Any]:
        return {
            "sources": dict(self.sources),
            "degraded_sources": sorted(self.degraded_sources),
            "queue": {**self.queue, "remaining_depth": queue_depth, "dead_letter_depth": dead_letter_depth},
            "processing": dict(self.processing),
            "eligibility": dict(self.eligibility),
            "leaderboard": dict(self.leaderboard),
            "snowball": dict(self.snowball),
        }


class _FreshProfileSubmissionQueue:
    """Apply the eligible-candidate refresh policy before a new queue send.

    The wrapper deliberately delegates every consumer operation to the durable
    queue. It only intercepts source submissions, so a message already in SQS
    is always fetched and evaluated by the worker.
    """

    def __init__(
        self,
        queue: Any,
        candidate_store: Any,
        *,
        refresh_after_hours: int,
        outcome_report: XFetchOutcomeReport | None = None,
    ):
        self._queue = queue
        self._candidate_store = candidate_store
        self._refresh_after_hours = refresh_after_hours
        self._checked_urls: set[str] = set()
        self._fresh_urls: set[str] = set()
        self._outcome_report = outcome_report

    def __getattr__(self, name: str) -> Any:
        return getattr(self._queue, name)

    def send(self, value: str) -> bool:
        """Submit an X or public-discovery URL unless its record is fresh."""
        return self._submit(value, snowball=False)

    def send_snowball(self, value: str) -> bool:
        """Apply the same policy to relationship-discovery URLs."""
        return self._submit(value, snowball=True)

    def _submit(self, value: str, *, snowball: bool) -> bool:
        profile_url = normalize_profile_url(value)
        if profile_url in self._fresh_urls:
            return False
        if profile_url not in self._checked_urls:
            self._checked_urls.add(profile_url)
            is_fresh = getattr(self._candidate_store, "is_fresh", None)
            if callable(is_fresh):
                try:
                    fresh_candidate = bool(is_fresh(
                        profile_url,
                        refresh_after_hours=self._refresh_after_hours,
                    ))
                except Exception as exc:
                    # A transient Mongo lookup failure must not discard newly
                    # discovered work. Send normally and surface the problem.
                    logger.warning(
                        "candidate freshness check failed before queue submission for %s: %s; submitting normally",
                        profile_url,
                        exc,
                    )
                else:
                    if fresh_candidate:
                        self._fresh_urls.add(profile_url)
                        if self._outcome_report is not None:
                            self._outcome_report.record_fresh_skip(profile_url)
                        return False
        send = self._queue.send_snowball if snowball else self._queue.send
        return bool(send(profile_url))


def _log_candidate_decision(profile: XProfile, result: Any) -> None:
    """Log one handle's final business decision without content or secrets."""
    relevance_calculated = result.reason in {None, "relevance_below_minimum"}
    relevance = result.relevance
    if result.score is None:
        logger.info(
            "handle=@%s state=completed outcome=rejected reason=%s followers=%s "
            "lexical=%s semantic=%s hybrid=%s",
            profile.handle,
            result.reason,
            profile.followers.estimated,
            f"{relevance['lexical_overlap']:.4f}" if relevance_calculated else "n/a",
            f"{relevance['semantic_similarity']:.4f}" if relevance_calculated else "n/a",
            f"{relevance['hybrid_relevance']:.4f}" if relevance_calculated else "n/a",
        )
        return

    score = result.score.score_breakdown
    logger.info(
        "handle=@%s state=scoring_completed followers=%s lexical=%.4f semantic=%.4f hybrid=%.4f "
        "final_score=%d score_components={topic_relevance:%d,frequently_appeared:%d,followers:%d,recent_activity:%d,engagement:%d}",
        profile.handle,
        profile.followers.estimated,
        relevance["lexical_overlap"],
        relevance["semantic_similarity"],
        relevance["hybrid_relevance"],
        score.total,
        score.topic_relevance,
        score.frequently_appeared,
        score.followers,
        score.recent_activity,
        score.engagement,
    )


def _log_batch_summary(batch_number: int, stats: dict[str, int], rejection_reasons: dict[str, int]) -> None:
    evaluated = stats["eligible"] + stats["ineligible"]
    logger.info(
        "==================== batch %d completed received=%d fetched=%d evaluated=%d eligible=%d rejected=%d retried=%d "
        "acknowledged=%d inserted=%d updated=%d rejection_reasons=%s ====================",
        batch_number,
        stats["received"],
        stats["fetched"],
        evaluated,
        stats["eligible"],
        stats["ineligible"],
        stats["retried"],
        stats["deleted"],
        stats["inserted"],
        stats["updated"],
        dict(sorted(rejection_reasons.items())),
    )


class SequentialProfileWorker:
    """Fetch one X profile and its recent posts at a time.

    No parallel browser calls are made by this worker. The queue consumer owns
    the sequencing, so an authenticated X session never has multiple active
    profile actions.
    """

    def __init__(self, settings: Settings):
        # Profile metadata is deliberately read without the authenticated
        # session. This is how ver1 obtained the public profile surface and it
        # lets X return a meaningful 404 for a removed account instead of
        # masking it as an empty authenticated ``Profile / X`` shell. Recent
        # post activity still uses the one authenticated, sequential session
        # below.
        self.settings = settings
        self.profile_fetcher = PlaywrightFetcher(
            headless=settings.headless, x_session=None, timeout_ms=12_000
        )
        self.post_fetcher = XRecentPostFetcher(
            settings.headless, settings.x_session, timeout_ms=12_000
        )

    async def fetch(self, profile_url: str) -> FetchedProfile:
        requested_handle = profile_url.rsplit("/", 1)[-1]
        page = None
        for attempt in range(1, _TRANSIENT_X_FETCH_ATTEMPTS + 1):
            logger.info("handle=@%s state=fetch_started attempt=%d/%d", requested_handle, attempt, _TRANSIENT_X_FETCH_ATTEMPTS)
            page = await self.profile_fetcher.fetch_one(profile_url)
            if page.html and page.status == "ok":
                break
            logger.warning(
                "handle=@%s state=fetch_failed attempt=%d/%d reason=%s",
                requested_handle, attempt, _TRANSIENT_X_FETCH_ATTEMPTS, page.error or page.status,
            )
            if page.status not in _RETRYABLE_PROFILE_FETCH_STATUSES or attempt == _TRANSIENT_X_FETCH_ATTEMPTS:
                break
            await self._retry_delay("profile", profile_url, attempt, page.error or page.status)

        assert page is not None
        if not page.html or page.status != "ok":
            return FetchedProfile(
                None,
                [],
                technical_error=page.error or page.status,
                immediate_retry=page.status == "profile_not_found",
            )
        handle = profile_url.rsplit("/", 1)[-1]
        try:
            profile = extract_x_profile_from_html(handle, page.html, rendered_surface=page.profile_surface)
        except Exception as exc:
            return FetchedProfile(None, [], technical_error=f"profile_parse_failed: {exc}")
        if profile.source_status != "ok":
            return FetchedProfile(None, [], technical_error=profile.error or profile.source_status)
        posts = None
        timeline_profile_surface = None
        last_post_error: Exception | None = None
        for attempt in range(1, _TRANSIENT_X_FETCH_ATTEMPTS + 1):
            try:
                logger.info("handle=@%s state=timeline_fetch_started attempt=%d/%d", profile.handle, attempt, _TRANSIENT_X_FETCH_ATTEMPTS)
                fetch_with_surface = getattr(self.post_fetcher, "fetch_one_with_profile_surface", None)
                if callable(fetch_with_surface):
                    posts, timeline_profile_surface = await fetch_with_surface(profile.handle, posts_per_profile=5)
                else:
                    posts = await self.post_fetcher.fetch_one(profile.handle, posts_per_profile=5)
                break
            except (RecentPostMarkupError, TimeoutError) as exc:
                last_post_error = exc
                logger.warning(
                    "handle=@%s state=timeline_fetch_failed attempt=%d/%d reason=%s",
                    profile.handle, attempt, _TRANSIENT_X_FETCH_ATTEMPTS, exc,
                )
                if attempt == _TRANSIENT_X_FETCH_ATTEMPTS:
                    break
                await self._retry_delay("timeline", profile.profile_url, attempt, str(exc))
            except Exception as exc:
                return FetchedProfile(None, [], technical_error=f"recent_posts_failed: {exc}")
        if posts is None:
            assert last_post_error is not None
            return FetchedProfile(None, [], technical_error=f"recent_posts_failed: {last_post_error}")
        if timeline_profile_surface is not None:
            # Keep public-fetch identity and counts authoritative. The
            # authenticated timeline is a narrowly scoped fallback for fields
            # that its page actually renders (normally the profile bio).
            profile = replace(
                profile,
                bio=profile.bio or timeline_profile_surface.bio,
                profile_img_url=profile.profile_img_url or timeline_profile_surface.profile_img_url,
            )
        logger.info(
            "handle=@%s state=fetch_completed followers=%s recent_posts=%d",
            profile.handle, profile.followers.estimated, len(posts),
        )
        return FetchedProfile(profile, posts)

    async def _retry_delay(self, stage: str, profile_url: str, attempt: int, reason: str) -> None:
        """Retry one known transient X surface with a new browser context.

        The fast-fail policy permits only this one short, local retry. If it
        also fails, the same SQS delivery is released immediately for DLQ
        redrive; no later delivery performs another X fetch for that URL.
        """
        logger.info(
            "handle=@%s state=%s_retry_scheduled attempt=%d/%d delay_seconds=%s reason=%s",
            profile_url.rsplit("/", 1)[-1],
            "fetch" if stage == "profile" else "timeline_fetch",
            attempt + 1,
            _TRANSIENT_X_FETCH_ATTEMPTS,
            _TRANSIENT_X_RETRY_DELAYS_SECONDS[min(attempt - 1, len(_TRANSIENT_X_RETRY_DELAYS_SECONDS) - 1)],
            reason,
        )
        delay_index = min(attempt - 1, len(_TRANSIENT_X_RETRY_DELAYS_SECONDS) - 1)
        await asyncio.sleep(_TRANSIENT_X_RETRY_DELAYS_SECONDS[delay_index])

    async def fetch_relationships(
        self,
        handle: str,
        related_terms: list[str],
        following_max_scrolls: int,
    ) -> Any:
        return await self.post_fetcher.fetch_relationships(
            handle,
            related_terms,
            following_max_scrolls,
        )


class _BatchVisibilityHeartbeat:
    """Renew every unacknowledged delivery while a receive batch is processed."""

    def __init__(self, queue: Any, messages: list[ReceivedProfileMessage]):
        self._extend_visibility = getattr(queue, "extend_visibility", None)
        self._active = {
            message.receipt_handle: message
            for message in messages
            if message.profile_url and not message.parse_error
        }
        timeout = max(60, int(getattr(queue, "visibility_timeout_seconds", 900)))
        self._interval_seconds = max(
            0.01,
            float(getattr(queue, "visibility_heartbeat_seconds", max(30, min(300, timeout // 2)))),
        )
        self._task: asyncio.Task[None] | None = None

    async def start(self) -> None:
        if self._extend_visibility is None or not self._active:
            return
        await self._renew_all()
        self._task = asyncio.create_task(self._run())

    async def stop(self) -> None:
        if self._task is None:
            return
        self._task.cancel()
        await asyncio.gather(self._task, return_exceptions=True)
        self._task = None

    def release(self, message: ReceivedProfileMessage) -> None:
        self._active.pop(message.receipt_handle, None)

    async def _run(self) -> None:
        while self._active:
            await asyncio.sleep(self._interval_seconds)
            await self._renew_all()

    async def _renew_all(self) -> None:
        assert self._extend_visibility is not None
        for message in list(self._active.values()):
            try:
                result = self._extend_visibility(message)
                if inspect.isawaitable(result):
                    await result
            except Exception as exc:
                # The current work remains idempotent; retain the message and
                # make a missed lease renewal visible for operational review.
                logger.warning("could not extend queue visibility for %s: %s", message.profile_url, exc)


async def _fetch_profile(worker: Any, message: ReceivedProfileMessage) -> FetchedProfile:
    assert message.profile_url is not None
    return await worker.fetch(message.profile_url)


async def consume_profile_batch(
    queue: Any,
    worker: Any,
    classifier: Any,
    embedding_matcher: Any,
    candidate_store: Any,
    *,
    related_terms: list[str],
    company_name: str,
    company_domain: str | None,
    settings: Settings,
    handled_profile_urls: set[str] | None = None,
    outcome_report: XFetchOutcomeReport | None = None,
    batch_number: int = 1,
) -> dict[str, int]:
    """Consume one SQS receive batch with delayed acknowledgement semantics."""
    messages: list[ReceivedProfileMessage] = queue.receive()
    if messages:
        logger.info("==================== batch %d started received=%d ====================", batch_number, len(messages))
    heartbeat = _BatchVisibilityHeartbeat(queue, messages)
    await heartbeat.start()
    try:
        stats = await _consume_received_profile_batch(
            queue,
            worker,
            classifier,
            embedding_matcher,
            candidate_store,
            messages=messages,
            heartbeat=heartbeat,
            related_terms=related_terms,
            company_name=company_name,
            company_domain=company_domain,
            settings=settings,
            handled_profile_urls=handled_profile_urls if handled_profile_urls is not None else set(),
            outcome_report=outcome_report,
        )
        if messages:
            _log_batch_summary(batch_number, stats, {})
        return stats
    finally:
        await heartbeat.stop()


async def _consume_received_profile_batch(
    queue: Any,
    worker: Any,
    classifier: Any,
    embedding_matcher: Any,
    candidate_store: Any,
    *,
    messages: list[ReceivedProfileMessage],
    heartbeat: _BatchVisibilityHeartbeat,
    related_terms: list[str],
    company_name: str,
    company_domain: str | None,
    settings: Settings,
    handled_profile_urls: set[str],
    outcome_report: XFetchOutcomeReport | None,
) -> dict[str, int]:
    stats = {
        "received": len(messages), "fetched": 0, "retried": 0,
        "eligible": 0, "ineligible": 0, "inserted": 0, "updated": 0, "deleted": 0,
    }
    rejection_reasons: dict[str, int] = {}
    all_messages_are_first_delivery_x_work = bool(messages) and all(
        message.profile_url and not message.parse_error and message.receive_count == 1
        for message in messages
    )
    consecutive_x_fetch_failures = 0
    circuit_breaker_tripped = False
    circuit_breaker_deferral_failed = False
    deferred_profile_urls: set[str] = set()

    async def release_for_fast_fail(
        deliveries: list[ReceivedProfileMessage], *, profile_url: str | None, stage: str, reason: str,
    ) -> bool:
        """Yield failed work to SQS redrive without another application retry."""
        if outcome_report is not None:
            outcome_report.record_failure(profile_url, stage=stage, reason=reason)
        release = getattr(queue, "release_for_retry", None)
        if not callable(release):
            logger.warning(
                "candidate fast-fail could not release profile_url=%s stage=%s reason=%s",
                profile_url, stage, reason,
            )
            return False
        try:
            for delivery in deliveries:
                result = release(delivery)
                if inspect.isawaitable(result):
                    await result
                heartbeat.release(delivery)
            logger.warning(
                "handle=@%s state=released_for_dlq stage=%s reason=%s",
                profile_url.rsplit("/", 1)[-1] if profile_url else "unknown", stage, reason,
            )
            return True
        except Exception as exc:
            logger.warning(
                "candidate fast-fail could not release profile_url=%s stage=%s: %s",
                profile_url, stage, exc,
            )
            return False

    async def defer_for_manual_resume(
        deliveries: list[ReceivedProfileMessage], *, profile_url: str,
    ) -> bool:
        """Replace untouched deliveries before the circuit breaker stops.

        The queue adapter sends the replacement before acknowledging the
        received copy.  If that handoff cannot complete, this batch keeps
        processing rather than stopping and risking an unprocessed URL being
        redriven directly to the DLQ under the one-delivery policy.
        """
        defer = getattr(queue, "defer_for_manual_resume", None)
        if not callable(defer):
            logger.warning(
                "X-access circuit breaker could not defer profile_url=%s; continuing this batch safely",
                profile_url,
            )
            return False
        try:
            for delivery in deliveries:
                result = defer(delivery)
                if inspect.isawaitable(result):
                    result = await result
                if result is False:
                    raise RuntimeError("queue did not confirm manual-resume deferral")
                if outcome_report is not None:
                    outcome_report.record_deferred(profile_url)
                heartbeat.release(delivery)
                stats["deleted"] += 1
            logger.warning(
                "handle=@%s state=deferred_for_manual_resume",
                profile_url.rsplit("/", 1)[-1],
            )
            return True
        except Exception as exc:
            logger.warning(
                "X-access circuit breaker could not defer profile_url=%s; continuing this batch safely: %s",
                profile_url,
                exc,
            )
            return False

    delivery_groups: dict[str, list[ReceivedProfileMessage]] = {}
    for message in messages:
        if not message.profile_url or message.parse_error:
            reason = message.parse_error or "missing_profile_url"
            logger.warning("candidate fast-fail stage=queue_message reason=%s", reason)
            await release_for_fast_fail([message], profile_url=message.profile_url, stage="queue_message", reason=reason)
            stats["retried"] += 1
            continue
        if message.receive_count > settings.sqs_max_receive_count:
            await release_for_fast_fail(
                [message], profile_url=message.profile_url, stage="redrive_pending", reason="receive_limit_exceeded",
            )
            stats["retried"] += 1
            continue
        delivery_groups.setdefault(message.profile_url, []).append(message)

    delivery_items = list(delivery_groups.items())

    async def maybe_trip_x_access_circuit_breaker(index: int) -> bool:
        """Stop after three consecutive X failures once later URLs are safe."""
        nonlocal circuit_breaker_tripped, circuit_breaker_deferral_failed
        nonlocal consecutive_x_fetch_failures
        if (
            not all_messages_are_first_delivery_x_work
            or circuit_breaker_deferral_failed
        ):
            return False
        consecutive_x_fetch_failures += 1
        if consecutive_x_fetch_failures < settings.x_access_failure_streak_limit:
            return False
        for deferred_url, deferred_deliveries in delivery_items[index + 1:]:
            if deferred_url in deferred_profile_urls:
                continue
            if not await defer_for_manual_resume(deferred_deliveries, profile_url=deferred_url):
                circuit_breaker_deferral_failed = True
                return False
            deferred_profile_urls.add(deferred_url)
        circuit_breaker_tripped = True
        return True

    fetched: list[tuple[list[ReceivedProfileMessage], FetchedProfile]] = []
    for index, (profile_url, deliveries) in enumerate(delivery_items):
        if profile_url in deferred_profile_urls:
            continue
        if profile_url in handled_profile_urls:
            consecutive_x_fetch_failures = 0
            try:
                for delivery in deliveries:
                    queue.acknowledge(delivery)
                    heartbeat.release(delivery)
                    stats["deleted"] += 1
                logger.debug("acknowledged already-handled duplicate delivery for %s", profile_url)
            except Exception as exc:
                logger.warning("duplicate delivery for %s could not be acknowledged and will redrive: %s", profile_url, exc)
                await release_for_fast_fail(deliveries, profile_url=profile_url, stage="acknowledge_duplicate", reason=str(exc))
                stats["retried"] += len(deliveries)
            continue
        message = deliveries[0]
        try:
            outcome = await _fetch_profile(worker, message)
        except Exception as exc:
            logger.warning("profile fetch fast-fail for %s: %s", profile_url, exc)
            released = await release_for_fast_fail(deliveries, profile_url=profile_url, stage="fetch", reason=str(exc))
            stats["retried"] += len(deliveries)
            if released:
                if await maybe_trip_x_access_circuit_breaker(index):
                    break
            continue
        if outcome.technical_error or outcome.profile is None:
            logger.warning(
                "candidate fast-fail profile_url=%s stage=fetch reason=%s",
                profile_url,
                outcome.technical_error or "profile_missing",
            )
            released = await release_for_fast_fail(
                deliveries,
                profile_url=profile_url,
                stage="fetch",
                reason=outcome.technical_error or "profile_missing",
            )
            stats["retried"] += len(deliveries)
            if released:
                if await maybe_trip_x_access_circuit_breaker(index):
                    break
            continue
        consecutive_x_fetch_failures = 0
        stats["fetched"] += 1
        fetched.append((deliveries, outcome))
    if outcome_report is not None:
        outcome_report.finish_receive_batch(
            circuit_breaker_tripped=circuit_breaker_tripped,
        )
    if not fetched:
        return stats

    profiles = [outcome.profile for _, outcome in fetched]
    assert all(profile is not None for profile in profiles)
    profiles = [profile for profile in profiles if profile is not None]
    try:
        for profile in profiles:
            logger.info("handle=@%s state=classification_started", profile.handle)
        labels = await asyncio.to_thread(classifier.classify_profiles, profiles) if classifier else {
            profile.handle.lower(): "person_name" for profile in profiles
        }
        if not isinstance(labels, dict):
            raise RuntimeError("name classification did not return a handle-to-label mapping")
        for profile in profiles:
            label = labels.get(profile.handle.lower())
            if label:
                logger.info("handle=@%s state=classification_completed label=%s", profile.handle, label)
    except Exception as exc:
        logger.warning(
            "candidate batch fast-fail stage=classification handles=%s reason=%s",
            [profile.handle for profile in profiles],
            exc,
        )
        for deliveries, outcome in fetched:
            await release_for_fast_fail(
                deliveries,
                profile_url=outcome.profile.profile_url if outcome.profile else None,
                stage="classification",
                reason=str(exc),
            )
        stats["retried"] += sum(len(deliveries) for deliveries, _ in fetched)
        return stats

    unresolved = [
        (deliveries, outcome)
        for deliveries, outcome in fetched
        if outcome.profile is not None and not labels.get(outcome.profile.handle.lower())
    ]
    if unresolved:
        unresolved_handles = [outcome.profile.handle for _, outcome in unresolved if outcome.profile is not None]
        logger.warning(
            "candidate fast-fail stage=classification_missing handles=%s reason=name classification did not produce a result",
            unresolved_handles,
        )
        for deliveries, outcome in unresolved:
            await release_for_fast_fail(
                deliveries,
                profile_url=outcome.profile.profile_url if outcome.profile else None,
                stage="classification_missing",
                reason="name classification did not produce a result",
            )
        stats["retried"] += sum(len(deliveries) for deliveries, _ in unresolved)
        fetched = [item for item in fetched if item not in unresolved]
        profiles = [outcome.profile for _, outcome in fetched if outcome.profile is not None]
    if not fetched:
        return stats

    try:
        documents = {
            profile.handle.lower(): _ranking_document(profile, outcome.recent_posts)
            for _, outcome in fetched
            for profile in [outcome.profile]
            if profile is not None
        }
        semantic_method = getattr(embedding_matcher, "strict_document_similarities", None)
        if semantic_method is None:
            semantic_method = embedding_matcher.document_similarities
        semantic = await asyncio.to_thread(
            semantic_method,
            settings.company_summary,
            documents,
            batch_size=settings.embedding_batch_size,
        )
    except Exception as exc:
        logger.warning(
            "candidate batch fast-fail stage=classification_or_embedding handles=%s reason=%s",
            [profile.handle for profile in profiles],
            exc,
        )
        for deliveries, outcome in fetched:
            await release_for_fast_fail(
                deliveries,
                profile_url=outcome.profile.profile_url if outcome.profile else None,
                stage="embedding",
                reason=str(exc),
            )
        stats["retried"] += sum(len(deliveries) for deliveries, _ in fetched)
        return stats

    for deliveries, outcome in fetched:
        message = deliveries[0]
        profile = outcome.profile
        assert profile is not None and message.profile_url is not None
        try:
            logger.info("handle=@%s state=evaluation_started", profile.handle)
            result = evaluate_candidate(
                profile,
                outcome.recent_posts,
                related_terms=related_terms,
                company_summary=settings.company_summary or "",
                minimum_followers=settings.minimum_followers,
                minimum_relevance_score=settings.minimum_relevance_score,
                company_name=company_name,
                company_domain=company_domain,
                account_label=labels[profile.handle.lower()],
                semantic_similarity=semantic.get(profile.handle.lower()),
                appearance_count=queue.appearance_count(message.profile_url),
            )
            _log_candidate_decision(profile, result)
            if result.eligible:
                assert result.score is not None
                operation = candidate_store.upsert(
                    profile, outcome.recent_posts, final_score=result.score.score_breakdown.total
                )
                stats["eligible"] += 1
                stats[operation] += 1
                logger.info("handle=@%s state=persisted operation=%s", profile.handle, operation)
                logger.info("handle=@%s state=completed outcome=eligible", profile.handle)
                if outcome_report is not None:
                    outcome_report.record_eligible(
                        profile.profile_url,
                        final_score=result.score.score_breakdown.total,
                        hybrid_relevance=result.relevance["hybrid_relevance"],
                    )
                if (
                    settings.enable_snowball
                    and result.relevance["hybrid_relevance"] >= settings.good_hybrid_relevance_threshold
                ):
                    try:
                        relationships = await worker.fetch_relationships(
                            profile.handle,
                            related_terms,
                            settings.following_max_scrolls,
                        )
                        source_url = normalize_profile_url(profile.profile_url)
                        sent = 0
                        send_snowball = getattr(queue, "send_snowball", queue.send)
                        for relationship_url in relationships.profile_urls:
                            normalized_url = normalize_profile_url(relationship_url)
                            if normalized_url != source_url:
                                sent += int(send_snowball(normalized_url))
                        stats["snowball_submitted"] = stats.get("snowball_submitted", 0) + sent
                        stats["following_incomplete"] = stats.get("following_incomplete", 0) + int(
                            relationships.following_incomplete
                        )
                    except Exception as exc:
                        # Expansion is opt-in best-effort work. Its failure must
                        # not redrive an already persisted parent candidate.
                        logger.warning("snowball expansion failed for %s: %s", message.profile_url, exc)
                        stats["snowball_failed"] = stats.get("snowball_failed", 0) + 1
            else:
                candidate_store.delete(message.profile_url)
                stats["ineligible"] += 1
                reason = result.reason or "unknown"
                rejection_reasons[reason] = rejection_reasons.get(reason, 0) + 1
                if outcome_report is not None:
                    if reason == "relevance_below_minimum":
                        outcome_report.record_low_score(
                            profile.profile_url,
                            result.relevance["hybrid_relevance"],
                        )
                    else:
                        outcome_report.record_rejection(profile.profile_url, reason)
            handled_profile_urls.add(message.profile_url)
            for delivery in deliveries:
                queue.acknowledge(delivery)
                heartbeat.release(delivery)
                stats["deleted"] += 1
        except Exception as exc:
            logger.warning("candidate fast-fail profile_url=%s stage=evaluate_or_persist reason=%s", message.profile_url, exc)
            await release_for_fast_fail(
                deliveries,
                profile_url=message.profile_url,
                stage="evaluate_or_persist",
                reason=str(exc),
            )
            stats["retried"] += len(deliveries)
    return stats


def _validate_durable_inputs(
    query: str,
    n: int,
    settings: Settings,
    company_name: str | None,
    company_domain: str | None,
    related_terms: list[str] | None,
) -> tuple[str, list[str]]:
    query = " ".join(query.split())
    if not query:
        raise ValueError("query must not be empty")
    if n < 1:
        raise ValueError("n must be at least 1")
    if not company_name or not company_name.strip():
        raise ValueError("company name is required")
    if not company_domain or not company_domain.strip():
        raise ValueError("company domain is required")
    if not settings.company_summary or not settings.company_summary.strip():
        raise ValueError("company summary is required")
    if not settings.embedding_enabled:
        raise ValueError("EMBEDDING_ENABLED must be true for durable discovery")
    terms = [" ".join(term.split()) for term in related_terms or [] if str(term).strip()]
    if not terms:
        raise ValueError("at least one explicit related term is required")
    return query, list(dict.fromkeys(terms))


def _classifier_for(settings: Settings) -> Any:
    if settings.classification_backend == "local":
        return LocalProfileClassifier(settings.local_classifier_model, settings.local_classifier_device)
    if settings.classification_backend == "openai":
        return ProfileClassifier(settings.openai_api_key, settings.openai_model)
    raise ValueError("CLASSIFICATION_BACKEND must be local or openai for durable discovery")


async def produce_x_discovery(
    queue: Any,
    searcher: Any,
    related_terms: list[str],
    *,
    language: str,
    authors_per_query: int,
    max_scrolls_per_query: int,
    outcome_report: XFetchOutcomeReport | None = None,
) -> tuple[int, bool]:
    """Run every X Latest term sequentially and send normalized author URLs."""
    try:
        lanes = await searcher.search(
            related_terms,
            language=language,
            authors_per_query=authors_per_query,
            max_scrolls_per_query=max_scrolls_per_query,
        )
    except Exception as exc:
        logger.warning("X Latest discovery degraded: %s", exc)
        return 0, True
    try:
        return enqueue_x_search_results(
            queue,
            lanes,
            related_terms,
            on_discovered=(
                (lambda profile_url: outcome_report.record_discovered("x_post", profile_url))
                if outcome_report is not None else None
            ),
        ), bool(getattr(searcher, "failed_terms", set()))
    except Exception as exc:
        logger.warning("Could not enqueue X-discovered profiles: %s", exc)
        return 0, True


async def produce_public_discovery(
    queue: Any,
    fetcher: Any,
    related_terms: list[str],
    *,
    candidates_per_article: int,
    article_filter: Any | None,
    outcome_report: XFetchOutcomeReport | None = None,
) -> tuple[int, bool]:
    """Run public article discovery independently and submit to the common queue."""
    try:
        candidates = await discover_public_candidates(
            related_terms,
            fetcher,
            candidates_per_article=candidates_per_article,
            article_filter=article_filter,
        )
    except Exception as exc:
        logger.warning("Public discovery degraded while X discovery continues: %s", exc)
        return 0, True
    try:
        degraded = bool(
            getattr(candidates, "failed_queries", ())
            or getattr(candidates, "failed_article_urls", ())
        )
        return enqueue_public_candidates(
            queue,
            candidates,
            on_discovered=(
                (lambda profile_url: outcome_report.record_discovered("public_search", profile_url))
                if outcome_report is not None else None
            ),
        ), degraded
    except Exception as exc:
        logger.warning("Could not enqueue public-discovered profiles: %s", exc)
        return 0, True


async def _run_durable_with_store(
    query: str,
    n: int,
    settings: Settings,
    *,
    company_name: str,
    company_domain: str,
    related_terms: list[str],
    candidate_store: Any,
    queue: Any,
    worker: Any | None = None,
    classifier: Any | None = None,
    embedding_matcher: Any | None = None,
    x_searcher: Any | None = None,
    public_fetcher: Any | None = None,
    article_filter: Any | None = None,
    produce_discovery: bool = True,
    outcome_report: XFetchOutcomeReport | None = None,
) -> dict[str, Any]:
    metrics = RunMetrics()
    if produce_discovery:
        pending_depth = queue.depth()
        if pending_depth > 0:
            raise PendingQueueWorkError(
                f"company queue has {pending_depth} unfinished message(s); run the same command with --resume first"
            )
    begin_run = getattr(queue, "begin_run", None)
    if callable(begin_run):
        reset_result = begin_run()
        if inspect.isawaitable(reset_result):
            await reset_result
    submission_queue = _FreshProfileSubmissionQueue(
        queue,
        candidate_store,
        refresh_after_hours=settings.profile_refresh_after_hours,
        outcome_report=outcome_report,
    )
    if produce_discovery:
        x_sent, x_degraded = await produce_x_discovery(
            submission_queue,
            x_searcher or XPostSearcher(settings.headless, settings.x_session),
            related_terms,
            language="en",
            authors_per_query=settings.x_authors_per_query,
            max_scrolls_per_query=settings.x_max_scrolls_per_query,
            outcome_report=outcome_report,
        )
        metrics.record_discovery("x_post", sent=x_sent, degraded=x_degraded)
        public_sent, public_degraded = await produce_public_discovery(
            submission_queue,
            public_fetcher or PlaywrightFetcher(settings.headless, timeout_ms=12_000),
            related_terms,
            candidates_per_article=settings.public_candidates_per_article,
            article_filter=article_filter if article_filter is not None else ArticleLinkFilter(settings.openai_api_key, settings.openai_model),
            outcome_report=outcome_report,
        )
        metrics.record_discovery("public", sent=public_sent, degraded=public_degraded)
        if outcome_report is not None:
            discovery = outcome_report.discovery_counts()
            logger.info(
                "discovery completed total_unique_handles=%d x_post=%d public_search=%d found_by_both_sources=%d",
                discovery["total_unique_handles"],
                discovery["unique_from_x_post"],
                discovery["unique_from_public_search"],
                discovery["found_by_both_sources"],
            )
            logger.info(
                "queue submission completed queued=%d skipped_existing_fresh=%d freshness_window_hours=%d",
                metrics.queue["submitted"],
                outcome_report.fresh_skip_count,
                settings.profile_refresh_after_hours,
            )

    worker = worker or SequentialProfileWorker(settings)
    classifier = classifier or _classifier_for(settings)
    embedding_matcher = embedding_matcher or LocalEmbeddingMatcher(settings.embedding_enabled, settings.embedding_model)
    handled_profile_urls: set[str] = set()
    run_status = "completed"
    batch_number = 0
    while True:
        batch_number += 1
        batch = await consume_profile_batch(
            submission_queue,
            worker,
            classifier,
            embedding_matcher,
            candidate_store,
            related_terms=related_terms,
            company_name=company_name,
            company_domain=company_domain,
            settings=settings,
            handled_profile_urls=handled_profile_urls,
            outcome_report=outcome_report,
            batch_number=batch_number,
        )
        metrics.add_batch(batch)
        if outcome_report is not None and outcome_report.last_batch_tripped_x_access_circuit_breaker:
            logger.error(
                "X-access circuit breaker: %d consecutive first-delivery X-fetch failures; "
                "later received URLs were deferred for manual --resume; stopping before another batch",
                settings.x_access_failure_streak_limit,
            )
            run_status = "stopped_x_access_errors"
            break
        if not batch["received"]:
            remaining_depth = queue.depth()
            if remaining_depth <= 0:
                break
            logger.debug(
                "queue idle: remaining_depth=%d; waiting %ds for temporarily invisible retry work",
                remaining_depth,
                settings.sqs_idle_poll_seconds,
            )
            await asyncio.sleep(settings.sqs_idle_poll_seconds)

    report = metrics.report(
        queue_depth=queue.depth(),
        dead_letter_depth=queue.dead_letter_depth() if hasattr(queue, "dead_letter_depth") else 0,
    )
    logger.debug("durable discovery metrics: %s", report)
    return {
        "status": run_status,
        "query": query,
        "company": company_name,
        "platform": "X",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "results": candidate_store.leaderboard(limit=n),
        "metrics": report,
    }


async def run_durable_pipeline(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None = None,
    *,
    company_name: str | None = None,
    company_domain: str | None = None,
    related_terms: list[str] | None = None,
    candidate_store: Any | None = None,
    queue: Any | None = None,
    **dependencies: Any,
) -> dict[str, Any]:
    query, terms = _validate_durable_inputs(query, n, settings, company_name, company_domain, related_terms)
    assert company_name is not None and company_domain is not None
    outcome_report = XFetchOutcomeReport(
        company_name,
        settings.x_fetch_log_dir,
        refresh_after_hours=settings.profile_refresh_after_hours,
    )
    output: dict[str, Any] | None = None
    report_status = "failed"
    worker_lock = dependencies.pop("worker_lock", None) or ExclusiveLocalXWorkerLock(settings.x_worker_lock_path)
    try:
        with worker_lock:
            queue = queue or DurableProfileQueue.from_settings(settings, company_name)
            if candidate_store is not None:
                output = await _run_durable_with_store(
                    query, n, settings, company_name=company_name, company_domain=company_domain,
                    related_terms=terms, candidate_store=candidate_store, queue=queue,
                    outcome_report=outcome_report, **dependencies,
                )
            else:
                if not settings.mongodb_url:
                    raise ValueError("MONGODB_URL is required for durable company leaderboard persistence")
                with open_company_candidate_store(settings.mongodb_url, company_name) as store:
                    output = await _run_durable_with_store(
                        query, n, settings, company_name=company_name, company_domain=company_domain,
                        related_terms=terms, candidate_store=store, queue=queue,
                        outcome_report=outcome_report, **dependencies,
                    )
            assert output is not None
            report_status = output["status"]
    except asyncio.CancelledError:
        report_status = "interrupted"
        raise
    finally:
        try:
            report_path = outcome_report.write(status=report_status)
            logger.debug("X-fetch outcome report saved: %s", report_path)
        except Exception:
            logger.exception("could not save X-fetch outcome report")
            report_path = None
    assert output is not None
    if report_path is not None:
        output["x_fetch_report"] = str(report_path)
    path = output_path or settings.data_dir / f"{_safe_filename(query)}_x_influencers.json"
    save_json(output, path)
    return output


def evaluate_and_persist_profiles(
    profiles: list[XProfile],
    recent_posts_by_handle: dict[str, list[dict[str, Any]]],
    classification_labels: dict[str, str],
    semantic_similarities: dict[str, float],
    *,
    related_terms: list[str],
    company_name: str,
    company_domain: str | None,
    settings: Settings,
    candidate_store: Any,
    appearance_counts: dict[str, int] | None = None,
) -> dict[str, int]:
    """Evaluate a fixture or fetched batch and persist only eligible profiles.

    ``candidate_store`` is deliberately a tiny interface (``upsert`` and
    ``leaderboard``) so this boundary is testable with a fake and reusable by
    the durable queue consumer.
    """
    if not settings.company_summary:
        raise ValueError("company summary is required for candidate evaluation")
    counts = {"eligible": 0, "ineligible": 0, "inserted": 0, "updated": 0}
    for profile in profiles:
        handle = profile.handle.lower()
        result = evaluate_candidate(
            profile,
            recent_posts_by_handle.get(handle, []),
            related_terms=related_terms,
            company_summary=settings.company_summary,
            minimum_followers=settings.minimum_followers,
            minimum_relevance_score=settings.minimum_relevance_score,
            company_name=company_name,
            company_domain=company_domain,
            account_label=classification_labels.get(handle),
            semantic_similarity=semantic_similarities.get(handle),
            appearance_count=(appearance_counts or {}).get(handle, 0),
        )
        if not result.eligible:
            candidate_store.delete(profile.profile_url)
            counts["ineligible"] += 1
            continue
        counts["eligible"] += 1
        assert result.score is not None
        operation = candidate_store.upsert(
            profile,
            recent_posts_by_handle.get(handle, []),
            final_score=result.score.score_breakdown.total,
        )
        counts[operation] += 1
    return counts


async def run_pipeline(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None = None,
    **request: Any,
) -> dict[str, Any]:
    """Public runtime entry point for the durable queue-backed pipeline."""
    return await run_durable_pipeline(query, n, settings, output_path, **request)


async def _run_with_shutdown_signals(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None,
    request: dict[str, Any],
) -> dict[str, Any]:
    """Cancel the active run on an operator stop so normal cleanup can execute.

    ``SIGTERM`` otherwise ends a Python process immediately. Cancelling the
    coroutine instead lets browser contexts, SQS visibility heartbeats, and
    worker-lock context managers unwind. A received-but-unacknowledged queue
    message is deliberately left for SQS redelivery.
    """
    loop = asyncio.get_running_loop()
    task = asyncio.current_task()
    assert task is not None
    requested_signal: signal.Signals | None = None
    registered_signals: list[signal.Signals] = []

    def request_shutdown(received_signal: signal.Signals) -> None:
        nonlocal requested_signal
        if requested_signal is None:
            requested_signal = received_signal
            logger.info(
                "received %s; stopping safely after releasing browser and worker resources",
                received_signal.name,
            )
        task.cancel()

    for received_signal in (signal.SIGINT, signal.SIGTERM):
        try:
            loop.add_signal_handler(received_signal, request_shutdown, received_signal)
        except (NotImplementedError, RuntimeError):
            # The CLI's KeyboardInterrupt handling remains a safe fallback on
            # platforms whose event loop does not support signal callbacks.
            continue
        registered_signals.append(received_signal)

    try:
        return await run_pipeline(query, n, settings, output_path, **request)
    except asyncio.CancelledError:
        if requested_signal is None:
            raise
        raise GracefulShutdownRequested(requested_signal.name) from None
    finally:
        for received_signal in registered_signals:
            loop.remove_signal_handler(received_signal)


def run(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None = None,
    **request: Any,
) -> dict[str, Any]:
    return asyncio.run(_run_with_shutdown_signals(query, n, settings, output_path, request))


def _dedupe_posts(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    output = []
    seen = set()
    for post in posts:
        key = post.get("url") or (post.get("created_at"), str(post.get("text") or "")[:80])
        if key in seen:
            continue
        seen.add(key)
        output.append(post)
    return output


def _ranking_document(profile: XProfile, posts: list[dict[str, Any]]) -> str:
    sample = _latest_five_posts(posts)
    post_text = " ".join(str(post.get("text") or "") for post in sample)
    return f"{profile.bio or ''} {post_text}".strip()


def _latest_five_posts(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    non_pinned = [post for post in _dedupe_posts(posts) if not post.get("is_pinned")]
    return sorted(
        non_pinned,
        key=lambda post: str(post.get("created_at") or post.get("posted_at") or ""),
        reverse=True,
    )[:5]
