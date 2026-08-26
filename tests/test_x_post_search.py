from x_influencer_discovery.models import CandidateEvidence
import asyncio

from x_influencer_discovery.pipeline import produce_x_discovery
from x_influencer_discovery.x_post_search import PostAuthor, XPostSearcher, enqueue_x_search_results, extract_post_authors


class Queue:
    def __init__(self):
        self.urls = []

    def send(self, url):
        if url in self.urls:
            return False
        self.urls.append(url)
        return True


def _author(handle):
    return PostAuthor(handle, handle.title(), CandidateEvidence(type="x_post", query="marketing"))


def test_x_term_results_enqueue_every_author_once_without_a_global_candidate_cap():
    queue = Queue()
    sent = enqueue_x_search_results(
        queue,
        {
            "marketing": [_author("JaneDoe"), _author("janedoe"), _author("second")],
            "marketing automation": [_author("third")],
        },
        ["marketing", "marketing automation"],
    )

    assert sent == 3
    assert queue.urls == [
        "https://x.com/janedoe",
        "https://x.com/second",
        "https://x.com/third",
    ]


def test_x_producer_reports_a_degraded_lane_when_one_term_failed():
    class Searcher:
        failed_terms = {"marketing automation"}

        async def search(self, _terms, **_options):
            return {"marketing": [_author("janedoe")], "marketing automation": []}

    queue = Queue()
    sent, degraded = asyncio.run(produce_x_discovery(
        queue,
        Searcher(),
        ["marketing", "marketing automation"],
        language="en",
        authors_per_query=20,
        max_scrolls_per_query=8,
    ))

    assert (sent, degraded) == (1, True)


def test_x_search_without_an_authenticated_session_marks_all_configured_lanes_degraded():
    searcher = XPostSearcher(x_session=None)

    lanes = asyncio.run(searcher.search(["marketing", "marketing automation"]))

    assert lanes == {"marketing": [], "marketing automation": []}
    assert searcher.failed_terms == {"marketing", "marketing automation"}


def test_x_latest_parser_accepts_schema_based_post_articles():
    class Locator:
        async def evaluate_all(self, script):
            assert "SocialMediaPosting" in script
            assert "datePublished" in script
            return [{
                "href": "/JaneDoe/status/123",
                "created_at": "2026-08-25T00:00:00.000Z",
                "text": "Schema post",
                "user_name": "Jane Doe\n@JaneDoe",
                "aria": "",
                "schema_metrics": {"likes": "12", "reposts": "3", "replies": "2", "views": "1.2K"},
            }]

    class Page:
        def locator(self, selector):
            assert selector == "article"
            return Locator()

    authors = asyncio.run(extract_post_authors(Page(), "marketing"))

    assert len(authors) == 1
    assert authors[0].handle.casefold() == "janedoe"
    assert authors[0].evidence.post_url == "https://x.com/JaneDoe/status/123"
    assert authors[0].evidence.likes == 12
    assert authors[0].evidence.reposts == 3
    assert authors[0].evidence.replies == 2
    assert authors[0].evidence.views == 1200
