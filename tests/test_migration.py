from datetime import datetime, timezone

from x_influencer_discovery.migration import (
    MigrationReport,
    handoff_queue_messages,
    migrate_candidate_documents,
)


class _Result:
    def __init__(self, matched_count=0):
        self.matched_count = matched_count


class _Collection:
    def __init__(self):
        self.documents = []

    def find_one(self, selector):
        return next(
            (item for item in self.documents if item["account"]["account_id"] == selector["account.account_id"]),
            None,
        )

    def replace_one(self, selector, document, upsert=False):
        existing = self.find_one(selector)
        if existing is not None:
            self.documents[self.documents.index(existing)] = document
            return _Result(1)
        self.documents.append(document)
        return _Result(0)


def _legacy(score=82):
    return {
        "profile_url": "https://twitter.com/ChiefMartec",
        "handle": "chiefmartec",
        "profile": {
            "name": "Scott Brinker",
            "bio": "Analyst",
            "profile_img_url": "https://images.example/avatar.jpg",
            "followers": 43_000,
            "following": 8_000,
            "recent_posts": [{"text": "Post"}],
        },
        "latest_final_score": score,
        "updated_at": datetime(2026, 8, 20, tzinfo=timezone.utc),
    }


def test_candidate_migration_is_repeatable_and_maps_old_fields():
    target = _Collection()
    first = migrate_candidate_documents(
        [_legacy()],
        target,
        company_id="company_a",
        company_name="Company A",
    )
    second = migrate_candidate_documents(
        [_legacy()],
        target,
        company_id="company_a",
        company_name="Company A",
    )

    assert first.target_inserted == 1
    assert second.target_updated == 1
    assert len(target.documents) == 1
    document = target.documents[0]
    assert document["account"]["account_id"] == "url:https://x.com/chiefmartec"
    assert document["profile"]["display_name"] == "Scott Brinker"
    assert document["platform_data"]["recent_posts"][0]["text"] == "Post"
    assert "account_key" not in document
    assert "last_evaluated_at" not in document


def test_queue_handoff_acknowledges_source_only_after_target_send():
    class Source:
        def __init__(self):
            self.acknowledged = []
            self.done = False

        def receive(self):
            if self.done:
                return []
            self.done = True
            from x_influencer_discovery.queueing import ReceivedProfileMessage
            return [ReceivedProfileMessage("https://x.com/janedoe", "receipt", "1", 1)]

        def acknowledge(self, message):
            self.acknowledged.append(message.receipt_handle)

    class Target:
        def __init__(self):
            self.sent = []

        def send(self, url, **kwargs):
            self.sent.append((url, kwargs))
            return True

    source, target = Source(), Target()
    report = handoff_queue_messages(source, target, company_id="company_a")

    assert report.source_messages_inspected == 1
    assert report.target_messages_sent == 1
    assert report.source_messages_acknowledged == 1
    assert source.acknowledged == ["receipt"]
    assert target.sent[0][1]["company_id"] == "company_a"
