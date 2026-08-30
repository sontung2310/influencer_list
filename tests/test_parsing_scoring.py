from x_influencer_discovery.extractors import estimate_count, extract_x_profile_from_html, normalize_handle
from x_influencer_discovery.scoring import classify_account, score_candidate
from x_influencer_discovery.evaluation import compare_outputs
from x_influencer_discovery.discovery import query_patterns
from x_influencer_discovery.querying import query_terms
from x_influencer_discovery.models import CountValue, RenderedProfileSurface, XProfile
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


def test_extract_x_profile_parses_authenticated_rendered_follower_link():
    html = """
    <html><head>
      <title>Amanda (@THECOOLISSUE) / X</title>
      <meta property="og:description" content="Magazine and culture coverage.">
    </head><body>
      <a href="/THECOOLISSUE/verified_followers"><span>69.3K</span><span>Followers</span></a>
      <a href="/THECOOLISSUE/following"><span>1,101</span><span>Following</span></a>
    </body></html>
    """

    profile = extract_x_profile_from_html("THECOOLISSUE", html)

    assert profile.followers.estimated == 69_300
    assert profile.following.estimated == 1_101


def test_rendered_profile_surface_supersedes_generic_x_meta_and_keeps_canonical_url():
    html = """
    <title>Jane Doe (@janedoe) / X</title>
    <meta content="X (formerly Twitter)" property="og:site_name">
    <meta content="https://abs.twimg.com/rweb/ssr/default/v2/og/image.png" property="og:image">
    <div class="font-bold">12K</div><div>Followers</div>
    """

    profile = extract_x_profile_from_html(
        "janedoe",
        html,
        rendered_surface=RenderedProfileSurface(
            bio="Marketing automation strategist.",
            profile_img_url="https://pbs.twimg.com/profile_images/jane.jpg",
            canonical_url="https://x.com/janedoe",
        ),
    )

    assert profile.bio == "Marketing automation strategist."
    assert profile.profile_img_url == "https://pbs.twimg.com/profile_images/jane.jpg"
    assert profile.profile_url == "https://x.com/janedoe"


def test_normalize_handle_filters_noise():
    assert normalize_handle("https://x.com/AndrewYNg") == "AndrewYNg"
    assert normalize_handle("https://notx.com/AndrewYNg") is None
    assert normalize_handle("@karpathy") == "karpathy"
    assert normalize_handle("intent") is None


def test_handle_extraction_accepts_x_urls_not_bare_at_words():
    from x_influencer_discovery.extractors import extract_handles_from_html

    assert extract_handles_from_html("Follow @context and @andrewyng") == set()
    assert extract_handles_from_html('See <a href="https://x.com/AndrewYNg">@andrewyng</a>') == {"AndrewYNg"}


def test_score_candidate_uses_run_appearance_frequency_without_changing_relevance():
    profile = extract_x_profile_from_html("janedoe", '''
    <title>Jane Doe (@janedoe) / X</title>
    <meta property="og:description" content="AI and machine learning educator. Deep learning.">
    <div class="font-bold">1.7M</div><div>Followers</div>
    ''')
    scored_low_sources = score_candidate(profile, query="AI", source_count=1)
    scored_many_sources = score_candidate(profile, query="AI", source_count=5)
    assert scored_low_sources.score_breakdown.frequently_appeared == 1
    assert scored_many_sources.score_breakdown.frequently_appeared == 5
    assert scored_many_sources.score_breakdown.frequently_appeared > scored_low_sources.score_breakdown.frequently_appeared
    assert scored_many_sources.score_breakdown.topic_relevance == scored_low_sources.score_breakdown.topic_relevance
    assert scored_many_sources.score_breakdown.total > scored_low_sources.score_breakdown.total
    assert "AI" in scored_many_sources.niche


def test_score_candidate_uses_the_requested_100_point_allocation():
    profile = extract_x_profile_from_html("janedoe", '''
    <title>Jane Doe (@janedoe) / X</title>
    <meta property="og:description" content="AI and machine learning educator. Deep learning.">
    <div class="font-bold">1.7M</div><div>Followers</div>
    ''')
    scored = score_candidate(profile, query="AI", source_count=20)

    assert scored.score_breakdown.topic_relevance <= 30
    assert scored.score_breakdown.followers <= 30
    assert scored.score_breakdown.frequently_appeared == 5
    assert scored.score_breakdown.recent_activity <= 15
    assert scored.score_breakdown.engagement <= 20
    assert scored.score_breakdown.total <= 100


def test_high_followers_and_discovery_appearance_do_not_create_topic_relevance():
    profile = XProfile(
        name="Podcast Host",
        handle="podcasthost",
        profile_url="https://x.com/podcasthost",
        bio="Interested in robots and humans.",
        followers=CountValue("5M", 5_000_000),
    )
    scored = score_candidate(profile, query="Artificial Intelligence", source_count=1)
    assert scored.score_breakdown.topic_relevance == 0
    assert scored.score_breakdown.followers >= 19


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
