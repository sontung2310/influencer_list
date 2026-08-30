import asyncio

import pytest

import x_influencer_discovery.x_profile_posts as module
from x_influencer_discovery.x_profile_posts import XRecentPostFetcher
from x_influencer_discovery.x_profile_posts import XFollowingRateLimitError


class _FakeRecentPostBrowser:
    instances = []

    def __init__(self, *_args):
        self.entered = 0
        self.exited = 0
        self.handles = []
        type(self).instances.append(self)

    async def __aenter__(self):
        self.entered += 1
        return self

    async def __aexit__(self, *_args):
        self.exited += 1

    async def fetch_posts(self, handle, _posts_per_profile):
        self.handles.append(handle)
        return []

    async def fetch_posts_with_profile_surface(self, handle, _posts_per_profile):
        self.handles.append(handle)
        return [], None

    async def fetch_relationships(self, handle, _related_terms, _following_max_scrolls):
        self.handles.append(handle)
        return None


def test_batch_context_reuses_one_browser_and_standalone_fetches_keep_fallback(monkeypatch):
    _FakeRecentPostBrowser.instances = []
    monkeypatch.setattr(module, "_RecentPostBrowser", _FakeRecentPostBrowser)

    async def run():
        fetcher = XRecentPostFetcher(x_session="auth_token=example", timeout_ms=100)
        async with fetcher.batch_context():
            await fetcher.fetch_one("first")
            await fetcher.fetch_one_with_profile_surface("second")
            await fetcher.fetch_relationships("third", [], 0)

        await fetcher.fetch_one("standalone")

    asyncio.run(run())

    assert len(_FakeRecentPostBrowser.instances) == 2
    batch_browser, standalone_browser = _FakeRecentPostBrowser.instances
    assert batch_browser.entered == 1
    assert batch_browser.exited == 1
    assert batch_browser.handles == ["first", "second", "third"]
    assert standalone_browser.entered == 1
    assert standalone_browser.exited == 1
    assert standalone_browser.handles == ["standalone"]


def test_batch_context_closes_browser_when_body_raises(monkeypatch):
    _FakeRecentPostBrowser.instances = []
    monkeypatch.setattr(module, "_RecentPostBrowser", _FakeRecentPostBrowser)

    async def run():
        fetcher = XRecentPostFetcher(timeout_ms=100)
        with pytest.raises(RuntimeError, match="stop batch"):
            async with fetcher.batch_context():
                raise RuntimeError("stop batch")

    asyncio.run(run())

    browser = _FakeRecentPostBrowser.instances[0]
    assert browser.entered == 1
    assert browser.exited == 1


def test_scroll_pacing_uses_a_randomized_delay(monkeypatch):
    class Page:
        def __init__(self):
            self.waits = []

        async def wait_for_timeout(self, milliseconds):
            self.waits.append(milliseconds)

    monkeypatch.setattr(module.random, "uniform", lambda _minimum, _maximum: 2.25)
    browser = module._RecentPostBrowser(
        True,
        None,
        100,
        scroll_delay_min_seconds=1.5,
        scroll_delay_max_seconds=3.0,
    )
    page = Page()

    asyncio.run(browser._wait_between_scrolls(page, "janedoe", 1))

    assert page.waits == [2250]


def test_following_rate_limit_preserves_urls_found_before_the_shell():
    class Locator:
        def __init__(self, page):
            self.page = page

        async def evaluate_all(self, _script):
            self.page.href_calls += 1
            return ["/firstperson"] if self.page.href_calls == 1 else []

    class Mouse:
        async def wheel(self, *_args):
            return None

    class Page:
        def __init__(self):
            self.href_calls = 0
            self.diagnostic_calls = 0
            self.mouse = Mouse()

        def locator(self, _selector):
            return Locator(self)

        async def evaluate(self, _script):
            self.diagnostic_calls += 1
            if "scrollHeight" in _script:
                return 1_000
            if self.diagnostic_calls == 1:
                return {"visible_markers": [], "user_cell_count": 1}
            return {
                "visible_markers": ["something_went_wrong"],
                "user_cell_count": 0,
                "page_title": "Following / X",
                "final_url": "https://x.com/source/following",
            }

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_timeout(self, _milliseconds):
            return None

    browser = object.__new__(module._RecentPostBrowser)
    with pytest.raises(XFollowingRateLimitError) as caught:
        asyncio.run(browser._fetch_following_urls(Page(), "source", 2))

    assert caught.value.partial_profile_urls == ("https://x.com/firstperson",)
    assert caught.value.diagnostics["visible_markers"] == ["something_went_wrong"]


def test_empty_following_surface_is_not_treated_as_rate_limiting():
    class Locator:
        async def evaluate_all(self, _script):
            return []

    class Page:
        class Mouse:
            async def wheel(self, *_args):
                return None

        mouse = Mouse()

        def locator(self, _selector):
            return Locator()

        async def evaluate(self, _script):
            return {"visible_markers": [], "user_cell_count": 0}

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_timeout(self, _milliseconds):
            return None

    browser = object.__new__(module._RecentPostBrowser)
    urls, incomplete = asyncio.run(browser._fetch_following_urls(Page(), "source", 0))

    assert urls == set()
    assert incomplete is True


def test_following_surface_with_unusual_activity_marker_and_users_continues():
    class Locator:
        async def evaluate_all(self, _script):
            return ["/firstperson"]

    class Page:
        class Mouse:
            async def wheel(self, *_args):
                return None

        mouse = Mouse()

        def locator(self, _selector):
            return Locator()

        async def evaluate(self, _script):
            return {
                "visible_markers": ["unusual_activity"],
                "user_cell_count": 1,
                "page_title": "People followed by Source / X",
                "final_url": "https://x.com/source/following",
            }

        async def goto(self, *_args, **_kwargs):
            return None

        async def wait_for_timeout(self, _milliseconds):
            return None

    browser = object.__new__(module._RecentPostBrowser)
    urls, incomplete = asyncio.run(browser._fetch_following_urls(Page(), "source", 0))

    assert urls == {"https://x.com/firstperson"}
    assert incomplete is True


def test_timeline_scroll_loop_passes_the_scroll_number_without_name_error(monkeypatch):
    extracted = 0

    async def fake_extract(_page, _handle):
        nonlocal extracted
        extracted += 1
        if extracted == 1:
            return []
        return [{
            "text": "Post",
            "created_at": "2026-08-25T00:00:00.000Z",
            "url": "https://x.com/janedoe/status/123",
            "is_pinned": False,
        }]

    class Mouse:
        def __init__(self):
            self.wheels = []

        async def wheel(self, *args):
            self.wheels.append(args)

    class Page:
        def __init__(self):
            self.mouse = Mouse()
            self.waits = []
            self.closed = False

        def set_default_timeout(self, _timeout):
            pass

        async def goto(self, *_args, **_kwargs):
            pass

        async def wait_for_timeout(self, milliseconds):
            self.waits.append(milliseconds)

        async def close(self):
            self.closed = True

    class Context:
        def __init__(self, page):
            self.page = page

        async def new_page(self):
            return self.page

    page = Page()
    browser = module._RecentPostBrowser(True, None, 100, 0, 0)
    browser.context = Context(page)
    monkeypatch.setattr(module, "_extract_posts_from_page", fake_extract)

    posts = asyncio.run(browser.fetch_posts("janedoe", 1))

    assert len(posts) == 1
    assert page.mouse.wheels == [(0, 2200)]
    assert page.waits == [2500, 0]
    assert page.closed is True
