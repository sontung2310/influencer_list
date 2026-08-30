from pathlib import Path

import pytest

from x_influencer_discovery.browser import _capture_response_after_render, _rendered_x_profile_surface, _response_problem
from x_influencer_discovery.extractors import ProfileMarkupError, extract_x_profile_from_html
from x_influencer_discovery.x_profile_posts import (
    RecentPostMarkupError,
    _collect_timeline_surface_diagnostics,
    _extract_posts_from_page,
    _format_timeline_markup_error,
    _timeline_surface_state,
)


FIXTURES = Path(__file__).parent / "fixtures"
REQUESTED_URL = "https://x.com/janedoe"


def _fixture(name: str) -> str:
    return (FIXTURES / name).read_text()


def test_saved_valid_x_markup_is_identity_checked_and_parsed_in_isolation():
    html = _fixture("x_profile_valid.html")

    assert _response_problem(REQUESTED_URL, REQUESTED_URL, 200, html) is None
    profile = extract_x_profile_from_html("janedoe", html)
    assert profile.followers.estimated == 12_000
    assert profile.following.estimated == 101


def test_changed_profile_markup_is_a_parser_failure_for_retry_not_a_business_rejection():
    html = _fixture("x_profile_changed_markup.html")

    assert _response_problem(REQUESTED_URL, REQUESTED_URL, 200, html) is None
    with pytest.raises(ProfileMarkupError, match="followers"):
        extract_x_profile_from_html("janedoe", html)


def test_missing_identity_and_redirected_x_markup_are_technical_response_failures():
    missing_identity = _fixture("x_profile_missing_identity.html")

    assert _response_problem(REQUESTED_URL, REQUESTED_URL, 200, missing_identity) == "profile_identity_mismatch"
    assert _response_problem(REQUESTED_URL, "https://x.com/other", 200, _fixture("x_profile_valid.html")) == "profile_redirected"


def test_missing_x_profile_is_distinguished_from_a_generic_http_failure():
    assert _response_problem(REQUESTED_URL, REQUESTED_URL, 404, "<title>Profile / X</title>") == "profile_not_found"


def test_profile_identity_wait_allows_a_delayed_normal_x_render(monkeypatch):
    class Page:
        url = REQUESTED_URL

        def __init__(self):
            self.calls = 0

        async def wait_for_timeout(self, _milliseconds):
            return None

        async def content(self):
            self.calls += 1
            return _fixture("x_profile_missing_identity.html") if self.calls < 4 else _fixture("x_profile_valid.html")

    monkeypatch.setattr("x_influencer_discovery.browser._INITIAL_RENDER_WAIT_MS", 0)
    page = Page()
    html, final_url, problem = __import__("asyncio").run(
        _capture_response_after_render(page, REQUESTED_URL, http_status=200, timeout_ms=12_000)
    )

    assert problem is None
    assert final_url == REQUESTED_URL
    assert "@janedoe" in html


def test_rendered_x_profile_surface_uses_profile_specific_dom_selectors():
    class Locator:
        def __init__(self, values):
            self.values = values

        async def evaluate_all(self, _script):
            return self.values

    class Page:
        def locator(self, selector):
            values = {
                "[data-testid='UserDescription']": [" Marketing automation strategist. "],
                "a[href='/janedoe/photo'] img": ["https://pbs.twimg.com/profile_images/jane.jpg"],
                "img[alt='Opens profile photo']": [],
                "link[rel='canonical']": [REQUESTED_URL],
            }
            return Locator(values[selector])

    surface = __import__("asyncio").run(_rendered_x_profile_surface(Page(), REQUESTED_URL))

    assert surface is not None
    assert surface.bio == "Marketing automation strategist."
    assert surface.profile_img_url == "https://pbs.twimg.com/profile_images/jane.jpg"
    assert surface.canonical_url == REQUESTED_URL


def test_rendered_x_profile_surface_falls_back_to_accessible_profile_avatar():
    class Locator:
        def __init__(self, values):
            self.values = values

        async def evaluate_all(self, _script):
            return self.values

    class Page:
        def locator(self, selector):
            values = {
                "[data-testid='UserDescription']": [],
                "a[href='/janedoe/photo'] img": [],
                "img[alt='Opens profile photo']": ["https://pbs.twimg.com/profile_images/jane.jpg"],
                "link[rel='canonical']": [REQUESTED_URL],
            }
            return Locator(values[selector])

    surface = __import__("asyncio").run(_rendered_x_profile_surface(Page(), REQUESTED_URL))

    assert surface is not None
    assert surface.profile_img_url == "https://pbs.twimg.com/profile_images/jane.jpg"


def test_missing_timeline_articles_are_a_retryable_markup_failure():
    class Locator:
        async def evaluate_all(self, _script):
            return []

    class Page:
        def locator(self, _selector):
            return Locator()

    with pytest.raises(RecentPostMarkupError, match="timeline"):
        __import__("asyncio").run(_extract_posts_from_page(Page(), "janedoe"))


def test_schema_timeline_articles_are_parsed_alongside_legacy_markup():
    class Locator:
        async def evaluate_all(self, script):
            assert "SocialMediaPosting" in script
            assert "datePublished" in script
            assert "0\\s+posts?" in script
            assert "hasn['’]t posted" in script
            return [{
                "text": "Schema post",
                "created_at": "2026-08-25T00:00:00.000Z",
                "href": "/JaneDoe/status/123",
                "aria": "",
                "schema_metrics": {"likes": "12", "reposts": "3", "replies": "2", "views": "1.2K"},
                "is_pinned": False,
            }]

    class Page:
        def locator(self, selector):
            assert selector == "article"
            return Locator()

    posts = __import__("asyncio").run(_extract_posts_from_page(Page(), "janedoe"))

    assert posts == [{
        "text": "Schema post",
        "created_at": "2026-08-25T00:00:00.000Z",
        "url": "https://x.com/JaneDoe/status/123",
        "is_pinned": False,
        "replies": 2,
        "reposts": 3,
        "likes": 12,
        "views": 1200,
    }]


def test_explicit_empty_timeline_is_a_business_empty_result_not_a_retry():
    class Locator:
        async def evaluate_all(self, _script):
            return [{"is_explicit_empty_timeline": True}]

    class Page:
        def locator(self, _selector):
            return Locator()

    assert __import__("asyncio").run(_extract_posts_from_page(Page(), "janedoe")) == []


def test_timeline_cards_without_status_links_are_a_retryable_markup_failure():
    class Locator:
        async def evaluate_all(self, _script):
            return [{"text": "X login", "created_at": None, "href": None, "aria": "", "is_pinned": False}]

    class Page:
        def locator(self, _selector):
            return Locator()

    with pytest.raises(RecentPostMarkupError, match="status"):
        __import__("asyncio").run(_extract_posts_from_page(Page(), "janedoe"))


@pytest.mark.parametrize(
    ("error_message", "surface", "expected"),
    [
        (
            "timeline markup contains no tweet articles",
            {"article_count": 0, "recognized_article_count": 0, "visible_markers": []},
            "timeline_not_rendered",
        ),
        (
            "timeline markup contains no tweet articles",
            {"article_count": 0, "recognized_article_count": 0, "visible_markers": ["rate_limit"]},
            "access_or_error_shell",
        ),
        (
            "timeline markup contains no tweet articles",
            {"article_count": 3, "recognized_article_count": 0, "visible_markers": []},
            "unrecognized_markup",
        ),
        (
            "timeline markup omits status links",
            {"article_count": 3, "recognized_article_count": 3, "visible_markers": []},
            "missing_status_links",
        ),
        (
            "timeline markup omits timestamps for the profile's posts",
            {"article_count": 3, "recognized_article_count": 3, "visible_markers": []},
            "missing_timestamps",
        ),
    ],
)
def test_timeline_surface_diagnostics_classify_failure_state(error_message, surface, expected):
    assert _timeline_surface_state(error_message, surface) == expected


def test_timeline_surface_diagnostics_are_bounded_and_do_not_capture_post_content():
    class Page:
        async def evaluate(self, _script):
            return {
                "article_count": 0,
                "legacy_tweet_count": 0,
                "schema_article_count": 0,
                "recognized_article_count": 0,
                "status_link_count": 0,
                "page_title": "Something went wrong",
                "final_url": "https://x.com/janedoe",
                "visible_markers": ["something_went_wrong"],
                "private_post_text": "must not be logged",
            }

    diagnostics = __import__("asyncio").run(
        _collect_timeline_surface_diagnostics(Page(), "timeline markup contains no tweet articles")
    )
    message = _format_timeline_markup_error(
        RecentPostMarkupError("timeline markup contains no tweet articles"), diagnostics
    )

    assert diagnostics["surface_state"] == "access_or_error_shell"
    assert "article_count=0" in message
    assert "visible_markers=something_went_wrong" in message
    assert "private_post_text" not in message
    assert "must not be logged" not in message
