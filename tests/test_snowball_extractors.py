from x_influencer_discovery.extractors import (
    SnowballRelationships,
    extract_following_profile_urls,
    extract_relevant_relationship_urls,
)
from x_influencer_discovery.x_profile_posts import (
    _RecentPostBrowser,
    _extract_relationship_signals_from_page,
    _is_authored_status_href,
)


def test_relevant_post_signals_yield_canonical_mentions_and_outbound_quote_targets():
    signals = [
        {
            "text": "A useful marketing automation breakdown from @JaneDoe and @SelfHandle",
            "hrefs": ["/JaneDoe", "https://x.com/secondperson"],
            "quote_hrefs": ["https://twitter.com/QuotedExpert/status/12345"],
        },
        {
            "text": "A travel diary from @NotRelevant",
            "hrefs": ["/NotRelevant"],
            "quote_hrefs": ["/TravelQuote/status/99"],
        },
    ]

    urls = extract_relevant_relationship_urls(
        signals,
        related_terms=["marketing automation"],
        source_handle="selfhandle",
    )

    assert urls == {
        "https://x.com/janedoe",
        "https://x.com/quotedexpert",
    }


def test_following_urls_exclude_self_noise_and_non_profile_x_paths():
    urls = extract_following_profile_urls(
        [
            "/JaneDoe",
            "https://twitter.com/Second_Person",
            "/selfhandle",
            "/intent",
            "/janedoe/status/123",
            "https://example.com/not-x",
        ],
        source_handle="SelfHandle",
    )

    assert urls == {"https://x.com/janedoe", "https://x.com/second_person"}


def test_relationship_result_retains_found_urls_when_following_scroll_is_incomplete():
    relationships = SnowballRelationships(
        profile_urls=("https://x.com/janedoe", "https://x.com/secondperson"),
        following_incomplete=True,
    )

    assert relationships.profile_urls == ("https://x.com/janedoe", "https://x.com/secondperson")
    assert relationships.following_incomplete is True


def test_following_scroll_budget_reports_incomplete_but_keeps_urls(monkeypatch):
    batches = iter([["/JaneDoe"], ["/JaneDoe", "/SecondPerson"]])

    async def fake_hrefs(_page):
        return next(batches)

    class Page:
        class Mouse:
            async def wheel(self, *_args):
                return None

        mouse = Mouse()

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_timeout(self, _milliseconds):
            return None

        async def evaluate(self, _script):
            return 1_000

    monkeypatch.setattr("x_influencer_discovery.x_profile_posts._extract_following_hrefs_from_page", fake_hrefs)
    browser = object.__new__(_RecentPostBrowser)

    urls, incomplete = __import__("asyncio").run(
        browser._fetch_following_urls(Page(), "selfhandle", following_max_scrolls=1)
    )

    assert urls == {"https://x.com/janedoe", "https://x.com/secondperson"}
    assert incomplete is True


def test_only_statuses_authored_by_the_qualified_profile_supply_relationships():
    assert _is_authored_status_href("/selfhandle/status/123", "selfhandle") is True
    assert _is_authored_status_href("/anotherperson/status/123", "selfhandle") is False
    assert _is_authored_status_href("/selfhandle/likes", "selfhandle") is False


def test_relationship_dom_extraction_discards_reposted_authors_before_normalization():
    class Locator:
        async def evaluate_all(self, _script):
            return [
                {"status_href": "/selfhandle/status/1", "text": "Marketing @JaneDoe", "hrefs": [], "quote_hrefs": []},
                {"status_href": "/reposted/status/2", "text": "Marketing @WrongPerson", "hrefs": [], "quote_hrefs": []},
            ]

    class Page:
        def locator(self, _selector):
            return Locator()

    signals = __import__("asyncio").run(_extract_relationship_signals_from_page(Page(), "selfhandle"))

    assert signals == [{"status_href": "/selfhandle/status/1", "text": "Marketing @JaneDoe", "hrefs": [], "quote_hrefs": []}]
