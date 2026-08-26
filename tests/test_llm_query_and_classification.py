import json
import sys
from types import SimpleNamespace

from x_influencer_discovery.discovery import query_patterns
from x_influencer_discovery.llm import ArticleLinkFilter
from x_influencer_discovery.querying import query_expansions
from x_influencer_discovery.scoring import classify_account_label
from x_influencer_discovery.models import XProfile
from x_influencer_discovery.scoring import topic_relevance_score
from x_influencer_discovery.querying import text_matches_query
from x_influencer_discovery.local_classifier import LocalProfileClassifier


def test_query_expansion_is_deterministic_and_uses_local_aliases():
    assert query_expansions("Marketing") == ["Marketing"]
    assert query_expansions("Artificial Intelligence") == [
        "Artificial Intelligence", "ai", "machine learning", "ml",
    ]


def test_initialism_with_ampersand_does_not_create_false_positive_tokens():
    assert query_expansions("F&B") == ["F&B"]


def test_abbreviation_relevance_does_not_match_unrelated_initials():
    initials_only = XProfile(
        name="F B Person",
        handle="fbperson",
        profile_url="https://x.com/fbperson",
        bio="Writer and investor",
    )
    assert topic_relevance_score(initials_only, "F&B")[0] == 0


def test_explicit_related_terms_match_ai_and_machine_learning():
    profile = XProfile(
        name="Andrew Ng",
        handle="andrewyng",
        profile_url="https://x.com/andrewyng",
        bio="AI and machine learning educator",
    )
    score, evidence = topic_relevance_score(
        profile,
        "Artificial Intelligence",
        topic_terms=["Artificial Intelligence", "AI", "machine learning"],
    )
    assert score > 0
    assert any("ai" in item.lower() for item in evidence)


def test_short_query_matches_words_not_substrings():
    assert text_matches_query("AI researcher", "AI") is True
    assert text_matches_query("paid media specialist", "AI") is False
    assert text_matches_query("said hello", "AI") is False


def test_display_name_does_not_count_as_topic_evidence():
    profile = XProfile(
        name="Bruno | Einstein of Marketing",
        handle="bruno_nwogu",
        profile_url="https://x.com/bruno_nwogu",
        title="Bruno | Einstein of Marketing (@bruno_nwogu) / X",
        bio="TEDx Speaker | On a mission to give people skills to live life on their own terms",
    )
    assert topic_relevance_score(profile, "Marketing")[0] == 0


def test_query_patterns_keep_only_three_generic_templates_total():
    patterns = query_patterns("Marketing")
    assert len(patterns) == 3
    assert all("Marketing" in p for p in patterns)
    assert not any("site:x.com" in p or "site:twitter.com" in p for p in patterns)


def test_classification_accepts_only_person_or_company_labels():
    person = XProfile(name="Jane Doe", handle="janedoe", profile_url="https://x.com/janedoe", bio="Founder and marketing consultant")
    company = XProfile(name="Example Inc", handle="openai", profile_url="https://x.com/openai", bio="We build products")
    assert classify_account_label(person, llm_label="person_name") == "person_name"
    assert classify_account_label(company, llm_label="company_name") == "company_name"
    # No company handle hint: if LLM says person_name, even a well-known company handle is not auto-blocked by hardcoded list.
    assert classify_account_label(company, llm_label="person_name") == "person_name"


def test_local_classifier_maps_model_labels_to_pipeline_labels():
    assert LocalProfileClassifier._pipeline_label("residential") == "person_name"
    assert LocalProfileClassifier._pipeline_label("non_residential") == "company_name"
    assert LocalProfileClassifier._pipeline_label("rental") == "company_name"
    # ``unknown`` is a completed model result, so it must not retry an entire
    # successfully fetched queue batch as if the classifier had failed.
    assert LocalProfileClassifier._pipeline_label("unknown") == "person_name"


def test_article_link_filter_keeps_only_model_qualified_ids(monkeypatch):
    calls = []

    class FakeResponses:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(output_text=json.dumps({"qualified_ids": ["article_1", "invented"]}))

    class FakeOpenAI:
        def __init__(self, api_key):
            self.responses = FakeResponses()

    monkeypatch.setitem(sys.modules, "openai", SimpleNamespace(OpenAI=FakeOpenAI))
    articles = [
        {"id": "article_1", "url": "https://example.com/marketing", "title": "Marketing experts", "search_term": "Marketing"},
        {"id": "article_2", "url": "https://example.com/football", "title": "Neymar news", "search_term": "Marketing"},
    ]

    qualified = ArticleLinkFilter("test-key").filter_articles("Marketing", ["AI in Marketing"], articles)

    assert qualified == [articles[0]]
    assert calls[0]["model"] == "gpt-5-nano"
    assert calls[0]["text"]["format"]["type"] == "json_schema"
    assert "snippet" not in calls[0]["input"]
    assert "field is the primary and mandatory subject" in calls[0]["input"]
    assert "reject generic AI influencer lists" in calls[0]["input"]
