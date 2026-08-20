from __future__ import annotations

from typing import Any


def normalize_result(result: dict[str, Any]) -> dict[str, Any]:
    return {
        "handle": (result.get("handle") or "").lower(),
        "name": result.get("name"),
        "followers": (result.get("followers") or {}).get("estimated"),
        "rank": result.get("rank"),
    }


def compare_outputs(actual: dict[str, Any], expected: dict[str, Any], top_n: int) -> dict[str, Any]:
    actual_items = [normalize_result(r) for r in actual.get("results", [])[:top_n]]
    expected_items = [normalize_result(r) for r in expected.get("results", [])[:top_n]]
    actual_handles = [r["handle"] for r in actual_items]
    expected_handles = [r["handle"] for r in expected_items]
    overlap = len(set(actual_handles) & set(expected_handles))
    same_order = actual_handles == expected_handles
    ratio = overlap / max(1, min(top_n, len(expected_handles)))
    info_matches = []
    for a, e in zip(actual_items, expected_items):
        follower_close = True
        if a["followers"] is not None and e["followers"] is not None:
            follower_close = abs(a["followers"] - e["followers"]) <= max(1000, e["followers"] * 0.05)
        info_matches.append(a["handle"] == e["handle"] and follower_close)
    return {
        "correct": same_order and all(info_matches),
        "same_ranking": same_order,
        "handle_overlap_ratio": ratio,
        "matching_handles": sorted(set(actual_handles) & set(expected_handles)),
        "actual_handles": actual_handles,
        "expected_handles": expected_handles,
        "info_match_ratio": sum(info_matches) / max(1, len(info_matches)),
    }
