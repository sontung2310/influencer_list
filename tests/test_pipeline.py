from datetime import datetime, timezone
import asyncio
import json
import logging
import time

import pytest

from x_influencer_discovery.evaluation import evaluate_candidate
from x_influencer_discovery.models import CountValue, XProfile
from x_influencer_discovery.config import Settings
import x_influencer_discovery.pipeline as pipeline_module
from x_influencer_discovery.pipeline import evaluate_and_persist_profiles
from x_influencer_discovery.browser import FetchResult
from x_influencer_discovery.pipeline import FetchedProfile, PendingQueueWorkError, RunMetrics, SequentialProfileWorker, consume_profile_batch, produce_public_discovery, produce_x_discovery, run_durable_pipeline
from x_influencer_discovery.queueing import ReceivedProfileMessage
from x_influencer_discovery.extractors import SnowballRelationships
from x_influencer_discovery.x_profile_posts import XFollowingRateLimitError
from x_influencer_discovery.worker_lock import ExclusiveLocalXWorkerLock, XWorkerLockUnavailableError


def _profile(**overrides):
    values = {
        "name": "Jane Doe",
        "handle": "janedoe",
        "profile_url": "https://x.com/janedoe",
        "bio": "Marketing automation strategist",
        "followers": CountValue("12K", 12_000),
    }
    values.update(overrides)
    if "profile_url" not in overrides:
        values["profile_url"] = f"https://x.com/{values['handle']}"
    return XProfile(**values)


def _current_posts():
    return [{"text": "Marketing automation strategy", "created_at": "2026-08-20T00:00:00+00:00"}]


def _profile_html() -> str:
    return """
    <title>Jane Doe (@janedoe) / X</title>
    <meta property="og:description" content="Marketing automation strategist.">
    <div class="font-bold">12K</div><div>Followers</div>
    """


def test_worker_retries_a_transient_profile_shell_with_a_fresh_browser(monkeypatch, caplog):
    class ProfileFetcher:
        def __init__(self):
            self.calls = 0

        async def fetch_one(self, url):
            self.calls += 1
            if self.calls == 1:
                return FetchResult(url=url, html=None, status="profile_identity_mismatch", error="Unexpected response: profile_identity_mismatch")
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        async def fetch_one(self, _handle, posts_per_profile):
            assert posts_per_profile == 5
            return _current_posts()

    monkeypatch.setattr("x_influencer_discovery.pipeline._TRANSIENT_X_RETRY_DELAYS_SECONDS", (0, 0))
    caplog.set_level(logging.INFO, logger="x_influencer_discovery.pipeline")
    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    outcome = asyncio.run(worker.fetch("https://x.com/janedoe"))

    assert outcome.technical_error is None
    assert outcome.profile is not None
    assert worker.profile_fetcher.calls == 2
    assert "handle=@janedoe state=fetch_failed attempt=1/2" in caplog.text
    assert "handle=@janedoe state=fetch_retry_scheduled attempt=2/2 delay_seconds=0" in caplog.text


def test_worker_uses_authenticated_profile_and_timeline_reads():
    settings = Settings(x_session="auth_token=example")
    worker = SequentialProfileWorker(settings)

    assert worker.profile_fetcher.x_session == "auth_token=example"
    assert worker.post_fetcher.x_session == "auth_token=example"


def test_worker_marks_a_verified_missing_profile_for_immediate_sqs_retry():
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(
                url=url,
                html=None,
                status="profile_not_found",
                error="Unexpected response: profile_not_found",
                http_status=404,
            )

    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()

    outcome = asyncio.run(worker.fetch("https://x.com/missing"))

    assert outcome.profile is None
    assert outcome.technical_error == "Unexpected response: profile_not_found"
    assert outcome.immediate_retry is True


def test_worker_fills_a_publicly_missing_bio_from_the_successful_timeline_surface():
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        async def fetch_one_with_profile_surface(self, _handle, posts_per_profile):
            from x_influencer_discovery.models import RenderedProfileSurface
            assert posts_per_profile == 5
            return _current_posts(), RenderedProfileSurface(
                bio="Marketing automation strategist.",
                profile_img_url="https://pbs.twimg.com/profile_images/jane.jpg",
            )

    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    outcome = asyncio.run(worker.fetch("https://x.com/janedoe"))

    assert outcome.technical_error is None
    assert outcome.profile is not None
    assert outcome.profile.bio == "Marketing automation strategist."
    assert outcome.profile.profile_img_url == "https://pbs.twimg.com/profile_images/jane.jpg"


def test_worker_retries_an_unhydrated_timeline_once(monkeypatch, caplog):
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        def __init__(self):
            self.calls = 0

        async def fetch_one(self, _handle, posts_per_profile):
            self.calls += 1
            if self.calls == 1:
                from x_influencer_discovery.x_profile_posts import RecentPostMarkupError
                raise RecentPostMarkupError("timeline markup contains no tweet articles")
            return _current_posts()

    monkeypatch.setattr("x_influencer_discovery.pipeline._TRANSIENT_X_RETRY_DELAYS_SECONDS", (0, 0))
    caplog.set_level(logging.INFO, logger="x_influencer_discovery.pipeline")
    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    outcome = asyncio.run(worker.fetch("https://x.com/janedoe"))

    assert outcome.technical_error is None
    assert outcome.recent_posts == _current_posts()
    assert worker.post_fetcher.calls == 2
    assert "handle=@janedoe state=timeline_fetch_failed attempt=1/2" in caplog.text
    assert "handle=@janedoe state=timeline_fetch_retry_scheduled attempt=2/2 delay_seconds=0" in caplog.text


def test_worker_paces_between_different_handles_but_not_same_handle_retry(monkeypatch, caplog):
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        async def fetch_one(self, _handle, posts_per_profile):
            return _current_posts()

    delays = []

    async def fake_sleep(seconds):
        delays.append(seconds)

    monkeypatch.setattr(pipeline_module.asyncio, "sleep", fake_sleep)
    monkeypatch.setattr(pipeline_module.random, "uniform", lambda _minimum, _maximum: 4.0)
    caplog.set_level(logging.INFO, logger="x_influencer_discovery.pipeline")
    worker = SequentialProfileWorker(
        Settings(
            x_handle_delay_min_seconds=3,
            x_handle_delay_max_seconds=6,
        )
    )
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    async def run():
        await worker.wait_before_handle("https://x.com/janedoe")
        await worker.wait_before_handle("https://x.com/janedoe")
        await worker.wait_before_handle("https://x.com/john_doe")

    asyncio.run(run())

    assert delays == [4.0]
    assert "X handle pacing: waiting 4.00s before @john_doe" in caplog.text


def test_worker_hands_access_error_shell_to_batch_recovery_without_immediate_retry():
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        def __init__(self):
            self.calls = 0

        async def fetch_one(self, _handle, posts_per_profile):
            self.calls += 1
            raise pipeline_module.XAccessShellRecoveryRequired(
                "timeline markup contains no tweet articles [surface_state=access_or_error_shell]"
            )

    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    with pytest.raises(pipeline_module.XAccessShellRecoveryRequired):
        asyncio.run(worker.fetch("https://x.com/janedoe"))

    assert worker.post_fetcher.calls == 1


def test_pipeline_reopens_context_and_retries_access_error_shell_after_cooldown(monkeypatch, caplog):
    events = []
    wait_for_timeouts = []

    class Worker:
        def __init__(self):
            self.calls = 0

        async def fetch(self, _url):
            self.calls += 1
            if self.calls == 1:
                raise pipeline_module.XAccessShellRecoveryRequired(
                    "timeline markup contains no tweet articles [surface_state=access_or_error_shell]"
                )
            return FetchedProfile(_profile(), _current_posts())

        async def close_batch_context(self):
            events.append("closed")

        async def open_batch_context(self):
            events.append("opened")

    async def run():
        monkeypatch.setattr(pipeline_module, "_X_ACCESS_SHELL_COOLDOWN_SECONDS", 300)
        monkeypatch.setattr(pipeline_module.asyncio, "sleep", fake_sleep)
        monkeypatch.setattr(pipeline_module.asyncio, "wait_for", fake_wait_for)
        return await pipeline_module._fetch_profile_with_access_shell_recovery(
            Worker(), ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1), Settings()
        )

    async def fake_sleep(seconds):
        events.append(("slept", seconds))

    async def fake_wait_for(awaitable, timeout):
        wait_for_timeouts.append(timeout)
        return await awaitable

    caplog.set_level(logging.INFO, logger="x_influencer_discovery.pipeline")
    outcome = asyncio.run(run())

    assert outcome.profile is not None
    assert events == ["closed", ("slept", 300), "opened"]
    assert wait_for_timeouts == [30, 30]
    assert "====== Get rate limiting, cooling for 5 minutes then try again ======" in caplog.text
    assert "state=access_shell_recovery_started attempt=2/2" in caplog.text


def test_worker_fast_fails_after_two_transient_timeline_attempts(monkeypatch):
    class ProfileFetcher:
        async def fetch_one(self, url):
            return FetchResult(url=url, html=_profile_html(), status="ok")

    class PostFetcher:
        def __init__(self):
            self.calls = 0

        async def fetch_one(self, _handle, posts_per_profile):
            self.calls += 1
            from x_influencer_discovery.x_profile_posts import RecentPostMarkupError
            raise RecentPostMarkupError("timeline markup contains no tweet articles")

    monkeypatch.setattr("x_influencer_discovery.pipeline._TRANSIENT_X_RETRY_DELAYS_SECONDS", (0,))
    worker = SequentialProfileWorker(Settings())
    worker.profile_fetcher = ProfileFetcher()
    worker.post_fetcher = PostFetcher()

    outcome = asyncio.run(worker.fetch("https://x.com/janedoe"))

    assert outcome.profile is None
    assert outcome.technical_error == "recent_posts_failed: timeline markup contains no tweet articles"
    assert worker.post_fetcher.calls == 2


def test_evaluator_accepts_an_eligible_individual_and_calculates_a_stable_score():
    result = evaluate_candidate(
        _profile(),
        _current_posts(),
        related_terms=["marketing", "marketing automation"],
        company_summary="Marketing strategy company",
        minimum_followers=10_000,
        minimum_relevance_score=0.20,
        account_label="person_name",
        semantic_similarity=0.2,
        appearance_count=2,
        current_year=2026,
    )

    assert result.eligible is True
    assert result.reason is None
    assert result.score is not None
    assert result.relevance["hybrid_relevance"] >= 0.20


def test_evaluator_rejects_business_outcomes_in_the_required_order():
    current_posts = _current_posts()
    common = {
        "related_terms": ["marketing"],
        "company_summary": "Marketing company",
        "minimum_followers": 10_000,
        "minimum_relevance_score": 0.20,
        "current_year": 2026,
    }

    assert evaluate_candidate(_profile(source_status="fetch_failed"), current_posts, **common).reason == "profile_fetch_failed"
    assert evaluate_candidate(_profile(handle="marketingeye"), current_posts, company_name="Marketing Eye", **common).reason == "requesting_company"
    assert evaluate_candidate(_profile(), current_posts, account_label="company_name", **common).reason == "company_or_organisation"
    assert evaluate_candidate(_profile(followers=CountValue(None, 99)), current_posts, **common).reason == "followers_below_minimum"
    assert evaluate_candidate(_profile(), [], **common).reason == "no_current_year_post"
    assert evaluate_candidate(
        _profile(bio="Travel writer"),
        [{"text": "Travel diary", "created_at": "2026-08-20T00:00:00+00:00"}],
        **common,
    ).reason == "relevance_below_minimum"


def test_evaluator_excludes_a_short_requesting_company_handle():
    result = evaluate_candidate(
        _profile(handle="acme"),
        _current_posts(),
        related_terms=["marketing"],
        company_summary="Marketing company",
        minimum_followers=10_000,
        minimum_relevance_score=0.20,
        company_name="Acme",
        company_domain="acme.com",
        account_label="person_name",
        current_year=2026,
    )

    assert result.reason == "requesting_company"


def test_evaluator_score_does_not_depend_on_other_candidates_in_a_batch():
    kwargs = {
        "related_terms": ["marketing", "marketing automation"],
        "company_summary": "Marketing strategy company",
        "minimum_followers": 10_000,
        "minimum_relevance_score": 0.20,
        "semantic_similarity": 0.2,
        "current_year": 2026,
    }
    alone = evaluate_candidate(_profile(), _current_posts(), **kwargs)
    _irrelevant = evaluate_candidate(_profile(handle="travel", bio="Travel writer"), _current_posts(), **kwargs)
    repeated = evaluate_candidate(_profile(), _current_posts(), **kwargs)

    assert alone.score.score_breakdown.total == repeated.score.score_breakdown.total


def test_pipeline_evaluation_persists_only_eligible_current_candidates():
    class FakeStore:
        def __init__(self):
            self.calls = []
            self.deleted = []

        def upsert(self, profile, posts, *, final_score):
            self.calls.append((profile.handle, posts, final_score))
            return "inserted"

        def delete(self, profile_url):
            self.deleted.append(profile_url)
            return False

    store = FakeStore()
    stats = evaluate_and_persist_profiles(
        [_profile(), _profile(handle="travel", bio="Travel writer")],
        {
            "janedoe": _current_posts(),
            "travel": [{"text": "Travel diary", "created_at": "2026-08-20T00:00:00+00:00"}],
        },
        {"janedoe": "person_name", "travel": "person_name"},
        {"janedoe": 0.2, "travel": -1.0},
        related_terms=["marketing", "marketing automation"],
        company_name="Acme",
        company_domain="acme.com",
        settings=Settings(company_summary="Marketing strategy company"),
        candidate_store=store,
    )

    assert stats == {"eligible": 1, "ineligible": 1, "inserted": 1, "updated": 0}
    assert store.calls[0][0] == "janedoe"
    assert store.deleted == ["https://x.com/travel"]


def test_consumer_fetches_sequentially_batches_classification_and_acknowledges_only_handled_outcomes(caplog):
    class FakeQueue:
        def __init__(self):
            self.messages = [
                ReceivedProfileMessage("https://x.com/janedoe", "good", "1", 1),
                ReceivedProfileMessage("https://x.com/broken", "broken", "2", 1),
            ]
            self.acknowledged = []
            self.released = []

        def receive(self):
            return self.messages

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class FakeWorker:
        def __init__(self):
            self.urls = []
            self.context_events = []

        def batch_context(self):
            worker = self

            class Context:
                async def __aenter__(self):
                    worker.context_events.append("opened")

                async def __aexit__(self, *_args):
                    worker.context_events.append("closed")

            return Context()

        async def fetch(self, url):
            self.urls.append(url)
            if url.endswith("broken"):
                return FetchedProfile(None, [], technical_error="changed_markup")
            return FetchedProfile(_profile(), _current_posts())

    class FakeClassifier:
        def __init__(self):
            self.batches = []

        def classify_profiles(self, profiles):
            self.batches.append([profile.handle for profile in profiles])
            return {"janedoe": "person_name"}

    class FakeMatcher:
        def document_similarities(self, summary, documents, *, batch_size):
            assert summary == "Marketing strategy company"
            assert list(documents) == ["janedoe"]
            return {"janedoe": 0.2}

    class FakeStore:
        def __init__(self):
            self.calls = []

        def upsert(self, profile, posts, *, final_score):
            self.calls.append((profile, posts, final_score))
            return "inserted"

    queue = FakeQueue()
    worker = FakeWorker()
    classifier = FakeClassifier()
    store = FakeStore()
    caplog.set_level(logging.INFO, logger="x_influencer_discovery.pipeline")
    stats = __import__("asyncio").run(consume_profile_batch(
        queue,
        worker,
        classifier,
        FakeMatcher(),
        store,
        related_terms=["marketing", "marketing automation"],
        company_name="Acme",
        company_domain="acme.com",
        settings=Settings(company_summary="Marketing strategy company", embedding_batch_size=10),
    ))

    assert worker.urls == ["https://x.com/janedoe", "https://x.com/broken"]
    assert worker.context_events == ["opened", "closed"]
    assert classifier.batches == [["janedoe"]]
    assert queue.acknowledged == ["good"]
    assert queue.released == ["broken"]
    assert stats == {"received": 2, "fetched": 1, "retried": 1, "eligible": 1, "ineligible": 0, "inserted": 1, "updated": 0, "deleted": 1}
    assert "batch 1 started received=2" in caplog.text
    assert "handle=@broken state=released_for_dlq stage=fetch reason=changed_markup" in caplog.text
    assert "handle=@janedoe state=classification_started" in caplog.text
    assert "handle=@janedoe state=classification_completed label=person_name" in caplog.text
    assert "handle=@janedoe state=scoring_completed" in caplog.text
    assert "handle=@janedoe state=persisted operation=inserted" in caplog.text
    assert "handle=@janedoe state=completed outcome=eligible" in caplog.text
    assert "batch 1 completed received=2 fetched=1 evaluated=1 eligible=1 rejected=0 retried=1" in caplog.text


def test_consumer_processes_an_already_queued_profile_without_a_freshness_lookup():
    class Queue:
        def __init__(self):
            self.acknowledged = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, profiles):
            return {profile.handle: "person_name" for profile in profiles}

    class Matcher:
        def document_similarities(self, _summary, documents, *, batch_size):
            return {handle: 0.2 for handle in documents}

    class Store:
        def is_fresh(self, *_args, **_kwargs):
            raise AssertionError("the consumer must not perform a freshness lookup")

        def upsert(self, _profile, _posts, *, final_score):
            return "inserted"

    queue, worker, store = Queue(), Worker(), Store()
    stats = asyncio.run(consume_profile_batch(
        queue, worker, Classifier(), Matcher(), store,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert worker.urls == ["https://x.com/janedoe"]
    assert queue.acknowledged == ["receipt"]
    assert stats == {"received": 1, "fetched": 1, "retried": 0, "eligible": 1, "ineligible": 0, "inserted": 1, "updated": 0, "deleted": 1}


def test_fresh_profile_submission_skips_x_public_and_snowball_sends_once_per_url():
    class Queue:
        def __init__(self):
            self.sent = []
            self.snowball_sent = []

        def send(self, url):
            self.sent.append(url)
            return True

        def send_snowball(self, url):
            self.snowball_sent.append(url)
            return True

    class Store:
        def __init__(self):
            self.checked = []

        def is_fresh(self, profile_url, *, refresh_after_hours):
            self.checked.append((profile_url, refresh_after_hours))
            return True

    queue, store = Queue(), Store()
    submitting_queue = pipeline_module._FreshProfileSubmissionQueue(queue, store, refresh_after_hours=24)

    assert submitting_queue.send("https://twitter.com/JaneDoe") is False
    assert submitting_queue.send("https://x.com/janedoe") is False
    assert submitting_queue.send_snowball("https://x.com/JaneDoe") is False

    assert store.checked == [("https://x.com/janedoe", 24)]
    assert queue.sent == []
    assert queue.snowball_sent == []


def test_operational_report_records_the_full_handle_funnel(tmp_path):
    report = pipeline_module.XFetchOutcomeReport("Marketing Eye", tmp_path, refresh_after_hours=24)
    report.record_discovered("x_post", "https://x.com/FromX")
    report.record_discovered("x_post", "https://twitter.com/Shared")
    report.record_discovered("public_search", "https://x.com/shared")
    report.record_discovered("public_search", "https://x.com/FromPublic")
    report.record_fresh_skip("https://x.com/fromx")
    report.record_rejection("https://x.com/brand", "company_or_organisation")
    report.record_low_score("https://x.com/weak", 0.14321)
    report.record_eligible("https://x.com/expert", final_score=44, hybrid_relevance=0.61234)
    report.record_failure("https://x.com/broken", stage="fetch", reason="profile_identity_mismatch")
    report.record_deferred("https://x.com/later")

    payload = json.loads(report.write(status="completed").read_text())

    assert payload["discovery"] == {
        "total_unique_handles": 3,
        "unique_from_x_post": 2,
        "unique_from_public_search": 2,
        "found_by_both_sources": 1,
    }
    assert payload["skipped_existing_fresh"] == {
        "freshness_window_hours": 24,
        "count": 1,
        "handles": [{"handle": "fromx", "handle_url": "https://x.com/fromx"}],
    }
    assert payload["rejected"] == {
        "count": 1,
        "handles": [{"handle": "brand", "handle_url": "https://x.com/brand", "reason": "company_or_organisation"}],
    }
    assert payload["evaluated"] == {
        "low_score": [{"handle": "weak", "handle_url": "https://x.com/weak", "hybrid_relevance": 0.1432}],
        "eligible": [{"handle": "expert", "handle_url": "https://x.com/expert", "final_score": 44, "hybrid_relevance": 0.6123}],
    }
    assert payload["retry"] == {
        "count": 2,
        "handles": [
            {"handle": "broken", "handle_url": "https://x.com/broken", "reason": "profile_identity_mismatch"},
            {"handle": "later", "handle_url": "https://x.com/later", "reason": "deferred_for_manual_resume"},
        ],
    }


def test_profile_submission_enqueues_stale_or_absent_urls_and_preserves_source_method():
    class Queue:
        def __init__(self):
            self.sent = []
            self.snowball_sent = []

        def send(self, url):
            self.sent.append(url)
            return True

        def send_snowball(self, url):
            self.snowball_sent.append(url)
            return True

    class Store:
        def __init__(self):
            self.checked = []

        def is_fresh(self, profile_url, *, refresh_after_hours):
            self.checked.append((profile_url, refresh_after_hours))
            return False

    queue, store = Queue(), Store()
    submitting_queue = pipeline_module._FreshProfileSubmissionQueue(queue, store, refresh_after_hours=24)

    assert submitting_queue.send("https://twitter.com/JaneDoe") is True
    assert submitting_queue.send("https://x.com/janedoe") is True
    assert submitting_queue.send_snowball("https://x.com/SecondPerson") is True

    assert store.checked == [
        ("https://x.com/janedoe", 24),
        ("https://x.com/secondperson", 24),
    ]
    assert queue.sent == ["https://x.com/janedoe", "https://x.com/janedoe"]
    assert queue.snowball_sent == ["https://x.com/secondperson"]


def test_durable_run_uses_the_freshness_gate_for_x_and_public_producers(monkeypatch):
    class Queue:
        def __init__(self):
            self.sent = []

        def begin_run(self):
            pass

        def send(self, url):
            self.sent.append(url)
            return True

        def receive(self):
            return []

        def depth(self):
            return 0

        def dead_letter_depth(self):
            return 0

    class Store:
        def __init__(self):
            self.checked = []

        def is_fresh(self, profile_url, *, refresh_after_hours):
            self.checked.append((profile_url, refresh_after_hours))
            return True

        def leaderboard(self, *, limit):
            assert limit == 5
            return []

    async def x_producer(queue, *_args, **_kwargs):
        return int(queue.send("https://x.com/Janedoe")), False

    async def public_producer(queue, *_args, **_kwargs):
        return int(queue.send("https://twitter.com/JaneDoe")), False

    monkeypatch.setattr(pipeline_module, "produce_x_discovery", x_producer)
    monkeypatch.setattr(pipeline_module, "produce_public_discovery", public_producer)
    queue, store = Queue(), Store()

    output = asyncio.run(pipeline_module._run_durable_with_store(
        "Marketing",
        5,
        Settings(company_summary="Marketing company"),
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing"],
        candidate_store=store,
        queue=queue,
    ))

    assert store.checked == [("https://x.com/janedoe", 24)]
    assert queue.sent == []
    assert output["metrics"]["sources"] == {"x_post": 0, "public": 0}


def test_consumer_evaluates_a_stale_candidate():
    class Queue:
        def __init__(self):
            self.acknowledged = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, profiles):
            assert [profile.handle for profile in profiles] == ["janedoe"]
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, _summary, _documents, *, batch_size):
            return {"janedoe": 0.2}

    class Store:
        def __init__(self):
            self.upserts = 0

        def upsert(self, _profile, _posts, *, final_score):
            self.upserts += 1
            return "inserted"

    queue, worker, store = Queue(), Worker(), Store()
    stats = asyncio.run(consume_profile_batch(
        queue, worker, Classifier(), Matcher(), store,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert worker.urls == ["https://x.com/janedoe"]
    assert store.upserts == 1
    assert queue.acknowledged == ["receipt"]
    assert stats["fetched"] == stats["eligible"] == stats["inserted"] == 1


def test_run_metrics_reports_operational_queue_and_candidate_outcomes_without_candidate_evidence():
    metrics = RunMetrics()
    metrics.record_discovery("x_post", sent=3)
    metrics.record_discovery("public", sent=2, degraded=True)
    metrics.add_batch({"received": 5, "fetched": 4, "retried": 1, "eligible": 2, "ineligible": 2, "inserted": 1, "updated": 1, "deleted": 4})
    metrics.record_snowball(sent=1, incomplete_following=True)

    assert metrics.report(queue_depth=7) == {
        "sources": {"x_post": 3, "public": 2},
        "degraded_sources": ["public"],
        "queue": {"submitted": 5, "received": 5, "deleted": 4, "retried": 1, "remaining_depth": 7, "dead_letter_depth": 0},
        "processing": {"fetched": 4, "evaluated": 4},
        "eligibility": {"passed": 2, "rejected": 2},
        "leaderboard": {"inserted": 1, "updated": 1},
        "snowball": {"submitted": 1, "following_incomplete": 1},
    }


def test_consumer_isolates_a_thrown_worker_error_as_a_retry():
    class Queue:
        def receive(self):
            return [ReceivedProfileMessage("https://x.com/broken", "receipt", "1", 1)]

        def acknowledge(self, _message):
            raise AssertionError("technical work must not be acknowledged")

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            raise RuntimeError("browser crashed")

    stats = __import__("asyncio").run(consume_profile_batch(
        Queue(), Worker(), None, None, None,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert stats == {"received": 1, "fetched": 0, "retried": 1, "eligible": 0, "ineligible": 0, "inserted": 0, "updated": 0, "deleted": 0}


def test_consumer_releases_every_technical_profile_failure_without_acknowledging_it():
    class Queue:
        def __init__(self):
            self.released = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/missing", "receipt", "1", 1)]

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(
                None,
                [],
                technical_error="timeline markup contains no tweet articles",
            )

    queue = Queue()
    stats = __import__("asyncio").run(consume_profile_batch(
        queue, Worker(), None, None, None,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert queue.released == ["receipt"]
    assert stats == {"received": 1, "fetched": 0, "retried": 1, "eligible": 0, "ineligible": 0, "inserted": 0, "updated": 0, "deleted": 0}


def test_consumer_does_not_fetch_an_over_limit_delivery_while_sqs_redrive_is_pending():
    class Queue:
        def __init__(self):
            self.released = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/broken", "receipt", "1", 2)]

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            raise AssertionError("an over-limit delivery must go to the DLQ without another X fetch")

    queue = Queue()
    stats = asyncio.run(consume_profile_batch(
        queue, Worker(), None, None, None,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert queue.released == ["receipt"]
    assert stats == {"received": 1, "fetched": 0, "retried": 1, "eligible": 0, "ineligible": 0, "inserted": 0, "updated": 0, "deleted": 0}


def test_durable_composition_root_returns_the_persisted_company_leaderboard(tmp_path):
    class Queue:
        def __init__(self):
            self.pending = [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]
            self.acknowledged = []
            self.run_starts = 0

        def begin_run(self):
            self.run_starts += 1

        def receive(self):
            messages, self.pending = self.pending, []
            return messages

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return 0

        def dead_letter_depth(self):
            return 0

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, _summary, _documents, *, batch_size):
            return {"janedoe": 0.2}

    class Store:
        def __init__(self):
            self.records = []

        def upsert(self, profile, posts, *, final_score):
            self.records = [{"handle": profile.handle, "latest_final_score": final_score, "profile": {"recent_posts": posts}}]
            return "inserted"

        def leaderboard(self, limit):
            return self.records[:limit]

    queue = Queue()
    output = __import__("asyncio").run(run_durable_pipeline(
        "Marketing",
        10,
        Settings(
            company_summary="Marketing strategy company",
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing", "marketing automation"],
        candidate_store=Store(),
        queue=queue,
        worker=Worker(),
        classifier=Classifier(),
        embedding_matcher=Matcher(),
        produce_discovery=False,
    ))

    assert output["results"][0]["handle"] == "janedoe"
    assert output["metrics"]["queue"]["deleted"] == 1
    assert queue.run_starts == 1
    assert (tmp_path / "output.json").exists()
    report_paths = list((tmp_path / "logs").glob("*-x-fetch-report.json"))
    assert len(report_paths) == 1
    report = json.loads(report_paths[0].read_text())
    assert report["status"] == "completed"
    assert report["discovery"] == {
        "total_unique_handles": 0,
        "unique_from_x_post": 0,
        "unique_from_public_search": 0,
        "found_by_both_sources": 0,
    }
    assert report["evaluated"]["eligible"][0]["handle"] == "janedoe"
    assert report["retry"] == {"count": 0, "handles": []}


def test_durable_leaderboard_helper_passes_configured_freshness_window():
    captured = {}

    class Store:
        def leaderboard(self, **kwargs):
            captured.update(kwargs)
            return []

    assert pipeline_module._store_leaderboard(
        Store(),
        company_id="company_a",
        platform="x",
        limit=10,
        max_age_days=45,
    ) == []
    assert captured == {
        "company_id": "company_a",
        "platform": "x",
        "limit": 10,
        "max_age_days": 45,
    }


def test_three_consecutive_x_fetch_failures_fast_fail_then_stop_and_defer_untouched_messages(tmp_path):
    first_batch_urls = [f"https://x.com/broken{index}" for index in range(10)]
    later_url = "https://x.com/not-consumed"

    class Queue:
        def __init__(self):
            self.batches = [
                [ReceivedProfileMessage(url, f"receipt-{index}", str(index), 1) for index, url in enumerate(first_batch_urls)],
                [ReceivedProfileMessage(later_url, "later-receipt", "later", 1)],
            ]
            self.released = []
            self.deferred = []
            self.acknowledged = []
            self.receive_calls = 0

        def begin_run(self):
            pass

        def receive(self):
            self.receive_calls += 1
            assert self.receive_calls == 1, "the circuit breaker must stop before a later receive batch"
            return self.batches.pop(0)

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def defer_for_manual_resume(self, message):
            self.deferred.append(message.profile_url)
            self.acknowledged.append(message.receipt_handle)
            return True

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return sum(len(batch) for batch in self.batches) + len(self.deferred)

        def dead_letter_depth(self):
            return 0

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(None, [], technical_error="profile_identity_mismatch")

    class Store:
        def leaderboard(self, *, limit):
            del limit
            return []

    queue, worker = Queue(), Worker()
    output = asyncio.run(run_durable_pipeline(
        "Marketing",
        10,
        Settings(
            company_summary="Marketing company",
            x_access_failure_streak_limit=3,
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing"],
        candidate_store=Store(),
        queue=queue,
        worker=worker,
        classifier=object(),
        embedding_matcher=object(),
        produce_discovery=False,
    ))

    assert output["status"] == "stopped_x_access_errors"
    assert output["metrics"]["queue"]["retried"] == 3
    assert output["metrics"]["queue"]["deleted"] == 7
    assert output["metrics"]["queue"]["remaining_depth"] == 8
    assert worker.urls == first_batch_urls[:3]
    assert queue.released == [f"receipt-{index}" for index in range(3)]
    assert queue.deferred == first_batch_urls[3:]
    assert queue.acknowledged == [f"receipt-{index}" for index in range(3, 10)]
    report_paths = list((tmp_path / "logs").glob("*-x-fetch-report.json"))
    assert len(report_paths) == 1
    report = json.loads(report_paths[0].read_text())
    assert report["status"] == "stopped_x_access_errors"
    assert report["retry"] == {
        "count": 10,
        "handles": [
            *[
                {"handle": f"broken{index}", "handle_url": f"https://x.com/broken{index}", "reason": "profile_identity_mismatch"}
                for index in range(3)
            ],
            *[
                {"handle": f"broken{index}", "handle_url": f"https://x.com/broken{index}", "reason": "deferred_for_manual_resume"}
                for index in range(3, 10)
            ],
        ],
    }


def test_successful_x_fetch_resets_the_three_failure_streak(tmp_path):
    outcomes = [
        ("https://x.com/broken0", False),
        ("https://x.com/broken1", False),
        ("https://x.com/healthy2", True),
        ("https://x.com/broken3", False),
        ("https://x.com/broken4", False),
        ("https://x.com/healthy5", True),
        ("https://x.com/broken6", False),
        ("https://x.com/broken7", False),
        ("https://x.com/healthy8", True),
        ("https://x.com/broken9", False),
    ]

    class Queue:
        def __init__(self):
            self.batches = [
                [ReceivedProfileMessage(url, f"receipt-{index}", str(index), 1) for index, (url, _succeeds) in enumerate(outcomes)],
                [],
            ]
            self.released = []
            self.acknowledged = []
            self.receive_calls = 0

        def begin_run(self):
            pass

        def receive(self):
            self.receive_calls += 1
            return self.batches.pop(0)

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def defer_for_manual_resume(self, _message):
            raise AssertionError("a successful fetch must reset the failure streak")

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return sum(len(batch) for batch in self.batches)

        def dead_letter_depth(self):
            return 0

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            succeeds = dict(outcomes)[url]
            if not succeeds:
                return FetchedProfile(None, [], technical_error="profile_identity_mismatch")
            return FetchedProfile(_profile(handle=url.rsplit("/", 1)[-1]), _current_posts())

    class Classifier:
        def classify_profiles(self, profiles):
            return {profile.handle: "person_name" for profile in profiles}

    class Matcher:
        def document_similarities(self, _summary, documents, *, batch_size):
            return {handle: 0.2 for handle in documents}

    class Store:
        def upsert(self, _profile, _posts, *, final_score):
            assert final_score > 0
            return "inserted"

        def delete(self, _profile_url):
            pass

        def leaderboard(self, *, limit):
            del limit
            return []

    queue, worker = Queue(), Worker()
    output = asyncio.run(run_durable_pipeline(
        "Marketing",
        10,
        Settings(
            company_summary="Marketing company",
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing"],
        candidate_store=Store(),
        queue=queue,
        worker=worker,
        classifier=Classifier(),
        embedding_matcher=Matcher(),
        produce_discovery=False,
    ))

    assert output["status"] == "completed"
    assert queue.receive_calls == 2
    assert worker.urls == [url for url, _succeeds in outcomes]
    assert queue.released == ["receipt-0", "receipt-1", "receipt-3", "receipt-4", "receipt-6", "receipt-7", "receipt-9"]
    assert queue.acknowledged == ["receipt-2", "receipt-5", "receipt-8"]
    report_paths = list((tmp_path / "logs").glob("*-x-fetch-report.json"))
    report = json.loads(report_paths[0].read_text())
    assert report["status"] == "completed"
    assert [entry["handle"] for entry in report["evaluated"]["eligible"]] == ["healthy2", "healthy5", "healthy8"]
    assert report["retry"]["count"] == 7


def test_failed_manual_resume_handoff_keeps_processing_the_received_batch(tmp_path):
    urls = [f"https://x.com/broken{index}" for index in range(10)]

    class Queue:
        def __init__(self):
            self.batches = [[ReceivedProfileMessage(url, f"receipt-{index}", str(index), 1) for index, url in enumerate(urls)], []]
            self.released = []
            self.defer_attempts = []

        def begin_run(self):
            pass

        def receive(self):
            return self.batches.pop(0)

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def defer_for_manual_resume(self, message):
            self.defer_attempts.append(message.receipt_handle)
            return False

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return sum(len(batch) for batch in self.batches)

        def dead_letter_depth(self):
            return 0

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(None, [], technical_error="profile_identity_mismatch")

    class Store:
        def leaderboard(self, *, limit):
            del limit
            return []

    queue, worker = Queue(), Worker()
    output = asyncio.run(run_durable_pipeline(
        "Marketing",
        10,
        Settings(
            company_summary="Marketing company",
            x_access_failure_streak_limit=3,
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing"],
        candidate_store=Store(),
        queue=queue,
        worker=worker,
        classifier=object(),
        embedding_matcher=object(),
        produce_discovery=False,
    ))

    assert output["status"] == "completed"
    assert worker.urls == urls
    assert queue.defer_attempts == ["receipt-3"]
    assert queue.released == [f"receipt-{index}" for index in range(10)]
    report = json.loads(next((tmp_path / "logs").glob("*-x-fetch-report.json")).read_text())
    assert report["retry"]["count"] == 10


def test_fresh_run_refuses_pending_company_queue_until_operator_uses_resume(tmp_path):
    class Queue:
        def begin_run(self):
            pass

        def depth(self):
            return 7

    with pytest.raises(PendingQueueWorkError, match="--resume"):
        asyncio.run(run_durable_pipeline(
            "Marketing",
            10,
            Settings(
                company_summary="Marketing company",
                x_worker_lock_path=tmp_path / "x-worker.lock",
                x_fetch_log_dir=tmp_path / "logs",
            ),
            tmp_path / "output.json",
            company_name="Acme",
            company_domain="acme.com",
            related_terms=["marketing"],
            candidate_store=object(),
            queue=Queue(),
        ))


def test_durable_pipeline_requires_semantic_relevance_to_remain_enabled(tmp_path):
    with pytest.raises(ValueError, match="EMBEDDING_ENABLED must be true"):
        __import__("asyncio").run(run_durable_pipeline(
            "Marketing",
            10,
            Settings(company_summary="Marketing strategy company", embedding_enabled=False),
            tmp_path / "output.json",
            company_name="Acme",
            company_domain="acme.com",
            related_terms=["marketing"],
            candidate_store=object(),
            queue=object(),
        ))


def test_durable_run_acknowledges_a_later_duplicate_delivery_without_refetching(tmp_path):
    class Queue:
        def __init__(self):
            self.batches = [
                [ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "1", 1)],
                [ReceivedProfileMessage("https://x.com/janedoe", "receipt-2", "2", 1)],
                [],
            ]
            self.acknowledged = []

        def begin_run(self):
            pass

        def receive(self):
            return self.batches.pop(0)

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return 0

        def dead_letter_depth(self):
            return 0

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def __init__(self):
            self.batches = []

        def classify_profiles(self, profiles):
            self.batches.append([profile.handle for profile in profiles])
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, _summary, _documents, *, batch_size):
            return {"janedoe": 0.2}

    class Store:
        def __init__(self):
            self.upserts = 0

        def upsert(self, _profile, _posts, *, final_score):
            self.upserts += 1
            return "inserted"

        def leaderboard(self, *, limit):
            del limit
            return []

    queue, worker, classifier, store = Queue(), Worker(), Classifier(), Store()
    output = __import__("asyncio").run(run_durable_pipeline(
        "Marketing",
        10,
        Settings(
            company_summary="Marketing strategy company",
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing"],
        candidate_store=store,
        queue=queue,
        worker=worker,
        classifier=classifier,
        embedding_matcher=Matcher(),
        produce_discovery=False,
    ))

    assert worker.urls == ["https://x.com/janedoe"]
    assert classifier.batches == [["janedoe"]]
    assert store.upserts == 1
    assert queue.acknowledged == ["receipt-1", "receipt-2"]
    assert output["metrics"]["queue"]["received"] == 2
    assert output["metrics"]["queue"]["deleted"] == 2


def test_durable_run_terminally_handles_one_hundred_unique_profile_urls(tmp_path):
    """SC001: a 100-URL queue drain has no unacknowledged terminal work."""
    urls = [f"https://x.com/creator{index}" for index in range(100)]

    class Queue:
        def __init__(self):
            self.batches = [
                [ReceivedProfileMessage(url, f"receipt-{index}", str(index), 1) for index, url in enumerate(urls[start:start + 10], start)]
                for start in range(0, len(urls), 10)
            ]
            self.acknowledged = []

        def begin_run(self):
            pass

        def receive(self):
            return self.batches.pop(0) if self.batches else []

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return sum(len(batch) for batch in self.batches)

        def dead_letter_depth(self):
            return 0

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            handle = url.rsplit("/", 1)[-1]
            return FetchedProfile(_profile(handle=handle), _current_posts())

    class Classifier:
        def __init__(self):
            self.batch_sizes = []

        def classify_profiles(self, profiles):
            self.batch_sizes.append(len(profiles))
            return {profile.handle: "person_name" for profile in profiles}

    class Matcher:
        def document_similarities(self, _summary, documents, *, batch_size):
            return {handle: 0.2 for handle in documents}

    class Store:
        def __init__(self):
            self.upserted_urls = []

        def upsert(self, profile, _posts, *, final_score):
            assert final_score > 0
            self.upserted_urls.append(profile.profile_url)
            return "inserted"

        def leaderboard(self, limit):
            return [{"profile_url": url} for url in self.upserted_urls[:limit]]

    queue, worker, classifier, store = Queue(), Worker(), Classifier(), Store()
    output = asyncio.run(run_durable_pipeline(
        "Marketing",
        100,
        Settings(
            company_summary="Marketing strategy company",
            x_worker_lock_path=tmp_path / "x-worker.lock",
            x_fetch_log_dir=tmp_path / "logs",
        ),
        tmp_path / "output.json",
        company_name="Acme",
        company_domain="acme.com",
        related_terms=["marketing", "marketing automation"],
        candidate_store=store,
        queue=queue,
        worker=worker,
        classifier=classifier,
        embedding_matcher=Matcher(),
        produce_discovery=False,
    ))

    assert worker.urls == urls
    assert classifier.batch_sizes == [10] * 10
    assert set(store.upserted_urls) == set(urls)
    assert len(queue.acknowledged) == 100
    assert output["metrics"]["queue"] == {
        "submitted": 0,
        "received": 100,
        "deleted": 100,
        "retried": 0,
        "remaining_depth": 0,
        "dead_letter_depth": 0,
    }


def test_technical_over_limit_delivery_is_released_without_another_x_fetch():
    class Queue:
        def __init__(self):
            self.batches = [
                [ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "1", 1)],
                [ReceivedProfileMessage("https://x.com/janedoe", "receipt-2", "2", 2)],
            ]
            self.acknowledged = []
            self.released = []

        def receive(self):
            return self.batches.pop(0)

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def release_for_retry(self, message):
            self.released.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        def __init__(self):
            self.urls = []

        async def fetch(self, url):
            self.urls.append(url)
            return FetchedProfile(None, [], technical_error="changed_markup")

    queue, worker, handled = Queue(), Worker(), set()
    common = {
        "related_terms": ["marketing"],
        "company_name": "Acme",
        "company_domain": "acme.com",
        "settings": Settings(company_summary="Marketing company"),
        "handled_profile_urls": handled,
    }

    first = __import__("asyncio").run(consume_profile_batch(queue, worker, None, None, None, **common))
    second = __import__("asyncio").run(consume_profile_batch(queue, worker, None, None, None, **common))

    assert worker.urls == ["https://x.com/janedoe"]
    assert handled == set()
    assert queue.acknowledged == []
    assert first["retried"] == second["retried"] == 1
    assert queue.released == ["receipt-1", "receipt-2"]


def test_a_failed_public_lane_does_not_prevent_x_discovery_queue_submission(monkeypatch):
    class Queue:
        def __init__(self):
            self.urls = []

        def send(self, url):
            self.urls.append(url)
            return True

    class Searcher:
        async def search(self, _terms, **_options):
            from x_influencer_discovery.models import CandidateEvidence
            from x_influencer_discovery.x_post_search import PostAuthor
            return {"marketing": [PostAuthor("janedoe", "Jane", CandidateEvidence(type="x_post", query="marketing"))]}

    async def broken_public(*_args, **_kwargs):
        raise RuntimeError("article search unavailable")

    monkeypatch.setattr("x_influencer_discovery.pipeline.discover_public_candidates", broken_public)
    queue = Queue()
    x_sent, x_degraded = __import__("asyncio").run(produce_x_discovery(
        queue, Searcher(), ["marketing"], language="en", authors_per_query=20, max_scrolls_per_query=8,
    ))
    public_sent, public_degraded = __import__("asyncio").run(produce_public_discovery(
        queue, object(), ["marketing"], candidates_per_article=40, article_filter=None,
    ))

    assert (x_sent, x_degraded) == (1, False)
    assert (public_sent, public_degraded) == (0, True)
    assert queue.urls == ["https://x.com/janedoe"]


def test_business_ineligibility_removes_a_stale_leaderboard_record_before_acknowledgement():
    class Queue:
        def __init__(self):
            self.acknowledged = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(bio="Travel writer"), [{"text": "Travel diary", "created_at": "2026-08-20T00:00:00+00:00"}])

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, *_args, **_kwargs):
            return {"janedoe": -1.0}

    class Store:
        def __init__(self):
            self.deleted = []

        def delete(self, url):
            self.deleted.append(url)
            return True

    queue, store = Queue(), Store()
    stats = __import__("asyncio").run(consume_profile_batch(
        queue, Worker(), Classifier(), Matcher(), store,
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert store.deleted == ["https://x.com/janedoe"]
    assert queue.acknowledged == ["receipt"]
    assert stats["ineligible"] == stats["deleted"] == 1


def test_semantic_model_failure_leaves_the_fetched_batch_for_retry():
    class Queue:
        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, _message):
            raise AssertionError("model failure must not be acknowledged")

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def strict_document_similarities(self, *_args, **_kwargs):
            raise RuntimeError("model unavailable")

    stats = __import__("asyncio").run(consume_profile_batch(
        Queue(), Worker(), Classifier(), Matcher(), object(),
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert stats["retried"] == 1
    assert stats["deleted"] == 0


def test_partial_name_classification_retries_only_the_unresolved_profile():
    class Queue:
        def __init__(self):
            self.acknowledged = []

        def receive(self):
            return [
                ReceivedProfileMessage("https://x.com/janedoe", "good", "1", 1),
                ReceivedProfileMessage("https://x.com/missinglabel", "retry", "2", 1),
            ]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, url):
            handle = url.rsplit("/", 1)[-1]
            return FetchedProfile(_profile(handle=handle), _current_posts())

    class Classifier:
        def __init__(self):
            self.batches = []

        def classify_profiles(self, profiles):
            self.batches.append([profile.handle for profile in profiles])
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, _summary, documents, *, batch_size):
            assert list(documents) == ["janedoe"]
            return {"janedoe": 0.2}

    class Store:
        def upsert(self, _profile, _posts, *, final_score):
            assert final_score > 0
            return "inserted"

    queue, classifier = Queue(), Classifier()
    stats = asyncio.run(consume_profile_batch(
        queue, Worker(), classifier, Matcher(), Store(),
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert classifier.batches == [["janedoe", "missinglabel"]]
    assert queue.acknowledged == ["good"]
    assert stats == {
        "received": 2, "fetched": 2, "retried": 1,
        "eligible": 1, "ineligible": 0, "inserted": 1, "updated": 0, "deleted": 1,
    }


def test_durable_pipeline_polls_until_temporarily_invisible_work_is_deliverable(tmp_path, monkeypatch):
    class Queue:
        def __init__(self):
            self.batches = [
                [],
                [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)],
                [],
            ]
            self.receive_calls = 0
            self.acknowledged = []

        def begin_run(self):
            pass

        def receive(self):
            self.receive_calls += 1
            return self.batches.pop(0)

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return 1 if self.receive_calls == 1 else 0

        def dead_letter_depth(self):
            return 0

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, _summary, _documents, *, batch_size):
            return {"janedoe": 0.2}

    class Store:
        def upsert(self, _profile, _posts, *, final_score):
            return "inserted"

        def leaderboard(self, *, limit):
            del limit
            return []

    async def no_wait(_seconds):
        return None

    monkeypatch.setattr(pipeline_module.asyncio, "sleep", no_wait)
    queue = Queue()
    output = asyncio.run(run_durable_pipeline(
        "Marketing", 10,
            Settings(
                company_summary="Marketing company",
                x_worker_lock_path=tmp_path / "x-worker.lock",
                x_fetch_log_dir=tmp_path / "logs",
            ),
        tmp_path / "output.json",
        company_name="Acme", company_domain="acme.com", related_terms=["marketing"],
        candidate_store=Store(), queue=queue, worker=Worker(), classifier=Classifier(),
        embedding_matcher=Matcher(), produce_discovery=False,
    ))

    assert queue.receive_calls == 3
    assert queue.acknowledged == ["receipt"]
    assert output["metrics"]["queue"]["remaining_depth"] == 0


def test_durable_pipeline_rejects_a_competing_local_worker_before_queue_work(tmp_path):
    lock_path = tmp_path / "x-worker.lock"

    class Queue:
        def receive(self):
            raise AssertionError("a locked-out run must not consume queue work")

    held_lock = ExclusiveLocalXWorkerLock(lock_path)
    with held_lock:
        with pytest.raises(XWorkerLockUnavailableError, match="another local X discovery worker"):
            asyncio.run(run_durable_pipeline(
                "Marketing", 10,
                Settings(
                    company_summary="Marketing company",
                    x_worker_lock_path=lock_path,
                    x_fetch_log_dir=tmp_path / "logs",
                ),
                tmp_path / "output.json",
                company_name="Acme", company_domain="acme.com", related_terms=["marketing"],
                candidate_store=object(), queue=Queue(), produce_discovery=False,
            ))


def test_cancelling_a_durable_run_releases_the_lock_and_leaves_received_work_unacknowledged(tmp_path):
    lock_path = tmp_path / "x-worker.lock"
    fetch_started = asyncio.Event()
    allow_fetch_to_finish = asyncio.Event()

    class Queue:
        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, _message):
            raise AssertionError("interrupted work must remain available for retry")

        def appearance_count(self, _url):
            return 1

        def depth(self):
            return 1

        def dead_letter_depth(self):
            return 0

    class Worker:
        async def fetch(self, _url):
            fetch_started.set()
            await allow_fetch_to_finish.wait()
            raise AssertionError("the cancelled fetch must not resume")

    class Store:
        def leaderboard(self, *, limit):
            del limit
            return []

    async def cancel_run():
        task = asyncio.create_task(run_durable_pipeline(
            "Marketing", 10,
            Settings(
                company_summary="Marketing company",
                x_worker_lock_path=lock_path,
                x_fetch_log_dir=tmp_path / "logs",
            ),
            tmp_path / "output.json",
            company_name="Acme", company_domain="acme.com", related_terms=["marketing"],
            candidate_store=Store(), queue=Queue(), worker=Worker(),
            classifier=object(), embedding_matcher=object(), produce_discovery=False,
        ))
        await fetch_started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(cancel_run())

    report_paths = list((tmp_path / "logs").glob("*-x-fetch-report.json"))
    assert len(report_paths) == 1
    assert json.loads(report_paths[0].read_text())["status"] == "interrupted"
    with ExclusiveLocalXWorkerLock(lock_path):
        pass


def test_batch_model_failure_counts_every_duplicate_delivery_for_retry_metrics():
    class Queue:
        def receive(self):
            return [
                ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "1", 1),
                ReceivedProfileMessage("https://x.com/janedoe", "receipt-2", "2", 1),
            ]

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

    class Classifier:
        def classify_profiles(self, _profiles):
            raise RuntimeError("model unavailable")

    stats = __import__("asyncio").run(consume_profile_batch(
        Queue(), Worker(), Classifier(), object(), object(),
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company"),
    ))

    assert stats["retried"] == 2


def test_snowball_expansion_is_opt_in_and_uses_only_qualified_relevance():
    class Queue:
        def __init__(self):
            self.acknowledged = []
            self.sent = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def send(self, url):
            self.sent.append(url)
            return True

    class Worker:
        def __init__(self):
            self.relationship_calls = []

        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

        async def fetch_relationships(self, handle, related_terms, following_max_scrolls):
            self.relationship_calls.append((handle, related_terms, following_max_scrolls))
            return SnowballRelationships(
                profile_urls=("https://x.com/janedoe", "https://twitter.com/SecondPerson"),
                following_incomplete=True,
            )

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, *_args, **_kwargs):
            return {"janedoe": 0.2}

    class Store:
        def __init__(self):
            self.scores = []

        def upsert(self, *_args, final_score, **_kwargs):
            self.scores.append(final_score)
            return "inserted"

        def delete(self, _url):
            return False

    def consume(enabled):
        queue, worker, store = Queue(), Worker(), Store()
        stats = __import__("asyncio").run(consume_profile_batch(
            queue, worker, Classifier(), Matcher(), store,
            related_terms=["marketing", "marketing automation"],
            company_name="Acme", company_domain="acme.com",
            settings=Settings(
                company_summary="Marketing strategy company",
                enable_snowball=enabled,
                good_hybrid_relevance_threshold=0.45,
                following_max_scrolls=3,
            ),
        ))
        return queue, worker, store, stats

    disabled_queue, disabled_worker, disabled_store, disabled_stats = consume(False)
    assert disabled_worker.relationship_calls == []
    assert disabled_queue.sent == []
    assert disabled_stats.get("snowball_submitted", 0) == 0

    enabled_queue, enabled_worker, enabled_store, enabled_stats = consume(True)
    assert enabled_worker.relationship_calls == [("janedoe", ["marketing", "marketing automation"], 3)]
    assert enabled_queue.sent == ["https://x.com/secondperson"]
    assert enabled_stats["snowball_submitted"] == 1
    assert enabled_stats["following_incomplete"] == 1
    assert enabled_store.scores == disabled_store.scores


def test_snowball_failure_does_not_redrive_an_already_persisted_parent():
    class Queue:
        def __init__(self):
            self.acknowledged = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

        async def fetch_relationships(self, *_args):
            raise RuntimeError("following page changed")

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, *_args, **_kwargs):
            return {"janedoe": 0.2}

    class Store:
        def upsert(self, *_args, **_kwargs):
            return "inserted"

        def delete(self, _url):
            return False

    queue = Queue()
    stats = __import__("asyncio").run(consume_profile_batch(
        queue, Worker(), Classifier(), Matcher(), Store(),
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(
            company_summary="Marketing company",
            enable_snowball=True,
            good_hybrid_relevance_threshold=0.40,
        ),
    ))

    assert queue.acknowledged == ["receipt"]
    assert stats["retried"] == 0
    assert stats["snowball_failed"] == 1


def test_snowball_following_rate_limit_stops_after_acknowledging_persisted_parent():
    class Queue:
        def __init__(self):
            self.acknowledged = []
            self.sent = []

        def receive(self):
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def send_snowball(self, url):
            self.sent.append(url)
            return True

    class Worker:
        async def fetch(self, _url):
            return FetchedProfile(_profile(), _current_posts())

        async def fetch_relationships(self, *_args):
            raise XFollowingRateLimitError(
                "janedoe",
                {"https://x.com/secondperson"},
                {"visible_markers": ["rate_limit"], "user_cell_count": 0},
            )

    class Classifier:
        def classify_profiles(self, _profiles):
            return {"janedoe": "person_name"}

    class Matcher:
        def document_similarities(self, *_args, **_kwargs):
            return {"janedoe": 0.2}

    class Store:
        def upsert(self, *_args, **_kwargs):
            return "inserted"

        def delete(self, _url):
            return False

    queue = Queue()
    stats = asyncio.run(consume_profile_batch(
        queue,
        Worker(),
        Classifier(),
        Matcher(),
        Store(),
        related_terms=["marketing"],
        company_name="Acme",
        company_domain="acme.com",
        settings=Settings(
            company_summary="Marketing company",
            enable_snowball=True,
            good_hybrid_relevance_threshold=0.40,
        ),
    ))

    assert stats["snowball_rate_limited"] == 1
    assert stats["retried"] == 0
    assert queue.acknowledged == ["receipt"]
    assert queue.sent == ["https://x.com/secondperson"]


def test_batch_visibility_heartbeat_covers_model_and_snowball_work_before_acknowledgement():
    class Queue:
        visibility_timeout_seconds = 60
        visibility_heartbeat_seconds = 0.001

        def __init__(self):
            self.renewed = []
            self.acknowledged = []

        def receive(self):
            return [
                ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "1", 1),
                ReceivedProfileMessage("https://x.com/secondperson", "receipt-2", "2", 1),
            ]

        def extend_visibility(self, message):
            self.renewed.append(message.receipt_handle)

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

        def appearance_count(self, _url):
            return 1

        def send_snowball(self, _url):
            return True

    class Worker:
        async def fetch(self, url):
            await asyncio.sleep(0.005)
            return FetchedProfile(_profile(handle=url.rsplit("/", 1)[-1]), _current_posts())

        async def fetch_relationships(self, *_args):
            await asyncio.sleep(0.005)
            return SnowballRelationships((), False)

    class Classifier:
        def classify_profiles(self, profiles):
            time.sleep(0.005)
            return {profile.handle: "person_name" for profile in profiles}

    class Matcher:
        def document_similarities(self, _summary, documents, **_kwargs):
            time.sleep(0.005)
            return {handle: 0.2 for handle in documents}

    class Store:
        def upsert(self, *_args, **_kwargs):
            return "inserted"

        def delete(self, _url):
            return False

    queue = Queue()
    __import__("asyncio").run(consume_profile_batch(
        queue, Worker(), Classifier(), Matcher(), Store(),
        related_terms=["marketing"], company_name="Acme", company_domain="acme.com",
        settings=Settings(company_summary="Marketing company", enable_snowball=True),
    ))

    assert set(queue.renewed) == {"receipt-1", "receipt-2"}
    assert len(queue.renewed) > 2
    assert queue.acknowledged == ["receipt-1", "receipt-2"]
