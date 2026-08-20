from __future__ import annotations

import asyncio
import re
import logging
import random
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlencode

from .extractors import normalize_handle
from .models import CandidateEvidence
from .x_people_search import prepare_x_cookies
from .x_profile_posts import _parse_aria_metrics

logger = logging.getLogger(__name__)


def build_latest_search_query(topic_term: str, language: str = "en") -> str:
    escaped = topic_term.replace('"', " ").strip()
    return f'"{escaped}" min_faves:200 -is:retweet lang:{language}'


def build_latest_search_url(topic_term: str, language: str = "en") -> str:
    return "https://x.com/search?" + urlencode({
        "q": build_latest_search_query(topic_term, language),
        "src": "typed_query",
        "f": "live",
    })


@dataclass
class PostAuthor:
    handle: str
    display_name: str | None
    evidence: CandidateEvidence


class XPostSearcher:
    """Authenticated adapter for X's Latest post-search surface."""

    def __init__(self, headless: bool = True, x_session: str | None = None, timeout_ms: int = 30_000):
        self.headless = headless
        self.x_session = x_session
        self.timeout_ms = timeout_ms

    async def search(
        self,
        topic_terms: list[str],
        *,
        language: str = "en",
        authors_per_query: int = 20,
        max_scrolls_per_query: int = 8,
    ) -> dict[str, list[PostAuthor]]:
        if not self.x_session:
            return {term: [] for term in topic_terms}
        from playwright.async_api import async_playwright

        output: dict[str, list[PostAuthor]] = {}
        async with async_playwright() as playwright:
            browser = await playwright.chromium.launch(headless=self.headless)
            context = await browser.new_context(viewport={"width": 1280, "height": 1000})
            cookies = prepare_x_cookies(self.x_session)
            if cookies:
                await context.add_cookies(cookies)
            try:
                for index, term in enumerate(topic_terms):
                    if index:
                        delay = random.uniform(1.0, 3.0)
                        logger.info("X Latest pacing: waiting %.2fs before next keyword", delay)
                        await asyncio.sleep(delay)
                    logger.info("X Latest lane: searching %r (author cap=%d, scroll cap=%d)", term, authors_per_query, max_scrolls_per_query)
                    page = await context.new_page()
                    page.set_default_timeout(self.timeout_ms)
                    found: set[str] = set()
                    collected: list[PostAuthor] = []
                    seen_posts: set[str] = set()
                    try:
                        await page.goto(build_latest_search_url(term, language), wait_until="domcontentloaded")
                        await page.wait_for_timeout(2500)
                        for scroll in range(max_scrolls_per_query + 1):
                            for author in await extract_post_authors(page, term):
                                key = author.handle.lower()
                                if key not in found and len(found) >= authors_per_query:
                                    continue
                                found.add(key)
                                post_key = author.evidence.post_url or f"{key}:{author.evidence.posted_at}"
                                if post_key not in seen_posts:
                                    collected.append(author)
                                    seen_posts.add(post_key)
                            if len(found) >= authors_per_query or scroll == max_scrolls_per_query:
                                break
                            logger.info(
                                "X Latest lane %r: scroll %d/%d, %d unique authors",
                                term,
                                scroll + 1,
                                max_scrolls_per_query,
                                len(found),
                            )
                            await page.mouse.wheel(0, 2400)
                            await page.wait_for_timeout(1200)
                    except Exception:
                        pass
                    finally:
                        try:
                            await asyncio.wait_for(page.close(), timeout=5)
                        except Exception:
                            pass
                    output[term] = collected
                    logger.info("X Latest lane: %r complete (%d unique authors, %d post records)", term, len(found), len(collected))
            finally:
                for resource in (context, browser):
                    try:
                        await asyncio.wait_for(resource.close(), timeout=5)
                    except Exception:
                        pass
        return output


async def extract_post_authors(page: Any, topic_term: str) -> list[PostAuthor]:
    raw_posts = await page.locator('article[data-testid="tweet"]').evaluate_all(
        """
        articles => articles.map(article => {
          const time = article.querySelector('time');
          const statusLink = time && time.closest('a');
          const href = statusLink ? statusLink.getAttribute('href') : null;
          const textNode = article.querySelector('[data-testid="tweetText"]');
          const userName = article.querySelector('[data-testid="User-Name"]');
          const aria = Array.from(article.querySelectorAll('[aria-label]'))
            .map(e => e.getAttribute('aria-label')).join(' | ');
          return {
            href,
            created_at: time ? time.getAttribute('datetime') : null,
            text: textNode ? textNode.innerText : (article.innerText || ''),
            user_name: userName ? userName.innerText : '',
            aria
          };
        })
        """
    )
    output: list[PostAuthor] = []
    seen: set[str] = set()
    for raw in raw_posts:
        match = re.match(r"^/([A-Za-z0-9_]{1,15})/status/([0-9]+)", raw.get("href") or "")
        handle = normalize_handle(match.group(1)) if match else None
        if not handle or handle.lower() in seen:
            continue
        seen.add(handle.lower())
        user_lines = [line.strip() for line in (raw.get("user_name") or "").splitlines() if line.strip()]
        display_name = next((line for line in user_lines if not line.startswith("@")), None)
        metrics = _parse_aria_metrics(raw.get("aria") or "")
        href = raw.get("href")
        output.append(PostAuthor(
            handle=handle,
            display_name=display_name,
            evidence=CandidateEvidence(
                type="x_post",
                query=topic_term,
                post_url=f"https://x.com{href}",
                posted_at=raw.get("created_at"),
                text=(raw.get("text") or "")[:500],
                likes=metrics.get("likes"),
                reposts=metrics.get("reposts"),
                replies=metrics.get("replies"),
                views=metrics.get("views"),
            ),
        ))
    return output
