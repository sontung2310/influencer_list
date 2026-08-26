import asyncio
import sys
from types import SimpleNamespace

from x_influencer_discovery.browser import FetchResult
from x_influencer_discovery.discovery import (
    Candidate,
    PublicDiscoveryCandidates,
    discover_candidates,
    discover_public_candidates,
    enqueue_public_candidates,
    is_safe_public_url,
    search_duckduckgo,
)
from x_influencer_discovery.pipeline import produce_public_discovery
from x_influencer_discovery.models import CandidateEvidence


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


def test_public_search_records_failed_queries_without_discarding_other_results(monkeypatch):
    class PartiallyFailingDDGS:
        def __init__(self, timeout):
            self.timeout = timeout

        def text(self, query, **_kwargs):
            if query == "broken":
                raise RuntimeError("provider unavailable")
            return [{"title": "Marketing", "href": "https://example.com/list", "body": ""}]

    monkeypatch.setitem(sys.modules, "ddgs", SimpleNamespace(DDGS=PartiallyFailingDDGS))
    results = search_duckduckgo(["working", "broken"])

    assert [result["url"] for result in results] == ["https://example.com/list"]
    assert results.failed_queries == ("broken",)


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


def test_public_discovery_does_not_treat_a_lookalike_domain_as_a_direct_x_profile(monkeypatch):
    monkeypatch.setattr(
        "x_influencer_discovery.discovery.search_duckduckgo",
        lambda queries, max_results=10: [{
            "query": queries[0],
            "title": "Lookalike domain",
            "url": "https://notx.com/janedoe",
            "snippet": "",
        }],
    )
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    class Fetcher:
        def __init__(self):
            self.urls = []

        async def fetch_many(self, urls, concurrency=4):
            self.urls = list(urls)
            return [FetchResult(url=url, html="<p>Not an X profile</p>", status="ok") for url in urls]

    fetcher = Fetcher()
    candidates = asyncio.run(discover_public_candidates(["Marketing"], fetcher))

    assert fetcher.urls == ["https://notx.com/janedoe"]
    assert candidates == {}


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
    assert "public discovery: querying keyword='Marketing'" in caplog.text
    assert "public discovery: found 0 unique handles keyword='Marketing'" in caplog.text


def test_public_discovery_deduplicates_canonical_article_urls_and_enqueues_profiles(monkeypatch):
    captured_articles = []

    monkeypatch.setattr(
        "x_influencer_discovery.discovery.search_duckduckgo",
        lambda queries, max_results=10: [
            {"query": queries[0], "title": "Marketing list", "url": "https://example.com/list/?utm_source=x", "snippet": ""},
            {"query": queries[0], "title": "Marketing list", "url": "https://example.com/list#section", "snippet": ""},
        ],
    )
    monkeypatch.setattr("x_influencer_discovery.discovery.is_safe_public_url", lambda url: True)

    class Filter:
        def enabled(self):
            return True

        def filter_articles(self, _field, _keywords, articles):
            captured_articles.extend(articles)
            return articles

    class Fetcher:
        async def fetch_many(self, urls, concurrency=4):
            assert urls == ["https://example.com/list"]
            assert concurrency == 1
            return [FetchResult(url=urls[0], html='<a href="https://x.com/janedoe">Jane</a>', status="ok")]

    class Queue:
        def __init__(self):
            self.urls = []

        def send(self, url):
            self.urls.append(url)
            return True

    candidates = asyncio.run(discover_public_candidates(["Marketing"], Fetcher(), article_filter=Filter()))
    queue = Queue()

    assert len(captured_articles) == 1
    assert captured_articles[0]["url"] == "https://example.com/list"
    assert enqueue_public_candidates(queue, candidates) == 1
    assert queue.urls == ["https://x.com/janedoe"]


def test_public_producer_marks_partial_search_failures_as_degraded(monkeypatch):
    class Queue:
        def __init__(self):
            self.urls = []

        def send(self, url):
            self.urls.append(url)
            return True

    async def partial_candidates(*_args, **_kwargs):
        candidates = PublicDiscoveryCandidates(failed_queries=("broken marketing query",))
        candidates["janedoe"] = Candidate("janedoe")
        return candidates

    monkeypatch.setattr("x_influencer_discovery.pipeline.discover_public_candidates", partial_candidates)
    queue = Queue()
    sent, degraded = asyncio.run(produce_public_discovery(
        queue, object(), ["marketing"], candidates_per_article=40, article_filter=None,
    ))

    assert (sent, degraded) == (1, True)
    assert queue.urls == ["https://x.com/janedoe"]


def test_public_producer_counts_each_independent_article_sighting_without_extra_fifo_work():
    candidate = Candidate("janedoe")
    candidate.add_evidence(CandidateEvidence(type="ranked_public_list", source_url="https://example.com/one"))
    candidate.add_evidence(CandidateEvidence(type="ranked_public_list", source_url="https://example.com/two"))

    class Queue:
        def __init__(self):
            self.sends = []
            self.appearances = 0

        def send(self, url):
            self.sends.append(url)
            self.appearances += 1
            return len(self.sends) == 1

    queue = Queue()

    assert enqueue_public_candidates(queue, {"janedoe": candidate}) == 1
    assert queue.sends == ["https://x.com/janedoe", "https://x.com/janedoe"]
    assert queue.appearances == 2


def test_public_producer_marks_article_fetch_failures_as_degraded(monkeypatch):
    class Queue:
        def send(self, _url):
            return True

    async def partial_candidates(*_args, **_kwargs):
        candidates = PublicDiscoveryCandidates(failed_article_urls=("https://example.com/unavailable",))
        candidates["janedoe"] = Candidate("janedoe")
        return candidates

    monkeypatch.setattr("x_influencer_discovery.pipeline.discover_public_candidates", partial_candidates)

    assert asyncio.run(produce_public_discovery(
        Queue(), object(), ["marketing"], candidates_per_article=40, article_filter=None,
    )) == (1, True)
