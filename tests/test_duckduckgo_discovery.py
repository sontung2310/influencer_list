import asyncio
import sys
from types import SimpleNamespace

from x_influencer_discovery.browser import FetchResult
from x_influencer_discovery.discovery import discover_candidates, discover_public_candidates, is_safe_public_url, search_duckduckgo


class FakeDDGS:
    calls = []

    def __init__(self, timeout):
        self.timeout = timeout

    def text(self, query, **kwargs):
        self.calls.append((query, kwargs))
        return [
            {
                "title": "Top AI people on X",
                "href": "https://example.com/top-ai-people",
                "body": "Profiles include https://x.com/janedoe",
            },
            {"title": "Invalid", "href": "javascript:void(0)", "body": ""},
        ]


def test_search_uses_ddgs_default_backend_selection(monkeypatch):
    FakeDDGS.calls = []
    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=FakeDDGS))

    results = search_duckduckgo(["top AI influencers X"], max_results=7)

    assert results == [{
        "query": "top AI influencers X",
        "title": "Top AI people on X",
        "url": "https://example.com/top-ai-people",
        "snippet": "Profiles include https://x.com/janedoe",
    }]
    _, kwargs = FakeDDGS.calls[0]
    assert kwargs == {
        "region": "au-en",
        "safesearch": "moderate",
        "timelimit": "y",
        "max_results": 7,
    }


class FakeFetcher:
    async def fetch_many(self, urls, concurrency=4):
        return [
            FetchResult(
                url=url,
                html='<a href="https://x.com/janedoe">@janedoe</a>',
                status="ok",
            )
            for url in urls
        ]


def test_discovery_uses_structured_ddgs_results(monkeypatch):
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)
    monkeypatch.setattr(
        "x_influencer_discovery.discovery.search_duckduckgo",
        lambda queries: [{
            "query": queries[0],
            "title": "Top AI people on X",
            "url": "https://example.com/top-ai-people",
            "snippet": "AI experts including https://x.com/janedoe",
        }],
    )

    candidates = asyncio.run(discover_candidates("AI", 5, FakeFetcher(), num_queries=1))

    assert list(candidates) == ["janedoe"]
    assert candidates["janedoe"].discovery_sources == {
        "https://example.com/top-ai-people"
    }


def test_public_url_guard_rejects_private_and_unsafe_urls(monkeypatch):
    def fake_getaddrinfo(host, port, type):
        address = "127.0.0.1" if host == "localhost" else "93.184.216.34"
        return [(2, 1, 6, "", (address, port))]

    monkeypatch.setattr("x_influencer_discovery.browser.socket.getaddrinfo", fake_getaddrinfo)
    assert is_safe_public_url("https://example.com/article") is True
    assert is_safe_public_url("http://localhost/admin") is False
    assert is_safe_public_url("http://example.com:8080/admin") is False
    assert is_safe_public_url("file:///etc/passwd") is False


def test_public_discovery_collects_all_article_links_before_fetching(monkeypatch):
    events = []

    def fake_search(queries, max_results=10):
        term = queries[0]
        events.append(("search", term))
        slug = "one" if "One" in term else "two"
        return [{"query": term, "title": term, "url": f"https://example.com/{slug}", "snippet": ""}]

    class RecordingFetcher:
        async def fetch_many(self, urls, concurrency=4):
            events.append(("fetch", list(urls)))
            return [FetchResult(url=url, html='<a href="https://x.com/janedoe">Jane</a>', status="ok") for url in urls]

    monkeypatch.setattr("x_influencer_discovery.discovery.search_duckduckgo", fake_search)
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    candidates = asyncio.run(discover_public_candidates(["One", "Two"], RecordingFetcher()))

    assert [event[0] for event in events] == ["search", "search", "search", "search", "fetch"]
    assert events[-1][1] == ["https://example.com/one", "https://example.com/two"]
    assert "janedoe" in candidates


def test_public_discovery_fetches_only_llm_qualified_articles(monkeypatch):
    captured_articles = []

    def fake_search(queries, max_results=10):
        return [
            {"query": queries[0], "title": "Marketing experts", "url": "https://example.com/marketing", "snippet": ""},
            {"query": queries[0], "title": "Neymar news", "url": "https://example.com/football", "snippet": ""},
        ]

    class FakeFilter:
        def enabled(self):
            return True

        def filter_articles(self, field, keywords, articles):
            captured_articles.extend(articles)
            return [articles[0]]

    class RecordingFetcher:
        urls = []

        async def fetch_many(self, urls, concurrency=4):
            self.urls = list(urls)
            return [FetchResult(url=url, html='<a href="https://x.com/janedoe">Jane</a>', status="ok") for url in urls]

    fetcher = RecordingFetcher()
    monkeypatch.setattr("x_influencer_discovery.discovery.search_duckduckgo", fake_search)
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    candidates = asyncio.run(discover_public_candidates(["Marketing"], fetcher, article_filter=FakeFilter()))

    assert fetcher.urls == ["https://example.com/marketing"]
    assert set(captured_articles[0]) == {"id", "url", "title", "search_term"}
    assert "snippet" not in captured_articles[0]
    assert "janedoe" in candidates


def test_public_discovery_applies_handle_cap_per_unique_article(monkeypatch):
    def fake_search(queries, max_results=10):
        return [
            {"query": queries[0], "title": "List one", "url": "https://example.com/one", "snippet": ""},
            {"query": queries[0], "title": "List two", "url": "https://example.com/two", "snippet": ""},
        ]

    class TwoArticleFetcher:
        async def fetch_many(self, urls, concurrency=4):
            handles = {"https://example.com/one": "firstperson", "https://example.com/two": "secondperson"}
            return [
                FetchResult(url=url, html=f'<a href="https://x.com/{handles[url]}">Person</a>', status="ok")
                for url in urls
            ]

    monkeypatch.setattr("x_influencer_discovery.discovery.search_duckduckgo", fake_search)
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    candidates = asyncio.run(discover_public_candidates(
        ["Marketing"],
        TwoArticleFetcher(),
        candidates_per_article=1,
    ))

    assert set(candidates) == {"firstperson", "secondperson"}


def test_public_discovery_allows_article_with_no_handles(monkeypatch, caplog):
    monkeypatch.setattr(
        "x_influencer_discovery.discovery.search_duckduckgo",
        lambda queries, max_results=10: [{
            "query": queries[0],
            "title": "Marketing article",
            "url": "https://example.com/no-handles",
            "snippet": "No social links here",
        }],
    )
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    class EmptyFetcher:
        async def fetch_many(self, urls, concurrency=4):
            return [FetchResult(url=url, html="<p>No X handles</p>", status="ok") for url in urls]

    with caplog.at_level("INFO"):
        candidates = asyncio.run(discover_public_candidates(["Marketing"], EmptyFetcher()))

    assert candidates == {}
    assert "extracted 0/40 handles | https://example.com/no-handles" in caplog.text
