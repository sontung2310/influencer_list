"""Run a real, non-queueing diagnostic of X search, profile, and timeline fetches.

The utility uses the configured authenticated X browser session, but never
prints the session value, cookies, or raw page HTML. It reports the exact stage
that failed and writes only public profile/post data and safe markup indicators.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import logging
import re
import sys
from dataclasses import asdict, replace
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

# Allow direct execution from the repository root without requiring installation.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from x_influencer_discovery.browser import _response_problem
from x_influencer_discovery.config import Settings, load_settings
from x_influencer_discovery.extractors import (
    ProfileMarkupError,
    _count_before_label,
    _meta,
    extract_following_profile_urls,
    extract_x_profile_from_html,
)
from x_influencer_discovery.queueing import normalize_profile_url
from x_influencer_discovery.x_people_search import prepare_x_cookies
from x_influencer_discovery.x_post_search import XPostSearcher
from x_influencer_discovery.x_profile_posts import (
    XRecentPostFetcher,
    _collect_following_surface_diagnostics,
)

logger = logging.getLogger(__name__)


def _positive_int(value: str) -> int:
    parsed = int(value)
    if parsed < 1:
        raise argparse.ArgumentTypeError("must be at least 1")
    return parsed


def _non_negative_int(value: str) -> int:
    parsed = int(value)
    if parsed < 0:
        raise argparse.ArgumentTypeError("must be at least 0")
    return parsed


def _safe_post(post: dict[str, Any]) -> dict[str, Any]:
    """Keep useful public post fields while bounding output size."""
    return {
        "url": post.get("url"),
        "created_at": post.get("created_at"),
        "text": str(post.get("text") or "")[:500],
        "likes": post.get("likes"),
        "reposts": post.get("reposts"),
        "replies": post.get("replies"),
        "views": post.get("views"),
        "is_pinned": bool(post.get("is_pinned")),
    }


def _diagnosis(page: dict[str, Any], parsed: dict[str, Any], posts: dict[str, Any]) -> str:
    if page.get("status") == "error":
        return "Playwright navigation or browser setup failed; inspect page.error."
    if page.get("response_problem") == "profile_identity_mismatch":
        return (
            "X returned HTML without stable profile identity for the requested handle. "
            "This usually means an expired/incomplete session, an X login/challenge shell, "
            "or client-rendered profile data that was not ready at capture time."
        )
    if page.get("response_problem") == "profile_redirected":
        return "X redirected the requested profile URL; verify the account still exists and the session can access it."
    if parsed.get("status") == "error":
        return (
            "The page identity was visible but the current X markup did not satisfy the profile parser. "
            "Use parsed.error and page.follower_surface to update the extractor or increase the render wait."
        )
    if posts.get("status") == "error":
        return "Profile parsing succeeded, but fetching the recent-post timeline failed; inspect recent_posts.error."
    return "Profile and timeline fetching completed successfully."


async def _follower_dom_samples(page) -> list[dict[str, str | None]]:
    """Return a few public follower-link text samples without retaining page HTML."""
    return await page.locator("a").evaluate_all(
        """
        links => links
            .filter(link => /\\bfollowers?\\b/i.test((link.innerText || '').trim()))
            .slice(0, 5)
            .map(link => ({
                text: (link.innerText || '').trim().slice(0, 200),
                href: link.getAttribute('href'),
                aria_label: link.getAttribute('aria-label'),
            }))
        """
    )


async def _profile_dom_surface(page, handle: str) -> dict[str, Any]:
    """Capture bounded public profile metadata from X's rendered DOM."""
    profile_path = f"/{handle}/photo"
    return {
        "bio": (await page.locator("[data-testid='UserDescription']").evaluate_all(
            "els => els.slice(0, 1).map(el => (el.innerText || '').trim().slice(0, 2000))"
        ))[:1],
        "canonical_urls": await page.locator("link[rel='canonical']").evaluate_all(
            "els => els.slice(0, 3).map(el => el.href)"
        ),
        "avatar_images": await page.locator(f"a[href='{profile_path}'] img").evaluate_all(
            "els => els.slice(0, 3).map(el => ({src: el.currentSrc || el.src, raw_src: el.getAttribute('src'), srcset: el.getAttribute('srcset'), alt: el.alt || null}))"
        ),
        "user_avatar_images": await page.locator("[data-testid^='UserAvatar-Container'] img").evaluate_all(
            "els => els.slice(0, 5).map(el => ({src: el.currentSrc || el.src, raw_src: el.getAttribute('src'), srcset: el.getAttribute('srcset'), alt: el.alt || null}))"
        ),
    }


async def _probe_profile_page(profile_url: str, settings: Settings, wait_ms: int) -> dict[str, Any]:
    """Fetch one actual X profile page and retain safe evidence for diagnosis."""
    result: dict[str, Any] = {
        "status": "error",
        "requested_url": profile_url,
        "session_configured": bool(settings.x_session),
    }
    browser = None
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=settings.headless)
            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            cookies = prepare_x_cookies(settings.x_session or "")
            if cookies:
                await context.add_cookies(cookies)
            page = await context.new_page()
            page.set_default_timeout(30_000)
            response = await page.goto(profile_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(wait_ms)
            html = await page.content()
            title = await page.title()
            final_url = page.url
            body_text = await page.locator("body").inner_text()
            problem = _response_problem(profile_url, final_url, response.status if response else None, html)
            normalized_body = re.sub(r"\s+", " ", body_text).casefold()
            handle = profile_url.rsplit("/", 1)[-1]
            result = {
                "status": "ok",
                "requested_url": profile_url,
                "final_url": final_url,
                "http_status": response.status if response else None,
                "page_title": title[:300],
                "response_problem": problem,
                "session_configured": bool(settings.x_session),
                "session_cookie_count": len(cookies),
                "identity_markers": {
                    "og_url": _meta(html, "og:url"),
                    "has_requested_handle": f"@{profile_url.rsplit('/', 1)[-1].casefold()}" in normalized_body,
                    "login_or_sign_in_visible": bool(re.search(r"\b(log in|sign in)\b", normalized_body)),
                    "challenge_or_error_visible": any(
                        marker in normalized_body
                        for marker in ("something went wrong", "unusual activity", "try again later", "rate limit")
                    ),
                },
                "follower_surface": {
                    "followers_label_visible": "followers" in normalized_body,
                    "parsed_follower_value": _count_before_label(html, "Followers"),
                    "following_label_visible": "following" in normalized_body,
                    "parsed_following_value": _count_before_label(html, "Following"),
                    "rendered_link_samples": await _follower_dom_samples(page),
                },
                "profile_dom_surface": await _profile_dom_surface(page, handle),
            }
            await context.close()
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if browser:
            await browser.close()
    return result


async def _probe_following_page(profile_url: str, settings: Settings, wait_ms: int) -> dict[str, Any]:
    """Inspect the Following surface used by snowball, without queueing data."""
    handle = profile_url.rstrip("/").rsplit("/", 1)[-1]
    following_url = f"https://x.com/{handle}/following"
    result: dict[str, Any] = {
        "status": "error",
        "requested_url": following_url,
        "session_configured": bool(settings.x_session),
    }
    browser = None
    context = None
    try:
        from playwright.async_api import async_playwright

        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=settings.headless)
            context = await browser.new_context(viewport={"width": 1280, "height": 900})
            cookies = prepare_x_cookies(settings.x_session or "")
            if cookies:
                await context.add_cookies(cookies)
            page = await context.new_page()
            page.set_default_timeout(30_000)
            response = await page.goto(following_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(wait_ms)

            surface = await _collect_following_surface_diagnostics(page)
            hrefs = await page.locator('[data-testid="UserCell"] a[href]').evaluate_all(
                "anchors => anchors.map(anchor => anchor.getAttribute('href')).filter(Boolean)"
            )
            following_urls = sorted(extract_following_profile_urls(hrefs, source_handle=handle))
            markers = [str(marker) for marker in surface.get("visible_markers") or []]
            explicit_shell_markers = [
                marker for marker in markers
                if marker in {"login_or_sign_in", "something_went_wrong", "try_again_later", "rate_limit"}
            ]
            if markers:
                if following_urls:
                    interpretation = (
                        "The page rendered usable Following accounts; the current code should continue "
                        "even though a page marker was detected."
                    )
                else:
                    interpretation = (
                        "No usable Following accounts were rendered and the page contains an access/error marker."
                    )
            elif following_urls:
                interpretation = "The page rendered usable Following accounts and no marker was detected."
            else:
                interpretation = "No Following accounts or marker were detected; this may be an empty or not-yet-rendered page."

            result = {
                "status": "ok",
                "requested_url": following_url,
                "final_url": page.url,
                "http_status": response.status if response else None,
                "page_title": (await page.title())[:300],
                "session_configured": bool(settings.x_session),
                "session_cookie_count": len(cookies),
                "following_surface": {
                    **surface,
                    "user_cell_href_count": len(hrefs),
                    "following_profile_count": len(following_urls),
                    "following_profile_samples": following_urls[:10],
                    "current_code_would_stop": bool(markers) and not following_urls,
                    "explicit_shell_markers": explicit_shell_markers,
                    "interpretation": interpretation,
                },
            }
            await context.close()
            context = None
            await browser.close()
            browser = None
    except Exception as exc:
        result["error"] = f"{type(exc).__name__}: {exc}"
    finally:
        if context:
            await context.close()
        if browser:
            await browser.close()
    return result


async def _probe_profile(profile_url: str, settings: Settings, wait_ms: int, *, page_only: bool = False) -> dict[str, Any]:
    page = await _probe_profile_page(profile_url, settings, wait_ms)
    parsed: dict[str, Any] = {"status": "skipped"}
    posts: dict[str, Any] = {"status": "skipped"}

    if page["status"] == "ok" and not page_only:
        try:
            # Fetch a second page only for parsing; the browser probe above has
            # already recorded the full response diagnostics without persisting HTML.
            from playwright.async_api import async_playwright

            async with async_playwright() as playwright:
                browser = await playwright.chromium.launch(headless=settings.headless)
                context = await browser.new_context(viewport={"width": 1280, "height": 900})
                cookies = prepare_x_cookies(settings.x_session or "")
                if cookies:
                    await context.add_cookies(cookies)
                fetch_page = await context.new_page()
                await fetch_page.goto(profile_url, wait_until="domcontentloaded")
                await fetch_page.wait_for_timeout(wait_ms)
                html = await fetch_page.content()
                handle = profile_url.rsplit("/", 1)[-1]
                profile = extract_x_profile_from_html(handle, html)
                parsed = {"status": "ok", "profile": asdict(profile)}
                await context.close()
                await browser.close()
        except (ProfileMarkupError, ValueError) as exc:
            parsed = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}
        except Exception as exc:
            parsed = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    if parsed["status"] == "ok":
        try:
            handle = parsed["profile"]["handle"]
            recent = await XRecentPostFetcher(settings.headless, settings.x_session).fetch_one(handle, posts_per_profile=5)
            posts = {"status": "ok", "count": len(recent), "items": [_safe_post(post) for post in recent]}
        except Exception as exc:
            posts = {"status": "error", "error": f"{type(exc).__name__}: {exc}"}

    return {
        "profile_url": profile_url,
        "profile_page": page,
        "profile_parse": parsed,
        "recent_posts": posts,
        "diagnosis": _diagnosis(page, parsed, posts),
    }


async def _urls_from_query(query: str, settings: Settings, max_profiles: int, max_scrolls: int) -> tuple[list[str], dict[str, Any]]:
    searcher = XPostSearcher(settings.headless, settings.x_session)
    try:
        lanes = await searcher.search(
            [query],
            authors_per_query=max_profiles,
            max_scrolls_per_query=max_scrolls,
        )
        urls = list(dict.fromkeys(
            normalize_profile_url(f"https://x.com/{author.handle}")
            for author in lanes.get(query, [])
        ))[:max_profiles]
        return urls, {
            "status": "ok",
            "query": query,
            "author_records": len(lanes.get(query, [])),
            "profile_urls": urls,
            "failed_terms": sorted(searcher.failed_terms),
        }
    except Exception as exc:
        return [], {"status": "error", "query": query, "error": f"{type(exc).__name__}: {exc}"}


async def _run(args: argparse.Namespace) -> dict[str, Any]:
    settings = load_settings(args.env_file)
    if args.headed:
        settings = replace(settings, headless=False)

    profile_urls: list[str] = []
    search: dict[str, Any] | None = None
    if args.query:
        queried_urls, search = await _urls_from_query(args.query, settings, args.max_profiles, args.search_scrolls)
        profile_urls.extend(queried_urls)
    for raw_url in args.profile_url:
        try:
            profile_urls.append(normalize_profile_url(raw_url))
        except ValueError as exc:
            logger.warning("Skipping invalid profile URL %r: %s", raw_url, exc)
    profile_urls = list(dict.fromkeys(profile_urls))[:args.max_profiles]

    probes = []
    for profile_url in profile_urls:
        logger.info("diagnosing X profile %s", profile_url)
        if args.following_only:
            probes.append({
                "profile_url": profile_url,
                "following_page": await _probe_following_page(profile_url, settings, args.wait_ms),
            })
        else:
            probes.append(await _probe_profile(profile_url, settings, args.wait_ms, page_only=args.page_only))
    if args.following_only:
        following_pages = [item["following_page"] for item in probes]
        return {
            "generated_at": datetime.now(timezone.utc).isoformat(),
            "session_configured": bool(settings.x_session),
            "query_search": search,
            "profiles_requested": profile_urls,
            "profiles": probes,
            "summary": {
                "requested": len(profile_urls),
                "following_pages_ok": sum(item["status"] == "ok" for item in following_pages),
                "following_pages_current_code_would_stop": sum(
                    item.get("following_surface", {}).get("current_code_would_stop", False)
                    for item in following_pages
                ),
            },
        }
    return {
        "generated_at": datetime.now(timezone.utc).isoformat(),
        "session_configured": bool(settings.x_session),
        "query_search": search,
        "profiles_requested": profile_urls,
        "profiles": probes,
        "summary": {
            "requested": len(profile_urls),
            "profile_pages_ok": sum(item["profile_page"]["status"] == "ok" for item in probes),
            "profiles_parsed": sum(item["profile_parse"]["status"] == "ok" for item in probes),
            "timelines_fetched": sum(item["recent_posts"]["status"] == "ok" for item in probes),
        },
    }


def main() -> None:
    parser = argparse.ArgumentParser(description="Run a real X profile-fetch diagnostic without SQS or MongoDB.")
    source = parser.add_mutually_exclusive_group(required=True)
    source.add_argument("--query", help="Run one real X Latest search, then diagnose discovered profiles.")
    source.add_argument("--profile-url", action="append", default=[], help="Diagnose one X profile URL; repeatable.")
    parser.add_argument("--max-profiles", type=_positive_int, default=3, help="Maximum profiles to diagnose (default: 3).")
    parser.add_argument("--search-scrolls", type=_non_negative_int, default=1, help="Additional X Latest scrolls when using --query (default: 1).")
    parser.add_argument("--wait-ms", type=_positive_int, default=3_500, help="Milliseconds to wait after X navigation (default: 3500).")
    parser.add_argument("--page-only", action="store_true", help="Inspect only the profile page; skip a second parse fetch and timeline fetch.")
    parser.add_argument(
        "--following-only",
        action="store_true",
        help="Inspect the authenticated Following page used by snowball; skip profile/timeline fetching.",
    )
    parser.add_argument("--headed", action="store_true", help="Show the browser for login/challenge diagnosis.")
    parser.add_argument("--env-file", help="Environment file to load (default: .env).")
    parser.add_argument("--output", type=Path, default=Path("data/diagnostics/x_fetch_diagnostic.json"))
    args = parser.parse_args()
    logging.basicConfig(level=logging.INFO, format="%(levelname)s %(name)s: %(message)s")
    report = asyncio.run(_run(args))
    args.output.parent.mkdir(parents=True, exist_ok=True)
    args.output.write_text(json.dumps(report, indent=2, ensure_ascii=False) + "\n")
    print(json.dumps({"output": str(args.output), "summary": report["summary"]}, indent=2))


if __name__ == "__main__":
    main()
