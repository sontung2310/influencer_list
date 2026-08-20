from x_influencer_discovery.extractors import estimate_count, extract_x_profile_from_html, normalize_handle
from x_influencer_discovery.scoring import classify_account, score_candidate
from x_influencer_discovery.evaluation import compare_outputs
from x_influencer_discovery.discovery import query_patterns
from x_influencer_discovery.querying import query_terms
from x_influencer_discovery.models import CountValue, XProfile
from x_influencer_discovery.discovery import Candidate
from x_influencer_discovery.pipeline import _has_usable_recent_posts, _looks_like_follow_back_account, _score_profiles
from x_influencer_discovery.storage import maybe_save_mongo
from unittest.mock import patch
import sys
from types import SimpleNamespace


def test_estimate_count_handles_k_m_and_commas():
    assert estimate_count("1.7M") == 1_700_000
    assert estimate_count("531.6K") == 531_600
    assert estimate_count("1,101") == 1101
    assert estimate_count(None) is None


def test_extract_x_profile_from_static_html():
    html = '''
    <html><head>
      <title>Jane Doe (@janedoe) / X</title>
      <meta property="og:description" content="AI researcher. Building agents and machine learning systems.">
      <meta property="og:image" content="https://pbs.twimg.com/profile_images/jane_doe.jpg">
    </head><body>
      <div class="font-bold">123</div><div>Following</div>
      <div class="font-bold">45.6K</div><div>Followers</div>
      <time datetime="2026-08-01T12:00:00.000Z"></time>
    </body></html>
    '''
    profile = extract_x_profile_from_html("janedoe", html)
    assert profile.name == "Jane Doe"
    assert profile.bio.startswith("AI researcher")
    assert profile.profile_img_url == "https://pbs.twimg.com/profile_images/jane_doe.jpg"
    assert profile.followers.estimated == 45_600
    assert profile.following.estimated == 123
    assert profile.recent_activity.latest_visible_post_at is None
    assert profile.recent_activity.status == "unknown_unverified_static_timestamp"
    assert "2026-08-01T12:00:00.000Z" in profile.recent_activity.evidence


def test_normalize_handle_filters_noise():
    assert normalize_handle("https://x.com/AndrewYNg") == "AndrewYNg"
    assert normalize_handle("@karpathy") == "karpathy"
    assert normalize_handle("intent") is None


def test_handle_extraction_accepts_x_urls_not_bare_at_words():
    from x_influencer_discovery.extractors import extract_handles_from_html

    assert extract_handles_from_html("Follow @context and @andrewyng") == set()
    assert extract_handles_from_html('See <a href="https://x.com/AndrewYNg">@andrewyng</a>') == {"AndrewYNg"}


def test_score_candidate_uses_public_source_consensus_not_manual_hints():
    profile = extract_x_profile_from_html("janedoe", '''
    <title>Jane Doe (@janedoe) / X</title>
    <meta property="og:description" content="AI and machine learning educator. Deep learning.">
    <div class="font-bold">1.7M</div><div>Followers</div>
    ''')
    scored_low_sources = score_candidate(profile, query="AI", source_count=1)
    scored_many_sources = score_candidate(profile, query="AI", source_count=5)
    assert scored_many_sources.score_breakdown.authority > scored_low_sources.score_breakdown.authority
    assert scored_many_sources.score_breakdown.total > scored_low_sources.score_breakdown.total
    assert "AI" in scored_many_sources.niche


def test_high_follower_profile_from_topical_source_is_not_rejected_for_sparse_bio():
    profile = XProfile(
        name="Podcast Host",
        handle="podcasthost",
        profile_url="https://x.com/podcasthost",
        bio="Interested in robots and humans.",
        followers=CountValue("5M", 5_000_000),
    )
    scored = score_candidate(profile, query="Artificial Intelligence", source_count=1)
    assert scored.score_breakdown.topic_relevance == 8
    assert scored.score_breakdown.followers >= 19


def test_quality_guards_reject_empty_engagement_and_follow_back_patterns():
    assert _has_usable_recent_posts([{"likes": 0, "reposts": 0, "replies": 0}]) is False
    assert _has_usable_recent_posts([{"likes": 1, "reposts": 0, "replies": 0}]) is True
    profile = XProfile(
        name="Tech Marketing",
        handle="techmarketing",
        profile_url="https://x.com/techmarketing",
        bio="Marketing",
        followers=CountValue("440K", 440_000),
        following=CountValue("359K", 359_000),
    )
    assert _looks_like_follow_back_account(profile) is True


def test_classify_account_uses_two_llm_labels_without_keyword_blocking():
    profile = extract_x_profile_from_html("publication", '''
    <title>Search Example (@publication) / X</title>
    <meta property="og:description" content="News & analysis on SEO and PPC. Sister to @events. Stay in the loop.">
    <div class="font-bold">100K</div><div>Followers</div>
    ''')
    assert classify_account(profile, llm_label="company_name") == "company_name"
    assert classify_account(profile) == "person_name"


def test_query_patterns_are_generic_for_any_field():
    ai_patterns = query_patterns("AI")
    climate_patterns = query_patterns("Climate Tech")
    assert any("AI" in p for p in ai_patterns)
    assert any("Climate Tech" in p for p in climate_patterns)
    assert not any("AndrewYNg" in p or "karpathy" in p for p in ai_patterns)


def test_compare_outputs_detects_matching_top_results():
    expected = {"results": [{"rank": 1, "handle": "a", "followers": {"estimated": 100}}, {"rank": 2, "handle": "b"}]}
    actual = {"results": [{"rank": 1, "handle": "a", "followers": {"estimated": 101}}, {"rank": 2, "handle": "b"}]}
    report = compare_outputs(actual, expected, top_n=2)
    assert report["correct"] is True
    assert report["handle_overlap_ratio"] == 1.0


def test_model_seed_does_not_bypass_observed_relevance():
    profile = XProfile(
        name="Unrelated Person",
        handle="unrelated",
        profile_url="https://x.com/unrelated",
        bio="Booking and features",
        followers=CountValue("10K", 10_000),
    )
    common = {
        "profiles": [profile],
        "query": "F&B",
        "candidates": {"unrelated": Candidate("unrelated", {"x-search"})},
        "x_search_rank": {"unrelated": 1},
        "classification_labels": {"unrelated": "person_name"},
    }
    scored, _ = _score_profiles(**common)
    assert scored == []


def test_mongo_insert_does_not_mutate_output():
    class Collection:
        def insert_one(self, value):
            value["_id"] = object()

    class Database:
        def __getitem__(self, name):
            return Collection()

    class Client:
        def __init__(self, *args, **kwargs):
            self.closed = False

        def __getitem__(self, name):
            return Database()

        def close(self):
            self.closed = True

    output = {"results": []}
    with patch.dict(sys.modules, {"pymongo": SimpleNamespace(MongoClient=Client)}):
        maybe_save_mongo(output, "mongodb://localhost")
    assert output == {"results": []}
