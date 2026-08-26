from x_influencer_discovery.discovery import extract_ranked_list_evidence, public_query_patterns
from x_influencer_discovery.models import CandidateEvidence, TopicBrief
from x_influencer_discovery.pipeline import _ranking_document
from x_influencer_discovery.discovery import Candidate
from x_influencer_discovery.models import XProfile
from x_influencer_discovery.x_post_search import build_latest_search_query, build_latest_search_url


def test_supplied_topic_brief_preserves_related_terms_and_uses_rotated_public_templates():
    related = [
        "Marketing Strategy",
        "Digital Marketing Trends",
        "AI in Marketing",
        "Marketing Automation",
        "Social Media Marketing",
    ]
    brief = TopicBrief.build("Marketing", related)

    assert brief.related_terms == related
    assert brief.topic_terms(6) == ["Marketing", *related]
    assert public_query_patterns(brief.topic_terms(6)) == [
        "top 40 Marketing influencers on X",
        "best Marketing experts to follow on X",
        "Marketing thought leaders to follow on X",
        "top 40 Marketing Strategy influencers on X",
        "best Digital Marketing Trends experts to follow on X",
        "AI in Marketing thought leaders to follow on X",
        "top 40 Marketing Automation influencers on X",
        "best Social Media Marketing experts to follow on X",
    ]


def test_ranked_list_extraction_retains_order_and_context():
    html = """
    <ol>
      <li>1. <a href="https://x.com/annhandley">Ann Handley</a> Author and marketer</li>
      <li>2. <a href="https://twitter.com/randfish">Rand Fishkin</a> Founder and audience researcher</li>
    </ol>
    """
    items = extract_ranked_list_evidence(
        html,
        "https://x.feedspot.com/marketing_twitter_influencers/",
        query="Marketing",
        source_title="Top Marketing Influencers",
    )

    assert [handle for handle, _ in items] == ["annhandley", "randfish"]
    assert [evidence.source_rank for _, evidence in items] == [1, 2]
    assert items[0][1].source_domain == "x.feedspot.com"
    assert items[0][1].source_name == "Ann Handley"


def test_x_latest_search_is_post_based():
    query = build_latest_search_query("AI in Marketing")
    url = build_latest_search_url("AI in Marketing")
    assert query == '"AI in Marketing" min_faves:200 -is:retweet lang:en'
    assert "f=live" in url


def test_ranking_document_uses_bio_and_latest_five_posts_once():
    profile = XProfile(
        name="Brian",
        handle="brian",
        profile_url="https://x.com/brian",
        bio="Mega Man and Rockman news",
    )
    posts = [
        {"url": f"https://x.com/brian/status/{index}", "created_at": f"2026-08-{index:02d}T00:00:00Z", "text": f"post-{index}"}
        for index in range(1, 7)
    ]
    posts.append({"url": "https://x.com/brian/status/pinned", "created_at": "2026-08-20T00:00:00Z", "text": "pinned-copy", "is_pinned": True})

    document = _ranking_document(profile, posts)

    assert document.startswith("Mega Man and Rockman news")
    assert "post-6" in document and "post-2" in document
    assert "post-1" not in document and "pinned-copy" not in document
    assert document.count("post-6") == 1


def test_candidate_evidence_omits_empty_fields_from_output_json():
    evidence = CandidateEvidence(type="x_post", query="Marketing", post_url="https://x.com/a/status/1")
    assert evidence.to_dict() == {
        "type": "x_post",
        "query": "Marketing",
        "post_url": "https://x.com/a/status/1",
    }


def test_public_candidate_evidence_deduplicates_same_article_across_queries():
    candidate = Candidate("codyplof")
    source_url = "https://x.feedspot.com/marketing_twitter_influencers/"
    candidate.add_evidence(CandidateEvidence(
        type="ranked_public_list",
        query="Marketing Automation",
        source_url=source_url,
        source_domain="x.feedspot.com",
        source_rank=2,
    ))
    candidate.add_evidence(CandidateEvidence(
        type="ranked_public_list",
        query="Social Media Marketing",
        source_url=source_url,
        source_domain="x.feedspot.com",
        source_rank=2,
    ))

    assert len(candidate.evidence) == 1
    assert candidate.evidence[0].query == "Marketing Automation"
    assert candidate.discovery_sources == {source_url}


def test_ranked_list_evidence_replaces_same_article_search_snippet():
    candidate = Candidate("codyplof")
    source_url = "https://example.com/marketing-list"
    candidate.add_evidence(CandidateEvidence(
        type="public_search_result",
        query="Marketing",
        source_url=source_url,
    ))
    candidate.add_evidence(CandidateEvidence(
        type="ranked_public_list",
        query="Marketing",
        source_url=source_url,
        source_rank=2,
    ))

    assert len(candidate.evidence) == 1
    assert candidate.evidence[0].type == "ranked_public_list"
    assert candidate.evidence[0].source_rank == 2
