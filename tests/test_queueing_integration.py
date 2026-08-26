"""Opt-in LocalStack integration coverage for the SQS durability contract."""

import os
import time
import uuid

import pytest

from x_influencer_discovery.queueing import DurableProfileQueue


pytestmark = pytest.mark.localstack


def _receive_until(queue: DurableProfileQueue, predicate, timeout_seconds: float = 5.0):
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        messages = queue.receive()
        if messages and predicate(messages[0]):
            return messages[0]
        time.sleep(0.05)
    raise AssertionError("timed out waiting for LocalStack queue delivery")


def _wait_for(predicate, timeout_seconds: float = 5.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        if predicate():
            return
        time.sleep(0.05)
    raise AssertionError("timed out waiting for LocalStack state")


def _receive_to_trigger_redrive(queue: DurableProfileQueue) -> bool:
    """Ask SQS to evaluate redrive without hiding an unexpected delivery."""
    messages = queue.receive()
    # LocalStack may return the over-limit delivery before moving it to the
    # DLQ. Release it immediately so this five-second assertion does not turn
    # into a 60-second visibility wait.
    for message in messages:
        queue.release_for_retry(message)
    return queue.dead_letter_depth() == 1


def test_localstack_fifo_visibility_retry_and_dlq_redrive():
    if os.getenv("RUN_LOCALSTACK_TESTS") != "1":
        pytest.skip("set RUN_LOCALSTACK_TESTS=1 to run LocalStack integration tests")
    try:
        import boto3
    except Exception as exc:  # pragma: no cover - host SDK mismatch
        pytest.skip(f"boto3 is unavailable: {exc}")

    endpoint = os.getenv("SQS_ENDPOINT_URL", "http://localhost:4566")
    client = boto3.client(
        "sqs",
        endpoint_url=endpoint,
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
    )
    try:
        client.list_queues()
    except Exception as exc:  # pragma: no cover - depends on a local daemon
        pytest.skip(f"LocalStack SQS is unavailable at {endpoint}: {exc}")

    slug = f"it-{uuid.uuid4().hex[:12]}"
    queue = DurableProfileQueue.provision(
        client,
        queue_name=f"{slug}-profile-urls.fifo",
        company_slug=slug,
        visibility_timeout_seconds=60,
        max_receive_count=3,
    )
    try:
        assert queue.send("https://x.com/janedoe") is True
        first = _receive_until(queue, lambda message: message.receive_count == 1)
        assert first.profile_url == "https://x.com/janedoe"

        for expected_receive_count in (2, 3):
            queue.release_for_retry(first)
            first = _receive_until(queue, lambda message: message.receive_count == expected_receive_count)

        queue.release_for_retry(first)
        _wait_for(lambda: _receive_to_trigger_redrive(queue))
    finally:
        for queue_url in (queue.queue_url, queue.dlq_url):
            if queue_url:
                try:
                    client.delete_queue(QueueUrl=queue_url)
                except Exception:
                    pass


def test_localstack_fifo_run_scoped_deduplication_allows_an_immediate_refresh():
    if os.getenv("RUN_LOCALSTACK_TESTS") != "1":
        pytest.skip("set RUN_LOCALSTACK_TESTS=1 to run LocalStack integration tests")
    try:
        import boto3
    except Exception as exc:  # pragma: no cover - host SDK mismatch
        pytest.skip(f"boto3 is unavailable: {exc}")

    endpoint = os.getenv("SQS_ENDPOINT_URL", "http://localhost:4566")
    client = boto3.client(
        "sqs",
        endpoint_url=endpoint,
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
    )
    try:
        client.list_queues()
    except Exception as exc:  # pragma: no cover - depends on a local daemon
        pytest.skip(f"LocalStack SQS is unavailable at {endpoint}: {exc}")

    slug = f"refresh-{uuid.uuid4().hex[:12]}"
    queue = DurableProfileQueue.provision(
        client,
        queue_name=f"{slug}-profile-urls.fifo",
        company_slug=slug,
        visibility_timeout_seconds=60,
    )
    try:
        assert queue.send("https://x.com/janedoe") is True
        queue.begin_run()
        assert queue.send("https://x.com/janedoe") is True
        _wait_for(lambda: queue.depth() >= 2)
    finally:
        for queue_url in (queue.queue_url, queue.dlq_url):
            if queue_url:
                try:
                    client.delete_queue(QueueUrl=queue_url)
                except Exception:
                    pass


def test_localstack_retrying_profile_group_does_not_block_another_profile_group():
    if os.getenv("RUN_LOCALSTACK_TESTS") != "1":
        pytest.skip("set RUN_LOCALSTACK_TESTS=1 to run LocalStack integration tests")
    try:
        import boto3
    except Exception as exc:  # pragma: no cover - host SDK mismatch
        pytest.skip(f"boto3 is unavailable: {exc}")

    endpoint = os.getenv("SQS_ENDPOINT_URL", "http://localhost:4566")
    client = boto3.client(
        "sqs",
        endpoint_url=endpoint,
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
    )
    try:
        client.list_queues()
    except Exception as exc:  # pragma: no cover - depends on a local daemon
        pytest.skip(f"LocalStack SQS is unavailable at {endpoint}: {exc}")

    slug = f"profile-group-{uuid.uuid4().hex[:12]}"
    queue = DurableProfileQueue.provision(
        client,
        queue_name=f"{slug}-profile-urls.fifo",
        company_slug=slug,
        visibility_timeout_seconds=60,
    )
    try:
        assert queue.send("https://x.com/retrying") is True
        retrying = _receive_until(queue, lambda message: message.profile_url == "https://x.com/retrying")

        assert queue.send("https://x.com/healthy") is True
        healthy = _receive_until(queue, lambda message: message.profile_url == "https://x.com/healthy")

        queue.acknowledge(healthy)
        queue.release_for_retry(retrying)
    finally:
        for queue_url in (queue.queue_url, queue.dlq_url):
            if queue_url:
                try:
                    client.delete_queue(QueueUrl=queue_url)
                except Exception:
                    pass


def test_localstack_fast_fail_redrives_one_delivery_while_a_healthy_profile_continues():
    if os.getenv("RUN_LOCALSTACK_TESTS") != "1":
        pytest.skip("set RUN_LOCALSTACK_TESTS=1 to run LocalStack integration tests")
    try:
        import boto3
    except Exception as exc:  # pragma: no cover - host SDK mismatch
        pytest.skip(f"boto3 is unavailable: {exc}")

    endpoint = os.getenv("SQS_ENDPOINT_URL", "http://localhost:4566")
    client = boto3.client(
        "sqs",
        endpoint_url=endpoint,
        region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
        aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
        aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
    )
    try:
        client.list_queues()
    except Exception as exc:  # pragma: no cover - depends on a local daemon
        pytest.skip(f"LocalStack SQS is unavailable at {endpoint}: {exc}")

    slug = f"fast-fail-{uuid.uuid4().hex[:12]}"
    queue = DurableProfileQueue.provision(
        client,
        queue_name=f"{slug}-profile-urls.fifo",
        company_slug=slug,
        visibility_timeout_seconds=60,
        max_receive_count=1,
    )
    try:
        assert queue.send("https://x.com/broken") is True
        broken = _receive_until(queue, lambda message: message.profile_url == "https://x.com/broken")
        assert broken.receive_count == 1

        # The unrelated profile belongs to a distinct FIFO group, so it can
        # be handled before the failed profile is redriven.
        assert queue.send("https://x.com/healthy") is True
        healthy = _receive_until(queue, lambda message: message.profile_url == "https://x.com/healthy")
        queue.acknowledge(healthy)

        queue.release_for_retry(broken)
        _wait_for(lambda: _receive_to_trigger_redrive(queue))
        assert queue.dead_letter_depth() == 1
        assert queue.depth() == 0
    finally:
        for queue_url in (queue.queue_url, queue.dlq_url):
            if queue_url:
                try:
                    client.delete_queue(QueueUrl=queue_url)
                except Exception:
                    pass
