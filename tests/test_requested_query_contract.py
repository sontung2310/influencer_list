from x_influencer_discovery.discovery import query_patterns
from x_influencer_discovery.x_people_search import people_search_queries
from x_influencer_discovery.config import Settings
from x_influencer_discovery.pipeline import _public_output, _result_to_rich_dict, run
from x_influencer_discovery.__main__ import _output_stem, _related_terms

import pytest


def test_x_people_search_uses_input_query_only():
    assert people_search_queries("Marketing") == ["Marketing"]
    assert people_search_queries(" AI ") == ["AI", "artificial intelligence", "machine learning", "ml"]


def test_public_web_search_uses_three_x_only_queries_with_number():
    patterns = query_patterns("Marketing", num_queries=3)
    assert patterns == [
        "top Marketing influencers X",
        "top 10 Marketing influencers X",
        "best Marketing experts to follow on X",
    ]
    assert all("Twitter" not in p and "twitter" not in p for p in patterns)


def test_pipeline_rejects_invalid_input_before_network_calls():
    with pytest.raises(ValueError, match="query must not be empty"):
        run("  ", 5, Settings())
    with pytest.raises(ValueError, match="n must be at least 1"):
        run("Marketing", 0, Settings())


def test_related_terms_are_one_comma_separated_argument():
    assert _related_terms("Marketing Strategy, AI in Marketing, Social Media Marketing") == [
        "Marketing Strategy",
        "AI in Marketing",
        "Social Media Marketing",
    ]


def test_default_output_stem_is_safe_and_predictable():
    assert _output_stem("Digital Marketing & AI") == "digital_marketing_ai"


def test_final_output_keeps_only_the_public_contract_fields():
    output = _public_output("Marketing", [])
    assert set(output) == {"query", "platform", "generated_at", "results"}


def test_final_result_omits_internal_ranking_and_diagnostic_fields():
    class Result:
        handle = "janedoe"
        discovery_sources = ["https://example.com/list"]

        def to_dict(self):
            return {
                "handle": self.handle,
                "engagement_metrics": {},
                "candidate_evidence": [],
                "confidence": "high",
                "source_status": "ok",
                "profile_fetch_error": None,
                "pass_1_score": 0.5,
                "plan_score_breakdown": {},
                "score_evidence": {},
            }

    result = _result_to_rich_dict(Result(), {}, {}, {})
    removed = {
        "engagement_metrics",
        "candidate_evidence",
        "confidence",
        "source_status",
        "profile_fetch_error",
        "pass_1_score",
        "plan_score_breakdown",
        "score_evidence",
    }

    assert removed.isdisjoint(result)
    assert result == {"handle": "janedoe", "discovery_source_count": 1}


def test_ranking_pool_sizes_are_fixed():
    from x_influencer_discovery.pipeline import (
        DISCOVERY_POOL_SIZE,
        PROFILE_POOL_SIZE,
        RECENT_POST_POOL_SIZE,
    )

    assert (DISCOVERY_POOL_SIZE, PROFILE_POOL_SIZE, RECENT_POST_POOL_SIZE) == (25, 80, 50)
