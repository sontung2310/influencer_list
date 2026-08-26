from datetime import datetime, timedelta, timezone

from x_influencer_discovery.models import CountValue, XProfile
from x_influencer_discovery.storage import CompanyCandidateStore


class _UpdateResult:
    def __init__(self, matched_count: int):
        self.matched_count = matched_count


class _DeleteResult:
    def __init__(self, deleted_count):
        self.deleted_count = deleted_count


class FakeCollection:
    def __init__(self):
        self.documents = {}
        self.indexes = []

    def create_index(self, keys, **kwargs):
        self.indexes.append((keys, kwargs))

    def replace_one(self, selector, replacement, upsert=False):
        url = selector["profile_url"]
        matched = int(url in self.documents)
        self.documents[url] = replacement
        return _UpdateResult(matched)

    def find(self, _selector):
        return list(self.documents.values())

    def find_one(self, selector, _projection=None):
        return self.documents.get(selector["profile_url"])

    def delete_one(self, selector):
        return _DeleteResult(int(self.documents.pop(selector["profile_url"], None) is not None))


def _profile(handle="janedoe", bio="Marketing strategist"):
    return XProfile(
        name="Jane Doe",
        handle=handle,
        profile_url=f"https://x.com/{handle}",
        bio=bio,
        profile_img_url="https://images.example/jane.jpg",
        followers=CountValue("12K", 12_000),
        following=CountValue("100", 100),
    )


def test_company_store_creates_current_state_indexes_and_idempotently_upserts():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    now = datetime(2026, 8, 22, tzinfo=timezone.utc)

    first = store.upsert(_profile(), [{"text": "Post one"}], final_score=62, updated_at=now)
    second = store.upsert(_profile(bio="Updated marketing strategist"), [{"text": "Updated post"}], final_score=73, updated_at=now)

    assert first == "inserted"
    assert second == "updated"
    assert collection.indexes == [([("profile_url", 1)], {"unique": True}), ([("latest_final_score", -1)], {})]
    assert len(collection.documents) == 1
    document = collection.documents["https://x.com/janedoe"]
    assert document == {
        "profile_url": "https://x.com/janedoe",
        "handle": "janedoe",
        "profile": {
            "name": "Jane Doe",
            "bio": "Updated marketing strategist",
            "profile_img_url": "https://images.example/jane.jpg",
            "followers": 12_000,
            "following": 100,
            "recent_posts": [{"text": "Updated post"}],
        },
        "latest_final_score": 73,
        "updated_at": now,
    }


def test_company_store_returns_a_leaderboard_descending_by_latest_score():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    store.upsert(_profile("low"), [], final_score=10)
    store.upsert(_profile("high"), [], final_score=90)

    assert [item["handle"] for item in store.leaderboard()] == ["high", "low"]


def test_company_store_normalizes_case_and_legacy_twitter_urls_before_upsert():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    profile = _profile("JaneDoe")
    profile.profile_url = "https://twitter.com/JaneDoe"

    store.upsert(profile, [], final_score=10)
    store.upsert(_profile("janedoe"), [], final_score=20)

    assert list(collection.documents) == ["https://x.com/janedoe"]
    assert collection.documents["https://x.com/janedoe"]["latest_final_score"] == 20


def test_company_store_identifies_fresh_candidates_by_normalized_url_and_update_time():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    now = datetime(2026, 8, 25, 12, tzinfo=timezone.utc)
    store.upsert(_profile("JaneDoe"), [], final_score=20, updated_at=now)

    assert store.is_fresh(
        "https://twitter.com/janedoe", refresh_after_hours=24, now=now
    ) is True
    assert store.is_fresh(
        "https://x.com/janedoe", refresh_after_hours=24, now=now + timedelta(hours=24)
    ) is True
    assert store.is_fresh(
        "https://x.com/janedoe", refresh_after_hours=24, now=now + timedelta(hours=24, seconds=1)
    ) is False
    assert store.is_fresh(
        "https://x.com/notsaved", refresh_after_hours=24, now=now
    ) is False


def test_company_store_removes_a_candidate_after_a_later_business_rejection():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    store.upsert(_profile(), [], final_score=20)

    assert store.delete("https://twitter.com/JaneDoe") is True
    assert store.leaderboard() == []


def test_leaderboard_documents_are_safe_for_json_output():
    collection = FakeCollection()
    store = CompanyCandidateStore(collection)
    now = datetime(2026, 8, 22, tzinfo=timezone.utc)
    store.upsert(_profile(), [], final_score=20, updated_at=now)
    collection.documents["https://x.com/janedoe"]["_id"] = object()

    item = store.leaderboard()[0]
    assert "_id" not in item
    assert item["updated_at"] == "2026-08-22T00:00:00+00:00"


def test_company_collection_name_is_stable_and_company_scoped():
    assert CompanyCandidateStore.collection_name("Marketing Eye") == "marketing_eye_candidates"
    assert CompanyCandidateStore.collection_name("ACME.com.au") == "acme_com_au_candidates"
