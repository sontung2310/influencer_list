import pytest
from unittest.mock import ANY

from x_influencer_discovery.queueing import DurableProfileQueue, QueueMessage, ReceivedProfileMessage, normalize_profile_url


@pytest.mark.parametrize(
    ("raw_url", "expected"),
    [
        ("https://x.com/ChiefMartec", "https://x.com/chiefmartec"),
        ("https://www.x.com/chiefmartec/", "https://x.com/chiefmartec"),
        ("https://twitter.com/chiefmartec", "https://x.com/chiefmartec"),
        ("x.com/chiefmartec", "https://x.com/chiefmartec"),
    ],
)
def test_normalize_profile_url_returns_a_single_canonical_identity(raw_url, expected):
    assert normalize_profile_url(raw_url) == expected


@pytest.mark.parametrize(
    "raw_url",
    [
        "https://x.com/chiefmartec/status/123",
        "https://x.com/search?q=marketing",
        "https://example.com/chiefmartec",
        "https://x.com/",
    ],
)
def test_normalize_profile_url_rejects_non_profile_urls(raw_url):
    with pytest.raises(ValueError):
        normalize_profile_url(raw_url)


def test_queue_message_body_contains_only_the_normalized_profile_url():
    message = QueueMessage.from_url("https://twitter.com/ChiefMartec")

    assert message.profile_url == "https://x.com/chiefmartec"
    assert message.body() == '{"profile_url":"https://x.com/chiefmartec"}'


class FakeSQS:
    def __init__(self):
        self.sent = []
        self.deleted = []
        self.visibility = []
        self.messages = []
        self.receives = []
        self.calls = []

    def send_message(self, **kwargs):
        self.calls.append("send")
        self.sent.append(kwargs)
        return {"MessageId": str(len(self.sent))}

    def receive_message(self, **kwargs):
        self.receives.append(kwargs)
        return {"Messages": self.messages[: kwargs["MaxNumberOfMessages"]]}

    def delete_message(self, **kwargs):
        self.calls.append("delete")
        self.deleted.append(kwargs)

    def change_message_visibility(self, **kwargs):
        self.visibility.append(kwargs)

    def get_queue_attributes(self, **_kwargs):
        return {"Attributes": {"ApproximateNumberOfMessages": "2", "ApproximateNumberOfMessagesNotVisible": "1"}}


def test_fifo_producer_deduplicates_a_run_and_sends_contract_fields_only():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="marketing-eye")

    assert queue.send("https://twitter.com/ChiefMartec") is True
    assert queue.send("https://x.com/chiefmartec") is False

    sent = sqs.sent[0]
    assert sent["QueueUrl"] == "https://sqs.local/profile.fifo"
    assert sent["MessageBody"] == '{"profile_url":"https://x.com/chiefmartec"}'
    assert sent["MessageGroupId"] == DurableProfileQueue.profile_group_id("https://x.com/chiefmartec")
    assert len(sent["MessageDeduplicationId"]) == 64
    assert queue.appearance_count("https://x.com/chiefmartec") == 2


def test_snowball_send_keeps_deduplication_but_does_not_add_frequency_score_input():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="marketing-eye")

    assert queue.send_snowball("https://x.com/ChiefMartec") is True
    assert queue.appearance_count("https://x.com/chiefmartec") == 0
    assert queue.send("https://x.com/chiefmartec") is False
    assert queue.appearance_count("https://x.com/chiefmartec") == 1


def test_snowball_send_accepts_a_full_account_message_envelope():
    sqs = FakeSQS()
    queue = DurableProfileQueue(
        sqs,
        queue_url="https://sqs.local/profile.fifo",
        company_id="acme",
        platform="x",
    )
    account = QueueMessage.from_account(
        company_id="acme",
        platform="x",
        account={
            "account_id": "url:https://x.com/followed",
            "handle": "followed",
            "profile_url": "https://x.com/followed",
        },
    )

    assert queue.send_snowball(account) is True
    assert sqs.sent[0]["MessageBody"] == (
        '{"company_id":"acme","platform":"x","account":'
        '{"account_id":"url:https://x.com/followed","handle":"followed",'
        '"profile_url":"https://x.com/followed"}}'
    )


def test_fifo_messages_use_independent_profile_groups_while_the_consumer_receives_batches():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="marketing-eye")

    assert queue.send("https://x.com/personone") is True
    assert queue.send("https://x.com/persontwo") is True

    assert {message["MessageGroupId"] for message in sqs.sent} == {
        DurableProfileQueue.profile_group_id("https://x.com/personone"),
        DurableProfileQueue.profile_group_id("https://x.com/persontwo"),
    }


def test_receive_accepts_new_profile_groups_and_legacy_company_groups_only():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="acme")
    sqs.messages = [
        {
            "Body": '{"profile_url":"https://x.com/janedoe"}',
            "ReceiptHandle": "new-group",
            "MessageId": "1",
            "Attributes": {
                "ApproximateReceiveCount": "1",
                "MessageGroupId": queue.profile_group_id("https://x.com/janedoe"),
            },
        },
        {
            "Body": '{"profile_url":"https://x.com/legacy"}',
            "ReceiptHandle": "legacy-group",
            "MessageId": "2",
            "Attributes": {"ApproximateReceiveCount": "1", "MessageGroupId": "acme"},
        },
        {
            "Body": '{"profile_url":"https://x.com/wronggroup"}',
            "ReceiptHandle": "wrong-group",
            "MessageId": "3",
            "Attributes": {"ApproximateReceiveCount": "1", "MessageGroupId": "another-company"},
        },
    ]

    received = queue.receive()

    assert [message.profile_url for message in received] == [
        "https://x.com/janedoe",
        "https://x.com/legacy",
        None,
    ]
    assert received[2].parse_error == "queue message group does not match the company"


def test_begin_run_resets_only_run_local_deduplication_and_frequency_state():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="marketing-eye")

    assert queue.send("https://x.com/janedoe") is True
    assert queue.send("https://x.com/janedoe") is False
    assert queue.appearance_count("https://x.com/janedoe") == 2
    queue.begin_run()

    assert queue.appearance_count("https://x.com/janedoe") == 0
    assert queue.send("https://x.com/janedoe") is True
    assert len(sqs.sent) == 2
    assert sqs.sent[0]["MessageDeduplicationId"] != sqs.sent[1]["MessageDeduplicationId"]


def test_receive_acknowledge_and_queue_depth_use_only_sqs_delivery_state():
    sqs = FakeSQS()
    sqs.messages = [{
        "Body": '{"profile_url":"https://x.com/janedoe"}',
        "ReceiptHandle": "receipt-1",
        "Attributes": {"ApproximateReceiveCount": "2"},
        "MessageId": "message-1",
    }]
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="acme", receive_batch_size=10)

    messages = queue.receive()
    assert messages == [ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "message-1", 2)]
    queue.acknowledge(messages[0])

    assert sqs.deleted == [{"QueueUrl": "https://sqs.local/profile.fifo", "ReceiptHandle": "receipt-1"}]
    assert queue.depth() == 3


def test_release_for_retry_keeps_the_message_unacknowledged_and_visible_immediately():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="acme")
    message = ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "message-1", 1)

    queue.release_for_retry(message)

    assert sqs.deleted == []
    assert sqs.visibility == [{
        "QueueUrl": "https://sqs.local/profile.fifo",
        "ReceiptHandle": "receipt-1",
        "VisibilityTimeout": 0,
    }]


def test_defer_for_manual_resume_sends_a_fresh_url_only_copy_before_acknowledging_original():
    sqs = FakeSQS()
    queue = DurableProfileQueue(sqs, queue_url="https://sqs.local/profile.fifo", company_slug="acme")
    message = ReceivedProfileMessage("https://x.com/janedoe", "receipt-1", "message-1", 1)

    assert queue.defer_for_manual_resume(message) is True

    assert sqs.sent == [{
        "QueueUrl": "https://sqs.local/profile.fifo",
        "MessageBody": '{"profile_url":"https://x.com/janedoe"}',
        "MessageGroupId": DurableProfileQueue.profile_group_id("https://x.com/janedoe"),
        "MessageDeduplicationId": ANY,
    }]
    assert len(sqs.sent[0]["MessageDeduplicationId"]) == 64
    assert sqs.deleted == [{"QueueUrl": "https://sqs.local/profile.fifo", "ReceiptHandle": "receipt-1"}]
    assert sqs.calls == ["send", "delete"]
    # Deferral is not a discovery source and must not change scoring frequency.
    assert queue.appearance_count("https://x.com/janedoe") == 0


def test_receive_uses_bounded_long_polling_to_avoid_early_empty_short_polls():
    sqs = FakeSQS()
    queue = DurableProfileQueue(
        sqs,
        queue_url="https://sqs.local/profile.fifo",
        company_slug="acme",
        receive_wait_time_seconds=2,
    )

    queue.receive()

    assert sqs.receives[-1]["WaitTimeSeconds"] == 2


def test_provisioning_creates_fifo_work_and_dead_letter_queues_with_redrive_policy():
    class ProvisioningSQS:
        def __init__(self):
            self.created = []

        def get_queue_url(self, **_kwargs):
            raise RuntimeError("queue does not exist")

        def create_queue(self, **kwargs):
            self.created.append(kwargs)
            return {"QueueUrl": f"https://sqs.local/{kwargs['QueueName']}"}

        def get_queue_attributes(self, **kwargs):
            if kwargs["QueueUrl"].endswith("-dlq.fifo"):
                return {"Attributes": {"QueueArn": "arn:aws:sqs:local:123:acme-profile-urls-dlq.fifo"}}
            return {"Attributes": {}}

    sqs = ProvisioningSQS()
    queue = DurableProfileQueue.provision(sqs, queue_name="acme-profile-urls.fifo", company_slug="acme")

    assert queue.queue_url.endswith("acme-profile-urls.fifo")
    assert sqs.created[0] == {"QueueName": "acme-profile-urls-dlq.fifo", "Attributes": {"FifoQueue": "true"}}
    assert sqs.created[1]["Attributes"]["FifoQueue"] == "true"
    assert '"maxReceiveCount": "1"' in sqs.created[1]["Attributes"]["RedrivePolicy"]


def test_shared_platform_queue_body_and_identity_include_company_context():
    sqs = FakeSQS()
    queue = DurableProfileQueue(
        sqs,
        queue_url="https://sqs.local/x-profile-jobs.fifo",
        company_id="company_a",
        platform="x",
    )

    assert queue.send(
        "https://x.com/chiefmartec",
        account_id="123456789",
        handle="chiefmartec",
    ) is True
    assert queue.send(
        "https://x.com/chiefmartec",
        company_id="company_b",
        account_id="123456789",
        handle="chiefmartec",
    ) is True

    assert sqs.sent[0]["MessageBody"] == (
        '{"company_id":"company_a","platform":"x","account":'
        '{"account_id":"123456789","handle":"chiefmartec",'
        '"profile_url":"https://x.com/chiefmartec"}}'
    )
    assert sqs.sent[0]["MessageGroupId"] == sqs.sent[1]["MessageGroupId"]
    assert sqs.sent[0]["MessageDeduplicationId"] != sqs.sent[1]["MessageDeduplicationId"]


def test_platform_queue_uses_url_fallback_when_native_account_id_is_missing():
    message = QueueMessage.from_url(
        "https://www.tiktok.com/@creator",
        company_id="company_a",
        platform="tiktok",
        handle="creator",
    )

    assert message.account_id == "url:https://www.tiktok.com/@creator"
    assert QueueMessage.from_body(message.body()) == message
