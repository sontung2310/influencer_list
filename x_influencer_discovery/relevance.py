"""Deterministic, per-candidate topic relevance helpers.

Neither function receives a candidate batch. Adding an unrelated profile must
never change another profile's relevance or score.
"""

from __future__ import annotations

from collections import Counter
from typing import Any

from .querying import STOPWORDS, lexical_match_details, normalize_lexical_text


def _keyword_weight(distinct_term_count: int) -> float:
    """Saturate repeated keyword importance without an abrupt hard cap."""
    return 2.0 * distinct_term_count / (distinct_term_count + 1)


def _prepare_terms(related_terms: list[str]) -> list[tuple[str, str, tuple[str, ...]]]:
    """Return display term, normalized key, and unique normalized words."""
    prepared: list[tuple[str, str, tuple[str, ...]]] = []
    seen: set[str] = set()
    for raw_term in related_terms:
        display_term = " ".join(str(raw_term).split())
        normalized_term = normalize_lexical_text(display_term)
        if not normalized_term or normalized_term in seen:
            continue
        seen.add(normalized_term)
        words = tuple(dict.fromkeys(
            word for word in normalized_term.split()
            if word not in STOPWORDS
        ))
        if not words:
            continue
        prepared.append((display_term, normalized_term, words))
    return prepared


def _term_weights(
    related_terms: list[str],
) -> tuple[list[tuple[str, str, tuple[str, ...]]], dict[str, float], dict[str, int]]:
    prepared = _prepare_terms(related_terms)
    distinct_term_counts: Counter[str] = Counter(
        word
        for _, _, words in prepared
        for word in set(words)
    )
    word_weights = {
        word: _keyword_weight(count)
        for word, count in distinct_term_counts.items()
    }
    phrase_weights = {
        normalized_term: sum(word_weights[word] for word in words) / len(words)
        for _, normalized_term, words in prepared
    }
    return prepared, phrase_weights, dict(distinct_term_counts)


def _coverage(text: str, related_terms: list[str]) -> tuple[float, list[str]]:
    prepared, phrase_weights, distinct_term_counts = _term_weights(related_terms)
    if not prepared:
        return 0.0, []

    matched_weight = 0.0
    hits: list[str] = []
    for display_term, normalized_term, _ in prepared:
        strength, matched_words = lexical_match_details(normalized_term, text or "")
        if not strength:
            continue
        # A shared generic word such as "marketing" must not create half-credit
        # for every phrase containing it. Partial credit needs a distinctive
        # non-stop word that appears in only one configured term.
        matched_content_words = matched_words - STOPWORDS
        if strength < 1.0 and not any(
            distinct_term_counts[word] == 1 for word in matched_content_words
        ):
            continue
        matched_weight += phrase_weights[normalized_term] * strength
        hits.append(display_term)

    return round(min(1.0, matched_weight / 5.0), 4), hits


def lexical_overlap(bio: str, posts: list[dict[str, Any]], related_terms: list[str]) -> dict[str, Any]:
    """Calculate weighted keyword evidence across a bio and up to five posts.

    A term contributes once per evidence surface, regardless of repeats. The
    fixed five-point evidence budget normalizes each surface. The aggregation
    is 45% bio coverage, 40% average post coverage, and 15% post consistency.
    """
    bio_coverage, bio_hits = _coverage(bio, related_terms)
    surfaces = [_coverage(str(post.get("text") or ""), related_terms) for post in posts[:5]]
    post_coverage = sum(score for score, _ in surfaces) / len(surfaces) if surfaces else 0.0
    post_consistency = sum(score > 0 for score, _ in surfaces) / len(surfaces) if surfaces else 0.0
    value = 0.45 * bio_coverage + 0.40 * post_coverage + 0.15 * post_consistency
    return {
        "lexical_overlap": round(value, 4),
        "bio_coverage": round(bio_coverage, 4),
        "post_coverage": round(post_coverage, 4),
        "post_consistency": round(post_consistency, 4),
        "bio_hits": bio_hits,
        "post_hits": [hits for _, hits in surfaces],
    }


def normalize_semantic_similarity(similarity: float | None) -> float:
    """Normalize a MiniLM cosine score from ``[-1, 1]`` to ``[0, 1]``."""
    if similarity is None:
        return 0.0
    return round(min(1.0, max(0.0, (float(similarity) + 1.0) / 2.0)), 4)


def hybrid_relevance(
    bio: str,
    posts: list[dict[str, Any]],
    related_terms: list[str],
    *,
    semantic_similarity: float | None,
) -> dict[str, Any]:
    """Combine deterministic lexical overlap and local semantic similarity."""
    lexical = lexical_overlap(bio, posts, related_terms)
    semantic = normalize_semantic_similarity(semantic_similarity)
    return {
        **lexical,
        "semantic_similarity": semantic,
        "hybrid_relevance": round(0.60 * lexical["lexical_overlap"] + 0.40 * semantic, 4),
    }
