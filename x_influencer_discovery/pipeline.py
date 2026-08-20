from __future__ import annotations

import asyncio
import logging
import math
import time
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .browser import PlaywrightFetcher
from .config import Settings
from .discovery import Candidate, discover_public_candidates, public_query_patterns
from .embeddings import LocalEmbeddingMatcher
from .extractors import extract_x_profile_from_html
from .llm import ArticleLinkFilter, ProfileClassifier
from .local_classifier import LocalProfileClassifier
from .models import TopicBrief, XProfile
from .querying import text_matches_query
from .scoring import classify_account, score_candidate
from .storage import maybe_save_mongo, save_json
from .x_post_search import XPostSearcher
from .x_profile_posts import XRecentPostFetcher, recent_activity_from_posts

logger = logging.getLogger(__name__)

# Backward-compatible exports; the plan-driven path uses configurable settings.
DISCOVERY_POOL_SIZE = 25
PROFILE_POOL_SIZE = 80
RECENT_POST_POOL_SIZE = 50


def _safe_filename(query: str) -> str:
    import re
    return re.sub(r"[^a-z0-9]+", "_", query.lower()).strip("_") or "query"


def _log_funnel(stages: list[tuple[str, int]], limit: int) -> None:
    chain = " → ".join(f"{count} {name}" for name, count in stages)
    logger.info("funnel: %s → limit %d", chain, limit)


async def run_pipeline(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None = None,
    *,
    company_name: str | None = None,
    company_domain: str | None = None,
    related_terms: list[str] | None = None,
) -> dict[str, Any]:
    query = " ".join(query.split())
    if not query:
        raise ValueError("query must not be empty")
    if n < 1:
        raise ValueError("n must be at least 1")

    started = time.monotonic()
    brief = TopicBrief.build(query, related_terms)
    topic_terms = brief.topic_terms(settings.x_topic_query_count)
    if not topic_terms:
        topic_terms = [query]
    funnel: list[tuple[str, int]] = []
    logger.info("run start  query=%r  limit=%d  classification=%s", query, n, settings.classification_backend)
    logger.info(
        "[1/8] Fetching data: starting %d X Latest lanes (cap=%d) and %d public-search lanes "
        "(article cap=%d, public pool cap=%d)",
        len(topic_terms),
        settings.x_authors_per_query,
        len(public_query_patterns(topic_terms[: settings.public_web_num_queries])),
        settings.public_candidates_per_article,
        settings.public_candidate_cap,
    )

    fetcher = PlaywrightFetcher(headless=settings.headless, x_session=settings.x_session, timeout_ms=12_000)
    # Public profile meta tags are often easier to parse without an authenticated
    # React session. Use login for post search; use public HTML for profile parsing.
    profile_fetcher = PlaywrightFetcher(headless=settings.headless, x_session=None, timeout_ms=12_000)
    if settings.classification_backend == "local":
        classifier = LocalProfileClassifier(settings.local_classifier_model, settings.local_classifier_device)
    elif settings.classification_backend == "openai":
        classifier = ProfileClassifier(settings.openai_api_key, settings.openai_model)
    elif settings.classification_backend == "none":
        classifier = None
    else:
        raise ValueError("CLASSIFICATION_BACKEND must be one of: local, openai, none")

    candidates: dict[str, Candidate] = {}
    article_filter = ArticleLinkFilter(settings.openai_api_key, settings.openai_model)
    if article_filter.enabled():
        logger.info("Public article filter: enabled with model=%s", settings.openai_model)
    else:
        logger.warning("Public article filter: skipped because OPENAI_API/OPENAI_API_KEY is not set")
    post_searcher = XPostSearcher(settings.headless, settings.x_session)
    x_lanes, public_candidates = await asyncio.gather(
        _safe_x_post_search(
            post_searcher,
            topic_terms,
            language=brief.language,
            authors_per_query=settings.x_authors_per_query,
            max_scrolls_per_query=settings.x_max_scrolls_per_query,
        ),
        _safe_public_discovery(
            topic_terms[: settings.public_web_num_queries],
            fetcher,
            candidates_per_article=settings.public_candidates_per_article,
            total_candidate_cap=settings.public_candidate_cap,
            article_filter=article_filter,
        ),
    )
    source_counts = {"x_post": 0, "public": len(public_candidates)}
    for term in topic_terms:
        lane = x_lanes.get(term, [])
        source_counts["x_post"] += len({author.handle.lower() for author in lane})
        for author in lane:
            key = author.handle.lower()
            candidate = candidates.setdefault(key, Candidate(author.handle))
            candidate.display_name = candidate.display_name or author.display_name
            candidate.add_evidence(author.evidence)
    for key, public_candidate in public_candidates.items():
        if key not in candidates and len(candidates) >= settings.total_candidate_cap:
            continue
        candidate = candidates.setdefault(key, Candidate(public_candidate.handle))
        for evidence in public_candidate.evidence:
            candidate.add_evidence(evidence)
        candidate.discovery_sources.update(public_candidate.discovery_sources)
    if len(candidates) > settings.total_candidate_cap:
        candidates = dict(list(candidates.items())[: settings.total_candidate_cap])
    logger.info("balanced discovery: %d X authors, %d public handles, %d unique", source_counts["x_post"], source_counts["public"], len(candidates))
    funnel.append(("retrieved", len(candidates)))

    # Validate every deduplicated candidate; discovery order is not a quality signal.
    profile_targets = sorted(candidates.values(), key=lambda item: item.handle.lower())
    logger.info("[2/8] Fetching data: validating %d X profiles (concurrency=8)", len(profile_targets))
    urls = [f"https://x.com/{candidate.handle}" for candidate in profile_targets]
    pages = await profile_fetcher.fetch_many(urls, concurrency=8)
    profiles: list[XProfile] = []
    for candidate, page in zip(profile_targets, pages):
        if page.html:
            profile = extract_x_profile_from_html(candidate.handle, page.html)
        else:
            profile = XProfile(
                name=candidate.display_name,
                handle=candidate.handle,
                profile_url=f"https://x.com/{candidate.handle}",
                bio=None,
                source_status=page.status,
                error=page.error,
            )
        profile.discovery_sources = sorted(candidate.discovery_sources)
        profiles.append(profile)
    profiles_ok = [profile for profile in profiles if profile.source_status == "ok"]
    logger.info("[2/8] Fetching data: profiles complete (%d ok, %d failed)", len(profiles_ok), len(profiles) - len(profiles_ok))
    funnel.append(("fetched", len(profiles_ok)))

    logger.info("[3/8] Name-classification: classifying %d fetched profiles with backend=%s", len(profiles_ok), settings.classification_backend)
    classification_labels = classifier.classify_profiles(profiles_ok) if classifier else {}
    logger.info(
        "[3/8] Name-classification: complete (%d person, %d company, %d unknown)",
        sum(label == "person_name" for label in classification_labels.values()),
        sum(label == "company_name" for label in classification_labels.values()),
        len(profiles_ok) - len(classification_labels),
    )
    # X post-search evidence already provides owned post timestamps. Fetch profile
    # posts for public-list-only candidates and enrich all others when available.
    recent_posts_by_handle = _evidence_posts(candidates)
    if settings.x_session and profiles_ok:
        timeline_targets = [
            profile.handle
            for profile in profiles_ok
            if not recent_posts_by_handle.get(profile.handle.lower())
        ]
        logger.info(
            "[4/8] Fetching activity: %d profiles already have X-search posts; fetching %d remaining timelines (concurrency=8)",
            len(profiles_ok) - len(timeline_targets),
            len(timeline_targets),
        )
        recent_fetcher = XRecentPostFetcher(settings.headless, settings.x_session, timeout_ms=10_000)
        fetched_posts = await recent_fetcher.fetch_many(
            timeline_targets,
            posts_per_profile=5,
            concurrency=8,
        )
        for key, posts in fetched_posts.items():
            recent_posts_by_handle[key] = _dedupe_posts([*recent_posts_by_handle.get(key, []), *posts])
        logger.info(
            "[4/8] Fetching activity: complete (%d profiles with observable posts)",
            sum(bool(posts) for posts in recent_posts_by_handle.values()),
        )
    else:
        logger.info("[4/8] Fetching activity: skipped (no X session or no fetched profiles)")

    logger.info("[5/8] Eligibility: applying profile, person, followers, requester, and current-year rules")
    validation_records: list[dict[str, Any]] = []
    eligible: list[tuple[XProfile, Candidate, list[dict[str, Any]], str | None]] = []
    current_year = datetime.now(timezone.utc).year
    for profile in profiles:
        key = profile.handle.lower()
        candidate = candidates[key]
        label = classification_labels.get(key)
        posts = recent_posts_by_handle.get(key, [])
        reason = None
        if profile.source_status != "ok":
            reason = "profile_fetch_failed"
        elif _is_requester_handle(profile.handle, company_name, company_domain):
            reason = "requesting_company"
        elif classify_account(profile, llm_label=label) == "company_name":
            reason = "company_or_organisation"
        elif profile.followers.estimated is None:
            reason = "followers_unavailable"
        elif not _has_current_year_post(posts, current_year):
            reason = "no_current_year_post_observed"
        if reason is None:
            profile.recent_activity = recent_activity_from_posts(posts)
            eligible.append((profile, candidate, posts, label))
        validation_records.append({
            "handle": profile.handle,
            "profile_status": profile.source_status,
            "classification": label or "unknown",
            "eligible": reason is None,
            "rejection_reason": reason,
            "followers": profile.followers.estimated,
            "current_year_posts": sum(1 for post in posts if _post_year(post) == current_year),
        })
    funnel.append(("eligible", len(eligible)))
    rejection_counts: dict[str, int] = {}
    for record in validation_records:
        reason = record["rejection_reason"]
        if reason:
            rejection_counts[reason] = rejection_counts.get(reason, 0) + 1
    logger.info("[5/8] Eligibility: %d eligible; rejected=%s", len(eligible), rejection_counts or "none")

    logger.info("[6/8] Soft-ranking: scoring %d eligible profiles", len(eligible))
    pass_one = sorted(
        [(_soft_rank(profile, candidate, posts), profile, candidate, posts, label) for profile, candidate, posts, label in eligible],
        key=lambda item: (-item[0], item[1].handle.lower()),
    )
    shortlist = _balanced_shortlist(pass_one, total=settings.detailed_ranking_pool, per_source=25)
    logger.info(
        "[6/8] Soft-ranking: shortlist has %d public-supported and %d X candidates (%d total)",
        sum(_has_public_evidence(item[2]) for item in shortlist),
        sum(not _has_public_evidence(item[2]) and _has_x_evidence(item[2]) for item in shortlist),
        len(shortlist),
    )
    if settings.x_session and shortlist:
        logger.info("[6/8] Recent-post sample: fetching 5 most recent non-pinned posts for %d shortlisted profiles", len(shortlist))
        detail_fetcher = XRecentPostFetcher(settings.headless, settings.x_session, timeout_ms=10_000)
        detailed_posts = await detail_fetcher.fetch_many(
            [item[1].handle for item in shortlist],
            posts_per_profile=5,
            concurrency=8,
        )
        refreshed_shortlist = []
        for soft_score, profile, candidate, existing_posts, label in shortlist:
            posts = _latest_five_posts([
                *detailed_posts.get(profile.handle.lower(), []),
                *existing_posts,
            ])
            if posts:
                profile.recent_activity = recent_activity_from_posts(posts)
            refreshed_shortlist.append((soft_score, profile, candidate, posts, label))
        shortlist = refreshed_shortlist
        complete_samples = sum(len(item[3]) == 5 for item in shortlist)
        logger.info(
            "[6/8] Recent-post sample: complete (%d with 5 posts, %d incomplete)",
            complete_samples,
            len(shortlist) - complete_samples,
        )
    documents = {
        profile.handle.lower(): _ranking_document(profile, posts)
        for _, profile, _, posts, _ in shortlist
    }
    logger.info("[7/8] Hard-ranking — BM25: scoring %d profile/post documents", len(documents))
    bm25 = _bm25_scores(documents, topic_terms)
    logger.info("[7/8] Hard-ranking — BM25: complete")
    logger.info(
        "[7/8] Hard-ranking — embedding model: %s (enabled=%s, batch_size=%d)",
        settings.embedding_model,
        settings.embedding_enabled,
        settings.embedding_batch_size,
    )
    semantic = LocalEmbeddingMatcher(settings.embedding_enabled, settings.embedding_model).document_similarities(
        " ".join(topic_terms), documents, batch_size=settings.embedding_batch_size
    )
    logger.info("[7/8] Hard-ranking — embedding model: complete (%d similarities)", len(semantic))
    scored = []
    pass_one_by_handle: dict[str, float] = {}
    for soft_score, profile, candidate, posts, label in shortlist:
        key = profile.handle.lower()
        pass_one_by_handle[key] = round(soft_score, 4)
        confidence_points = _person_confidence(profile, label, candidate)
        item = score_candidate(
            profile,
            query=query,
            source_count=_independent_source_count(candidate),
            recent_posts=posts,
            account_label=label,
            embedding_similarity=semantic.get(key),
            topic_terms=topic_terms,
            person_confidence=confidence_points,
            planned_weights=True,
        )
        lexical = bm25.get(key, 0.0)
        semantic_norm = min(1.0, max(0.0, (semantic.get(key, 0.2) - 0.2) / 0.6))
        relevance = round(35 * (0.60 * lexical + 0.40 * semantic_norm))
        if not semantic:
            relevance = round(35 * lexical)
        public_evidence = [evidence for evidence in candidate.evidence if evidence.type != "x_post"]
        public_queries = {evidence.query for evidence in public_evidence if evidence.query}
        matching_recent_posts = _matching_topic_post_count(posts, topic_terms)
        bio_relevant = any(
            text_matches_query(profile.bio or "", term)
            for term in topic_terms
        )
        followers = profile.followers.estimated or 0
        # One matching post is discovery evidence, not proof of sustained
        # expertise. A complete five-post sample may provide limited support;
        # an incomplete sample receives an even lower relevance ceiling.
        if matching_recent_posts <= 1 and not bio_relevant and not public_evidence:
            relevance = min(relevance, 8 if len(posts) == 5 else 5)
        if followers < 100 and not public_evidence:
            relevance = min(relevance, 8)
        if _looks_suspicious(profile):
            relevance = min(relevance, 5)
        # Repeated topical public-list support can rescue established experts
        # whose latest timeline sample does not repeat their niche verbatim.
        if followers >= 1_000 and len(public_queries) >= 2:
            relevance = max(relevance, 18)
        elif followers >= 1_000 and public_evidence:
            relevance = max(relevance, 12)
        item.score_breakdown.topic_relevance = relevance
        item.score_breakdown.total = (
            relevance + item.score_breakdown.authority + item.score_breakdown.followers
            + item.score_breakdown.recent_activity + item.score_breakdown.engagement
            + item.score_breakdown.person_confidence
        )
        item.relevance_evidence.extend([
            f"BM25 relevance (normalized): {lexical:.3f}",
            f"Topical posts in latest sample: {matching_recent_posts}/{len(posts)}",
        ])
        scored.append(item)
    scored.sort(key=lambda item: (-item.score_breakdown.total, -pass_one_by_handle[item.handle.lower()], item.handle.lower()))
    results = scored[:n]
    for rank, result in enumerate(results, 1):
        result.rank = rank
    logger.info("[7/8] Hard-ranking: complete; selected %d / requested %d", len(results), n)
    funnel.append(("output", len(results)))

    rich_results = []
    for result in results:
        data = _result_to_rich_dict(result, {}, {}, {})
        rich_results.append(data)
    output = _public_output(query, rich_results)
    if output_path is None:
        output_path = settings.data_dir / f"{_safe_filename(query)}_x_influencers.json"
    logger.info("[8/8] Saving results: writing %s", output_path)
    save_json(output, output_path)
    maybe_save_mongo(output, settings.mongodb_url)
    logger.info("[8/8] Saving results: complete in %.1f seconds", time.monotonic() - started)
    _log_funnel(funnel, n)
    return output


def run(
    query: str,
    n: int,
    settings: Settings,
    output_path: Path | None = None,
    **request: Any,
) -> dict[str, Any]:
    return asyncio.run(run_pipeline(query, n, settings, output_path, **request))


async def _safe_x_post_search(
    searcher: XPostSearcher,
    topic_terms: list[str],
    **options: Any,
) -> dict[str, list[Any]]:
    try:
        return await asyncio.wait_for(
            searcher.search(topic_terms, **options),
            timeout=240,
        )
    except Exception as exc:
        logger.warning("X Latest discovery failed; continuing with public sources: %s", exc)
        return {term: [] for term in topic_terms}


async def _safe_public_discovery(
    topic_terms: list[str],
    fetcher: PlaywrightFetcher,
    **options: Any,
) -> dict[str, Candidate]:
    try:
        return await asyncio.wait_for(
            discover_public_candidates(topic_terms, fetcher, **options),
            timeout=360,
        )
    except Exception as exc:
        logger.warning("Public discovery failed or timed out: %s", exc)
        return {}


def _public_output(query: str, results: list[dict[str, Any]]) -> dict[str, Any]:
    """Return the stable JSON contract written to disk and printed by the CLI."""
    output = {
        "query": query,
        "platform": "X",
        "generated_at": datetime.now().astimezone().isoformat(timespec="seconds"),
        "results": results,
    }
    return output


def _evidence_posts(candidates: dict[str, Candidate]) -> dict[str, list[dict[str, Any]]]:
    output: dict[str, list[dict[str, Any]]] = {}
    for key, candidate in candidates.items():
        posts = []
        for evidence in candidate.evidence:
            if evidence.type != "x_post":
                continue
            posts.append({
                "url": evidence.post_url,
                "created_at": evidence.posted_at,
                "text": evidence.text,
                "likes": evidence.likes,
                "reposts": evidence.reposts,
                "replies": evidence.replies,
                "views": evidence.views,
                "is_pinned": False,
            })
        output[key] = _dedupe_posts(posts)
    return output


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


def _post_year(post: dict[str, Any]) -> int | None:
    value = post.get("created_at") or post.get("posted_at")
    if not value:
        return None
    try:
        return datetime.fromisoformat(str(value).replace("Z", "+00:00")).year
    except (TypeError, ValueError):
        return None


def _has_current_year_post(posts: list[dict[str, Any]], year: int) -> bool:
    return any(_post_year(post) == year for post in posts)


def _independent_source_count(candidate: Candidate) -> int:
    sources = {
        evidence.source_domain
        for evidence in candidate.evidence
        if evidence.type != "x_post" and evidence.source_domain
    }
    return len(sources)


def _has_public_evidence(candidate: Candidate) -> bool:
    return any(evidence.type != "x_post" for evidence in candidate.evidence)


def _has_x_evidence(candidate: Candidate) -> bool:
    return any(evidence.type == "x_post" for evidence in candidate.evidence)


def _balanced_shortlist(
    ranked: list[tuple[Any, ...]],
    *,
    total: int = 50,
    per_source: int = 25,
) -> list[tuple[Any, ...]]:
    public_pool = [item for item in ranked if _has_public_evidence(item[2])]
    x_pool = [item for item in ranked if not _has_public_evidence(item[2]) and _has_x_evidence(item[2])]
    shortlist = [*public_pool[:per_source], *x_pool[:per_source]]
    selected_keys = {item[1].handle.lower() for item in shortlist}
    for item in ranked:
        if len(shortlist) >= total:
            break
        key = item[1].handle.lower()
        if key not in selected_keys:
            shortlist.append(item)
            selected_keys.add(key)
    return shortlist


def _soft_rank(profile: XProfile, candidate: Candidate, posts: list[dict[str, Any]]) -> float:
    followers = profile.followers.estimated or 0
    reach = min(1.0, math.log10(followers + 1) / 7)
    engagements = [
        (post.get("likes") or 0) + 2 * (post.get("reposts") or 0) + 1.5 * (post.get("replies") or 0)
        for post in posts
    ]
    average_engagement = sum(engagements) / len(engagements) if engagements else 0.0
    efficiency = average_engagement / max(followers, 1_000)
    engagement = min(1.0, math.log10(average_engagement + 1) / 4) * 0.6 + min(1.0, efficiency * 1000) * 0.4
    independent = min(1.0, _independent_source_count(candidate) / 3)
    public_ranks = [item.source_rank for item in candidate.evidence if item.source_rank]
    list_rank = 1 / math.sqrt(min(public_ranks)) if public_ranks else 0.0
    topic_posts = min(1.0, sum(1 for item in candidate.evidence if item.type == "x_post") / 4)
    return reach * 0.25 + engagement * 0.30 + independent * 0.20 + list_rank * 0.10 + topic_posts * 0.15


def _identity_key(value: str | None) -> str:
    import re
    return re.sub(r"[^a-z0-9]", "", (value or "").casefold())


def _is_requester_handle(handle: str, company_name: str | None, company_domain: str | None) -> bool:
    handle_key = _identity_key(handle)
    requester_keys = {
        _identity_key(company_name),
        _identity_key((company_domain or "").split(".", 1)[0]),
    } - {""}
    return any(
        len(key) >= 6 and (handle_key == key or handle_key.startswith(key))
        for key in requester_keys
    )


def _looks_suspicious(profile: XProfile) -> bool:
    text = f"{profile.name or ''} {profile.bio or ''}".casefold()
    markers = ("followers ·", "ai脱衣", "飞机：", "群：")
    return any(marker in text for marker in markers)


def _person_confidence(profile: XProfile, label: str | None, candidate: Candidate) -> int:
    if _looks_suspicious(profile):
        return 0
    followers = profile.followers.estimated or 0
    has_public_support = any(evidence.type != "x_post" for evidence in candidate.evidence)
    if followers < 100 and not has_public_support:
        return 1
    return 5 if label == "person_name" else 2


def _ranking_document(profile: XProfile, posts: list[dict[str, Any]]) -> str:
    sample = _latest_five_posts(posts)
    post_text = " ".join(str(post.get("text") or "") for post in sample)
    return f"{profile.bio or ''} {post_text}".strip()


def _matching_topic_post_count(posts: list[dict[str, Any]], topic_terms: list[str]) -> int:
    return sum(
        any(text_matches_query(str(post.get("text") or ""), term) for term in topic_terms)
        for post in _latest_five_posts(posts)
    )


def _latest_five_posts(posts: list[dict[str, Any]]) -> list[dict[str, Any]]:
    non_pinned = [post for post in _dedupe_posts(posts) if not post.get("is_pinned")]
    return sorted(
        non_pinned,
        key=lambda post: str(post.get("created_at") or post.get("posted_at") or ""),
        reverse=True,
    )[:5]


def _tokens(text: str) -> list[str]:
    import re
    return re.findall(r"[a-z0-9]+", text.casefold())


def _bm25_scores(documents: dict[str, str], topic_terms: list[str]) -> dict[str, float]:
    if not documents:
        return {}
    query_tokens = _tokens(" ".join(topic_terms))
    docs = {key: _tokens(text) for key, text in documents.items()}
    average_length = sum(len(tokens) for tokens in docs.values()) / max(1, len(docs))
    document_frequency = {
        term: sum(1 for tokens in docs.values() if term in tokens)
        for term in set(query_tokens)
    }
    raw: dict[str, float] = {}
    for key, tokens in docs.items():
        score = 0.0
        for term in query_tokens:
            frequency = tokens.count(term)
            if not frequency:
                continue
            idf = math.log(1 + (len(docs) - document_frequency[term] + 0.5) / (document_frequency[term] + 0.5))
            denominator = frequency + 1.5 * (1 - 0.75 + 0.75 * len(tokens) / max(1, average_length))
            score += idf * frequency * 2.5 / denominator
        raw[key] = score
    maximum = max(raw.values(), default=0.0)
    return {key: score / maximum if maximum else 0.0 for key, score in raw.items()}


def _result_to_rich_dict(
    result: Any,
    profiles_by_handle: dict[str, XProfile],
    x_search_rank: dict[str, int],
    x_card_meta: dict[str, dict[str, Any]],
) -> dict[str, Any]:
    data = result.to_dict()
    for field in (
        "engagement_metrics",
        "candidate_evidence",
        "confidence",
        "source_status",
        "profile_fetch_error",
        "pass_1_score",
        "plan_score_breakdown",
        "score_evidence",
    ):
        data.pop(field, None)
    data["discovery_source_count"] = len(result.discovery_sources)
    return data


# Compatibility helpers retained for callers of the previous public module API.
def _has_usable_recent_posts(posts: list[dict[str, Any]]) -> bool:
    return bool(posts) and any(
        int(post.get("likes") or 0) + int(post.get("reposts") or 0) + int(post.get("replies") or 0) > 0
        for post in posts
    )


def _looks_like_follow_back_account(profile: XProfile) -> bool:
    followers = profile.followers.estimated or 0
    following = profile.following.estimated or 0
    return followers > 0 and following >= followers * 0.5


def _score_profiles(
    profiles: list[XProfile],
    *,
    query: str,
    candidates: dict[str, Candidate],
    x_search_rank: dict[str, int],
    classification_labels: dict[str, str],
    embedding_similarities: dict[str, float] | None = None,
    recent_posts_by_handle: dict[str, list[dict[str, Any]]] | None = None,
) -> tuple[list[Any], dict[str, int]]:
    scored = []
    stats = {"skipped_fetch_or_followers": 0, "companies_discarded": 0, "low_relevance": 0, "scored": 0}
    for profile in profiles:
        key = profile.handle.lower()
        if profile.source_status != "ok" or profile.followers.estimated is None:
            stats["skipped_fetch_or_followers"] += 1
            continue
        label = classification_labels.get(key)
        if classify_account(profile, llm_label=label) == "company_name":
            stats["companies_discarded"] += 1
            continue
        candidate = candidates.get(key, Candidate(profile.handle))
        item = score_candidate(
            profile,
            query,
            source_count=max(len(candidate.discovery_sources), int(key in x_search_rank)),
            recent_posts=(recent_posts_by_handle or {}).get(key),
            account_label=label,
            embedding_similarity=(embedding_similarities or {}).get(key),
        )
        if item.score_breakdown.topic_relevance < 8:
            stats["low_relevance"] += 1
            continue
        scored.append(item)
    stats["scored"] = len(scored)
    return scored, stats
