from x_influencer_discovery.querying import lexical_match_strength, normalize_lexical_text
from x_influencer_discovery.relevance import lexical_overlap


def test_normalizer_handles_hashtag_camel_case_and_punctuation():
    assert normalize_lexical_text("#MarketingAutomation—B2B/SEO!") == "marketing automation b2b seo"


def test_full_phrase_match_receives_full_credit_after_normalization():
    assert lexical_match_strength("marketing automation", "#MarketingAutomation for SMBs") == 1.0


def test_single_word_from_multi_word_phrase_receives_half_credit():
    assert lexical_match_strength("network reliability", "We build reliable networks") == 0.5


def test_basic_plural_forms_match():
    assert lexical_match_strength("farmer policy", "Farmer policies support rural communities") == 1.0


def test_single_word_match_requires_the_whole_word():
    assert lexical_match_strength("AI", "paid advertising") == 0.0
    assert lexical_match_strength("AI", "AI marketing") == 1.0


def test_overlap_gives_partial_credit_for_a_distinctive_phrase_word():
    result = lexical_overlap("Telecom analyst", [], ["telecommunications", "network reliability"])
    assert result["lexical_overlap"] == 0.0

    result = lexical_overlap("Network analyst", [], ["network reliability"])
    assert result["bio_coverage"] == 0.1
    assert result["lexical_overlap"] == 0.045
