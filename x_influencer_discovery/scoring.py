from __future__ import annotations

import math
from .models import ScoreBreakdown, ScoredInfluencer, XProfile
from .relevance import hybrid_relevance
from .x_profile_posts import build_engagement_metrics, engagement_score, recent_activity_score

def follower_score(count: int | None, max_score: int = 30) -> int:
    if not count:
        return 0
    # A smooth log scale gives specialists useful reach credit without letting
    # celebrity-sized accounts dominate the result.
    return min(max_score, max(1, round(math.log10(count + 1) / 7 * max_score)))


def classify_account_label(profile: XProfile, llm_label: str | None = None) -> str:
    """Return only the two downstream labels requested by the user.

    `llm_label` is expected to come from gpt-5-nano. If it is unavailable or
    invalid, default to person_name so the pipeline does not discard candidates
    from deterministic/company-handle heuristics.
    """
    return llm_label if llm_label in {"person_name", "company_name"} else "person_name"


def classify_account(profile: XProfile, llm_label: str | None = None) -> str:
    return classify_account_label(profile, llm_label=llm_label)


def infer_niche(profile: XProfile, query: str) -> list[str]:
    query_norm = query.strip()
    niches: list[str] = []
    if query_norm:
        niches.append(query_norm)
    deduped = []
    for niche in niches:
        if niche and niche not in deduped:
            deduped.append(niche)
    return deduped[:4] or [query_norm]


def topic_relevance_score(
    profile: XProfile,
    query: str,
    embedding_similarity: float | None = None,
    recent_posts: list[dict] | None = None,
    topic_terms: list[str] | None = None,
) -> tuple[int, list[str]]:
    relevance = hybrid_relevance(
        profile.bio or "", recent_posts or [], topic_terms or [query], semantic_similarity=embedding_similarity
    )
    score = round(40 * relevance["hybrid_relevance"])
    evidence = []
    if profile.bio:
        evidence.append(f"Public X bio: {profile.bio[:220]}")
    if relevance["bio_hits"]:
        evidence.append("Public X bio contains related terms: " + ", ".join(relevance["bio_hits"][:8]))
    if embedding_similarity is not None:
        evidence.append(f"Normalized local semantic similarity: {relevance['semantic_similarity']:.2f}")
    post_hits = sorted({hit for hits in relevance["post_hits"] for hit in hits})
    if post_hits:
        evidence.append("Recent X posts contain related terms: " + ", ".join(post_hits[:8]))
    return score, evidence


def score_candidate(
    profile: XProfile,
    query: str,
    source_count: int = 0,
    recent_posts: list[dict] | None = None,
    account_label: str | None = None,
    embedding_similarity: float | None = None,
    topic_terms: list[str] | None = None,
) -> ScoredInfluencer:
    account_type = classify_account(profile, llm_label=account_label)
    topic_score, evidence = topic_relevance_score(
        profile,
        query,
        embedding_similarity,
        recent_posts=recent_posts,
        topic_terms=topic_terms,
    )
    # This is run-local appearance frequency, not a discovery-source authority
    # bonus. It does not affect relevance or eligibility.
    frequency = min(10, max(0, source_count) * 2)
    if source_count:
        evidence.append(f"Appeared {source_count} time(s) during this run.")
    fscore = follower_score(profile.followers.estimated, max_score=20)
    engagement_metrics = build_engagement_metrics(recent_posts or [], follower_estimate=profile.followers.estimated)
    recent = recent_activity_score(profile.recent_activity, max_score=15)
    eng = engagement_score(engagement_metrics, max_score=15)
    total = topic_score + frequency + fscore + recent + eng
    return ScoredInfluencer(
        rank=0,
        name=profile.name,
        handle=profile.handle,
        profile_url=profile.profile_url,
        profile_img_url=profile.profile_img_url,
        account_type=account_type,
        bio=profile.bio,
        followers=profile.followers,
        following=profile.following,
        niche=infer_niche(profile, query),
        relevance_evidence=evidence,
        recent_activity=profile.recent_activity,
        recent_posts=recent_posts or None,
        engagement_metrics=engagement_metrics,
        discovery_sources=profile.discovery_sources,
        score_breakdown=ScoreBreakdown(
            topic_relevance=topic_score,
            frequently_appeared=frequency,
            followers=fscore,
            recent_activity=recent,
            engagement=eng,
            total=total,
        ),
        confidence="high" if source_count >= 3 and profile.bio else "medium",
    )
