from __future__ import annotations

import asyncio
import re
import logging
import random
from dataclasses import dataclass
from typing import Any, Callable
from urllib.parse import urlencode

from .extractors import estimate_count, normalize_handle
from .models import CandidateEvidence
from .queueing import normalize_profile_url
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
        self.failed_terms: set[str] = set()

    async def search(
        self,
        topic_terms: list[str],
        *,
        language: str = "en",
        authors_per_query: int = 20,
        max_scrolls_per_query: int = 8,
    ) -> dict[str, list[PostAuthor]]:
        self.failed_terms = set()
        if not self.x_session:
            self.failed_terms = set(topic_terms)
            logger.warning("X Latest discovery is unavailable because no authenticated X session is configured")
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
                        logger.debug("X Latest pacing: waiting %.2fs before next keyword", delay)
                        await asyncio.sleep(delay)
                    logger.info("X discovery: querying keyword=%r", term)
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
                            logger.debug(
                                "X Latest lane %r: scroll %d/%d, %d unique authors",
                                term,
                                scroll + 1,
                                max_scrolls_per_query,
                                len(found),
                            )
                            await page.mouse.wheel(0, 2400)
                            await page.wait_for_timeout(1200)
                    except Exception as exc:
                        self.failed_terms.add(term)
                        logger.warning("X Latest lane %r failed: %s", term, exc)
                    finally:
                        try:
                            await asyncio.wait_for(page.close(), timeout=5)
                        except Exception:
                            pass
                    output[term] = collected
                    logger.info("X discovery: found %d unique handles keyword=%r", len(found), term)
            finally:
                for resource in (context, browser):
                    try:
                        await asyncio.wait_for(resource.close(), timeout=5)
                    except Exception:
                        pass
        return output


def enqueue_x_search_results(
    queue: Any,
    lanes: dict[str, list[PostAuthor]],
    related_terms: list[str],
    *,
    company_id: str | None = None,
    platform: str = "x",
    on_discovered: Callable[[str], None] | None = None,
) -> int:
    """Send every X Latest author through the common URL-only producer."""
    sent = 0
    for term in related_terms:
        for author in lanes.get(term, []):
            profile_url = normalize_profile_url(f"https://x.com/{author.handle}")
            if on_discovered is not None:
                on_discovered(profile_url)
            try:
                sent += int(queue.send(
                    profile_url,
                    company_id=company_id,
                    platform=platform,
                    handle=author.handle,
                ))
            except TypeError:
                sent += int(queue.send(profile_url))
    return sent


async def extract_post_authors(page: Any, topic_term: str) -> list[PostAuthor]:
    # Keep discovery compatible with both X's legacy tweet cards and its
    # schema.org SocialMediaPosting article surface.
    raw_posts = await page.locator("article").evaluate_all(
        """
        articles => {
          const content = (element, property) => {
            const node = element.querySelector(`meta[itemprop="${property}"], [itemprop="${property}"]`);
            return node ? (node.getAttribute('content') || node.getAttribute('href') || node.innerText || '') : '';
          };
          const asPath = value => {
            if (!value) return null;
            try { return new URL(value, location.origin).pathname; }
            catch (_) { return value; }
          };
          return articles
            .filter(article => {
              const legacy = article.getAttribute('data-testid') === 'tweet';
              const schema = /SocialMediaPosting/i.test(article.getAttribute('itemtype') || '')
                || article.getAttribute('itemprop') === 'hasPart';
              const hasStatus = Boolean(article.querySelector('a[href*="/status/"], meta[itemprop="url"], [itemprop="url"]'));
              return legacy || schema || hasStatus;
            })
            .map(article => {
              const time = article.querySelector('time');
              const timeHref = time && time.closest('a') ? time.closest('a').getAttribute('href') : null;
              const statusHref = article.querySelector('a[href*="/status/"]')?.getAttribute('href');
              const href = asPath(timeHref || statusHref || content(article, 'url') || article.getAttribute('itemid'));
              const textNode = article.querySelector('[data-testid="tweetText"]');
              const userName = article.querySelector('[data-testid="User-Name"]');
              const schemaName = content(article, 'alternateName') || content(article, 'name');
              const aria = Array.from(article.querySelectorAll('[aria-label]'))
                .map(e => e.getAttribute('aria-label')).join(' | ');
              return {
                href,
                created_at: (time && time.getAttribute('datetime')) || content(article, 'datePublished') || content(article, 'dateCreated') || null,
                text: textNode ? textNode.innerText : (article.innerText || content(article, 'text')),
                user_name: userName ? userName.innerText : schemaName,
                aria,
                schema_metrics: {
                  replies: content(article, 'commentCount') || content(article, 'replyCount'),
                  reposts: content(article, 'repostCount') || content(article, 'shareCount'),
                  likes: content(article, 'likeCount'),
                  views: content(article, 'viewCount') || content(article, 'interactionCount'),
                },
              };
            });
        }
        """
    )
    output: list[PostAuthor] = []
    seen: set[str] = set()
    for raw in raw_posts:
        match = re.match(r"^/([A-Za-z0-9_]{1,15})/status/([0-9]+)", raw.get("href") or "", re.I)
        handle = normalize_handle(match.group(1)) if match else None
        if not handle or handle.lower() in seen:
            continue
        seen.add(handle.lower())
        user_lines = [line.strip() for line in (raw.get("user_name") or "").splitlines() if line.strip()]
        display_name = next((line for line in user_lines if not line.startswith("@")), None)
        metrics = _parse_aria_metrics(raw.get("aria") or "")
        schema_metrics = raw.get("schema_metrics") or {}
        for metric_name in ("replies", "reposts", "likes", "views"):
            if metrics.get(metric_name) is None and schema_metrics.get(metric_name) is not None:
                metrics[metric_name] = estimate_count(str(schema_metrics[metric_name]))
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
