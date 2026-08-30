import asyncio
import json
from contextlib import asynccontextmanager, contextmanager
from pathlib import Path

from x_influencer_discovery.extractors import SnowballRelationships
from x_influencer_discovery.models import AccountRef
from x_influencer_discovery.pipeline import run_snowball_pipeline
from x_influencer_discovery.queueing import QueueMessage
from x_influencer_discovery.snowball import SnowballCheckpoint
from x_influencer_discovery.storage import CandidateStore
from x_influencer_discovery.x_profile_posts import XFollowingRateLimitError
from x_influencer_discovery.config import Settings


def test_candidate_store_selects_strictly_above_score_in_descending_order():
    class Collection:
        def create_index(self, *_args, **_kwargs):
            pass

        def find(self, selector):
            assert selector["evaluation.latest_final_score"] == {"$gt": 60}
            return [
                {
                    "company_id": "acme",
                    "platform": "x",
                    "account": {
                        "account_id": "url:https://x.com/low",
                        "handle": "low",
                        "profile_url": "https://x.com/low",
                    },
                    "evaluation": {"latest_final_score": 60},
                },
                {
                    "company_id": "acme",
                    "platform": "x",
                    "account": {
                        "account_id": "url:https://x.com/top",
                        "handle": "top",
                        "profile_url": "https://x.com/top",
                    },
                    "evaluation": {"latest_final_score": 88},
                },
                {
                    "company_id": "acme",
                    "platform": "x",
                    "account": {
                        "account_id": "url:https://x.com/middle",
                        "handle": "middle",
                        "profile_url": "https://x.com/middle",
                    },
                    "evaluation": {"latest_final_score": 61},
                },
            ]

    seeds = CandidateStore(Collection()).seed_accounts(
        company_id="acme",
        platform="x",
        minimum_score=60,
        limit=2,
    )

    assert [seed.handle for seed in seeds] == ["top", "middle"]


def test_snowball_checkpoint_round_trips_and_writes_atomically(tmp_path):
    path = tmp_path / "snowball-progress.json"
    checkpoint = SnowballCheckpoint.new(
        path,
        company_id="acme",
        platform="x",
        output_path=tmp_path / "output.json",
        minimum_seed_score=60,
        seed_accounts=[AccountRef("url:https://x.com/seed", "seed", "https://x.com/seed")],
    )
    checkpoint.record_submitted(AccountRef("url:https://x.com/child", "child", "https://x.com/child"))
    checkpoint.save()

    loaded = SnowballCheckpoint.load(
        path,
        company_id="acme",
        platform="x",
        output_path=tmp_path / "output.json",
        minimum_seed_score=60,
    )

    assert loaded.account_was_submitted(
        AccountRef("url:https://x.com/child", "child", "https://x.com/child")
    )
    assert json.loads(path.read_text())["status"] == "running"


def test_snowball_resume_reuses_checkpoint_and_does_not_resubmit_partial_child(tmp_path):
    seeds = [
        AccountRef("url:https://x.com/seedone", "seedone", "https://x.com/seedone"),
        AccountRef("url:https://x.com/seedtwo", "seedtwo", "https://x.com/seedtwo"),
    ]

    class Store:
        def seed_accounts(self, **_kwargs):
            return seeds

        def is_fresh(self, *_args, **_kwargs):
            return False

        def leaderboard(self, **_kwargs):
            return []

    class Queue:
        def __init__(self):
            self.sent = []

        def begin_run(self):
            pass

        def receive(self):
            return []

        def depth(self):
            return 0

        def dead_letter_depth(self):
            return 0

        def send_snowball(self, message):
            assert isinstance(message, QueueMessage)
            self.sent.append(message)
            return True

    class Worker:
        def __init__(self, rate_limited):
            self.rate_limited = rate_limited
            self.following_calls = []
            self.context_enters = 0
            self.context_exits = 0

        @asynccontextmanager
        async def batch_context(self):
            self.context_enters += 1
            try:
                yield
            finally:
                self.context_exits += 1

        async def wait_before_handle(self, _profile_url):
            pass

        async def fetch_following(self, handle, _max_scrolls):
            self.following_calls.append(handle)
            if self.rate_limited:
                self.rate_limited = False
                raise XFollowingRateLimitError(
                    handle,
                    {"https://x.com/childone"},
                    {
                        "visible_markers": ["something_went_wrong"],
                        "user_cell_count": 0,
                        "page_title": "Following / X",
                        "final_url": f"https://x.com/{handle}/following",
                    },
                )
            if handle == "seedone":
                return SnowballRelationships(
                    ("https://x.com/childone", "https://x.com/childtwo"),
                    False,
                )
            return SnowballRelationships((), False)

    @contextmanager
    def lock():
        yield

    settings = Settings(
        company_summary="Marketing company",
        x_worker_lock_path=tmp_path / "lock",
        x_fetch_log_dir=tmp_path / "logs",
    )
    output_path = tmp_path / "snowball.json"
    queue = Queue()
    store = Store()
    first_worker = Worker(rate_limited=True)

    first = asyncio.run(run_snowball_pipeline(
        "snowball",
        10,
        settings,
        output_path,
        company_id="acme",
        company_name="Acme",
        company_domain="acme.com",
        platform="x",
        related_terms=["marketing"],
        candidate_store=store,
        queue=queue,
        worker=first_worker,
        classifier=object(),
        embedding_matcher=object(),
        worker_lock=lock(),
    ))

    progress_path = Path(first["snowball_progress_file"])
    progress = json.loads(progress_path.read_text())
    assert first["status"] == "stopped_x_rate_limit"
    assert progress["active_seed_index"] == 0
    assert [message.account.handle for message in queue.sent] == ["childone"]
    assert first_worker.context_enters == first_worker.context_exits == 1

    second_worker = Worker(rate_limited=False)
    second = asyncio.run(run_snowball_pipeline(
        "snowball",
        10,
        settings,
        output_path,
        company_id="acme",
        company_name="Acme",
        company_domain="acme.com",
        platform="x",
        related_terms=["marketing"],
        candidate_store=store,
        queue=queue,
        worker=second_worker,
        classifier=object(),
        embedding_matcher=object(),
        resume=True,
        worker_lock=lock(),
    ))

    assert second["status"] == "completed"
    assert [message.account.handle for message in queue.sent] == ["childone", "childtwo"]
    assert second_worker.following_calls == ["seedone", "seedtwo"]
    assert second_worker.context_enters == second_worker.context_exits == 1
    assert json.loads(queue.sent[0].body()) == {
        "company_id": "acme",
        "platform": "x",
        "account": {
            "account_id": "url:https://x.com/childone",
            "handle": "childone",
            "profile_url": "https://x.com/childone",
        },
    }
