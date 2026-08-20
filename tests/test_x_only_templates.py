from x_influencer_discovery.discovery import query_patterns


def test_generic_search_templates_use_x_not_twitter():
    patterns = query_patterns("Marketing")
    assert len(patterns) == 3
    assert all("Twitter" not in p and "twitter" not in p for p in patterns)
    assert all(" X" in p or " on X" in p for p in patterns)
    assert patterns == [
        "top Marketing influencers X",
        "top 10 Marketing influencers X",
        "best Marketing experts to follow on X",
    ]
