from datetime import datetime, timezone

from x_influencer_discovery.models import CountValue, XProfile
from x_influencer_discovery.platforms import (
    account_id_for,
    account_ref,
    get_platform_adapter,
    normalize_profile_url,
    queue_name,
)
from x_influencer_discovery.storage import CandidateStore


class _Result:
    def __init__(self, matched_count=0, deleted_count=0):
        self.matched_count = matched_count
        self.deleted_count = deleted_count


class _Collection:
    def __init__(self):
        self.documents = []
        self.indexes = []

    def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))

    def replace_one(self, selector, replacement, upsert=False):
        for index, document in enumerate(self.documents):
            if all(_lookup(document, key) == value for key, value in selector.items()):
                self.documents[index] = replacement
                return _Result(matched_count=1)
        self.documents.append(replacement)
        return _Result()

    def find_one(self, selector, _projection=None):
        return next(
            (document for document in self.documents if all(_lookup(document, key) == value for key, value in selector.items())),
            None,
        )

    def delete_one(self, selector):
        for index, document in enumerate(self.documents):
            if all(_lookup(document, key) == value for key, value in selector.items()):
                self.documents.pop(index)
                return _Result(deleted_count=1)
        return _Result()

    def find(self, selector):
        return [
            document for document in self.documents
            if all(_lookup(document, key) == value for key, value in selector.items())
        ]


def _lookup(document, path):
    value = document
    for part in path.split("."):
        value = value[part]
    return value


def _profile(handle="chiefmartec"):
    return XProfile(
        name="Scott Brinker",
        handle=handle,
        profile_url=f"https://x.com/{handle}",
        bio="Analyst",
        followers=CountValue("43K", 43_000),
        following=CountValue("8K", 8_000),
    )


def test_platform_contract_normalizes_urls_and_reserves_future_adapters():
    assert normalize_profile_url("https://twitter.com/ChiefMartec", "x") == "https://x.com/chiefmartec"
    assert normalize_profile_url("instagram.com/creator", "instagram") == "https://instagram.com/creator"
    assert normalize_profile_url("https://www.tiktok.com/@creator", "tiktok") == "https://www.tiktok.com/@creator"
    assert queue_name("x") == "x-profile-jobs.fifo"
    assert get_platform_adapter("instagram").implemented is False


def test_account_identity_prefers_native_id_and_falls_back_to_canonical_url():
    assert account_id_for("x", account_id="123", profile_url="https://x.com/changed") == "123"
    assert account_id_for("tiktok", profile_url="https://www.tiktok.com/@creator") == "url:https://www.tiktok.com/@creator"
    assert account_ref("instagram", profile_url="https://instagram.com/creator").handle == "creator"


def test_shared_candidate_store_is_company_platform_account_scoped():
    collection = _Collection()
    store = CandidateStore(collection)
    timestamp = datetime(2026, 8, 26, tzinfo=timezone.utc)

    store.upsert(
        _profile(),
        [{"text": "Post"}],
        company_id="company_a",
        company_name="Company A",
        platform="x",
        final_score=82,
        updated_at=timestamp,
    )
    store.upsert(
        _profile(),
        [],
        company_id="company_b",
        company_name="Company B",
        platform="x",
        final_score=61,
        updated_at=timestamp,
    )

    assert len(collection.documents) == 2
    assert store.leaderboard(company_id="company_a", platform="x")[0]["evaluation"]["latest_final_score"] == 82
    assert store.is_fresh(
        "https://x.com/chiefmartec",
        company_id="company_a",
        platform="x",
        refresh_after_hours=24,
        now=timestamp,
    ) is True
    assert "account_key" not in collection.documents[0]
    assert "last_evaluated_at" not in collection.documents[0]
    assert [keys for keys, _ in collection.indexes][0] == [
        ("company_id", 1), ("platform", 1), ("account.account_id", 1)
    ]


def test_shared_leaderboard_excludes_stale_and_invalid_timestamps_before_limit():
    collection = _Collection()
    store = CandidateStore(collection)
    now = datetime(2026, 8, 27, tzinfo=timezone.utc)

    store.upsert(
        _profile("freshhigh"),
        [],
        company_id="company_a",
        platform="x",
        final_score=80,
        updated_at=datetime(2026, 8, 26, tzinfo=timezone.utc),
    )
    store.upsert(
        _profile("exactcutoff"),
        [],
        company_id="company_a",
        platform="x",
        final_score=70,
        updated_at=datetime(2026, 7, 28, tzinfo=timezone.utc),
    )
    store.upsert(
        _profile("stalehigh"),
        [],
        company_id="company_a",
        platform="x",
        final_score=100,
        updated_at=datetime(2026, 7, 27, tzinfo=timezone.utc),
    )
    store.upsert(
        _profile("missingdate"),
        [],
        company_id="company_a",
        platform="x",
        final_score=90,
        updated_at=now,
    )
    collection.documents[-1]["updated_at"] = "not-a-timestamp"

    results = store.leaderboard(
        company_id="company_a",
        platform="x",
        limit=2,
        max_age_days=30,
        now=now,
    )

    assert [item["account"]["handle"] for item in results] == ["freshhigh", "exactcutoff"]
