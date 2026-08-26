"""Canonical profile URL and durable FIFO message primitives.

The queue consumer/producer adapter is added in the durable-work phase.  These
small value objects deliberately keep the SQS body limited to one normalized
profile URL, as required by the queue contract.
"""

from __future__ import annotations

import json
import re
import hashlib
import os
import uuid
from dataclasses import dataclass
from typing import Any
from urllib.parse import urlparse

_PROFILE_HOSTS = {"x.com", "www.x.com", "twitter.com", "www.twitter.com"}
_HANDLE = re.compile(r"^[A-Za-z0-9_]{1,15}$")


def normalize_profile_url(value: str) -> str:
    """Return the canonical X URL for a valid profile URL or handle.

    Status, search, intent, and other non-profile paths are intentionally
    rejected rather than silently converted into work items.
    """
    raw = value.strip()
    if not raw:
        raise ValueError("profile URL must not be empty")
    parsed = urlparse(raw if "://" in raw else f"https://{raw}")
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in _PROFILE_HOSTS:
        raise ValueError(f"not an X profile URL: {value!r}")
    parts = [part for part in parsed.path.split("/") if part]
    if len(parts) != 1 or parsed.query or parsed.fragment or not _HANDLE.fullmatch(parts[0]):
        raise ValueError(f"not an X profile URL: {value!r}")
    return f"https://x.com/{parts[0].lower()}"


@dataclass(frozen=True)
class QueueMessage:
    """The complete, URL-only queue contract payload."""

    profile_url: str

    @classmethod
    def from_url(cls, value: str) -> "QueueMessage":
        return cls(profile_url=normalize_profile_url(value))

    def body(self) -> str:
        return json.dumps({"profile_url": self.profile_url}, separators=(",", ":"))

    @classmethod
    def from_body(cls, value: str) -> "QueueMessage":
        try:
            parsed = json.loads(value)
        except (TypeError, json.JSONDecodeError) as exc:
            raise ValueError("queue message body is not valid JSON") from exc
        if not isinstance(parsed, dict) or set(parsed) != {"profile_url"}:
            raise ValueError("queue message body must contain only profile_url")
        return cls.from_url(str(parsed["profile_url"]))


@dataclass(frozen=True)
class ReceivedProfileMessage:
    """Transient SQS delivery metadata; it is never stored with a candidate."""

    profile_url: str | None
    receipt_handle: str
    message_id: str
    receive_count: int
    parse_error: str | None = None


class DurableProfileQueue:
    """SQS FIFO adapter for URL-only profile work.

    The boto3 dependency is imported only for production construction, keeping
    contract tests independent of AWS/LocalStack installation details.
    """

    def __init__(
        self,
        client: Any,
        *,
        queue_url: str,
        company_slug: str,
        dlq_url: str | None = None,
        receive_batch_size: int = 10,
        receive_wait_time_seconds: int = 2,
        visibility_timeout_seconds: int = 180,
    ):
        self.client = client
        self.queue_url = queue_url
        self.company_slug = company_slug
        self.dlq_url = dlq_url
        self.receive_batch_size = min(10, max(1, receive_batch_size))
        self.receive_wait_time_seconds = min(20, max(0, receive_wait_time_seconds))
        self.visibility_timeout_seconds = visibility_timeout_seconds
        self._seen_urls: set[str] = set()
        self._appearance_counts: dict[str, int] = {}
        self._run_id = uuid.uuid4().hex

    @staticmethod
    def company_slug(company_name: str) -> str:
        slug = re.sub(r"[^a-z0-9]+", "-", company_name.casefold()).strip("-")
        if not slug:
            raise ValueError("company name must contain letters or digits")
        return slug

    @staticmethod
    def profile_group_id(value: str) -> str:
        """Return the stable FIFO group for one normalized profile URL."""
        profile_url = normalize_profile_url(value)
        return f"profile-{hashlib.sha256(profile_url.encode('utf-8')).hexdigest()}"

    @classmethod
    def from_settings(cls, settings: Any, company_name: str, *, client: Any | None = None) -> "DurableProfileQueue":
        slug = cls.company_slug(company_name)
        if client is None:
            try:
                import boto3
                client = boto3.client(
                    "sqs",
                    endpoint_url=settings.sqs_endpoint_url,
                    region_name=os.getenv("AWS_DEFAULT_REGION", "us-east-1"),
                    aws_access_key_id=os.getenv("AWS_ACCESS_KEY_ID", "test"),
                    aws_secret_access_key=os.getenv("AWS_SECRET_ACCESS_KEY", "test"),
                )
            except Exception as exc:  # pragma: no cover - environment-specific SDK setup
                raise RuntimeError("Unable to initialize the SQS client; install a compatible boto3/SSL stack") from exc
        expected_name = f"{slug}-profile-urls.fifo"
        name = settings.sqs_queue_name or expected_name
        if name != expected_name:
            raise ValueError(f"SQS_QUEUE_NAME must be the company-scoped queue {expected_name}")
        return cls.provision(
            client,
            queue_name=name,
            company_slug=slug,
            receive_batch_size=settings.sqs_receive_batch_size,
            receive_wait_time_seconds=settings.sqs_receive_wait_time_seconds,
            visibility_timeout_seconds=settings.sqs_visibility_timeout_seconds,
            max_receive_count=getattr(settings, "sqs_max_receive_count", 3),
        )

    @classmethod
    def provision(
        cls,
        client: Any,
        *,
        queue_name: str,
        company_slug: str,
        receive_batch_size: int = 10,
        receive_wait_time_seconds: int = 2,
        visibility_timeout_seconds: int = 180,
        max_receive_count: int = 1,
    ) -> "DurableProfileQueue":
        """Create or reuse FIFO work and DLQ queues with redrive configured."""
        if not queue_name.endswith(".fifo"):
            raise ValueError("SQS profile queue names must end in .fifo")
        dlq_name = f"{queue_name[:-5]}-dlq.fifo"
        dlq_url = cls._queue_url(client, dlq_name, {"FifoQueue": "true"})
        attrs = client.get_queue_attributes(QueueUrl=dlq_url, AttributeNames=["QueueArn"])["Attributes"]
        queue_url = cls._queue_url(
            client,
            queue_name,
            {
                "FifoQueue": "true",
                "VisibilityTimeout": str(visibility_timeout_seconds),
                "RedrivePolicy": json.dumps({"deadLetterTargetArn": attrs["QueueArn"], "maxReceiveCount": str(max_receive_count)}),
            },
        )
        return cls(
            client,
            queue_url=queue_url,
            company_slug=company_slug,
            dlq_url=dlq_url,
            receive_batch_size=receive_batch_size,
            receive_wait_time_seconds=receive_wait_time_seconds,
            visibility_timeout_seconds=visibility_timeout_seconds,
        )

    @staticmethod
    def _queue_url(client: Any, name: str, attributes: dict[str, str]) -> str:
        try:
            queue_url = client.get_queue_url(QueueName=name)["QueueUrl"]
        except Exception as exc:
            code = getattr(exc, "response", {}).get("Error", {}).get("Code")
            if code and code != "AWS.SimpleQueueService.NonExistentQueue":
                raise
            return client.create_queue(QueueName=name, Attributes=attributes)["QueueUrl"]
        mutable = {key: value for key, value in attributes.items() if key != "FifoQueue"}
        if mutable and hasattr(client, "set_queue_attributes"):
            client.set_queue_attributes(QueueUrl=queue_url, Attributes=mutable)
        return queue_url

    def send(self, value: str) -> bool:
        """Send a direct-discovery URL and count its appearance for scoring."""
        return self._send(value, count_appearance=True)

    def send_snowball(self, value: str) -> bool:
        """Send relationship work without turning parent provenance into score input."""
        return self._send(value, count_appearance=False)

    def begin_run(self) -> None:
        """Reset run-local producer state before a fresh discovery run."""
        self._seen_urls.clear()
        self._appearance_counts.clear()
        self._run_id = uuid.uuid4().hex

    def _send(self, value: str, *, count_appearance: bool) -> bool:
        message = QueueMessage.from_url(value)
        url = message.profile_url
        if url in self._seen_urls:
            if count_appearance:
                self._appearance_counts[url] = self._appearance_counts.get(url, 0) + 1
            return False
        self._seen_urls.add(url)
        try:
            self.client.send_message(
                QueueUrl=self.queue_url,
                MessageBody=message.body(),
                MessageGroupId=self.profile_group_id(url),
                MessageDeduplicationId=hashlib.sha256(
                    f"{self._run_id}:{url}".encode("utf-8")
                ).hexdigest(),
            )
        except Exception:
            self._seen_urls.discard(url)
            raise
        self._appearance_counts[url] = self._appearance_counts.get(url, 0) + int(count_appearance)
        return True

    def appearance_count(self, value: str) -> int:
        return self._appearance_counts.get(normalize_profile_url(value), 0)

    def receive(self) -> list[ReceivedProfileMessage]:
        response = self.client.receive_message(
            QueueUrl=self.queue_url,
            MaxNumberOfMessages=self.receive_batch_size,
            WaitTimeSeconds=self.receive_wait_time_seconds,
            VisibilityTimeout=self.visibility_timeout_seconds,
            AttributeNames=["ApproximateReceiveCount", "MessageGroupId"],
        )
        output = []
        for raw in response.get("Messages", []):
            try:
                profile_url = QueueMessage.from_body(raw.get("Body", "")).profile_url
                message_group_id = raw.get("Attributes", {}).get("MessageGroupId")
                if message_group_id not in {
                    None,
                    self.company_slug,  # Legacy messages sent before profile grouping.
                    self.profile_group_id(profile_url),
                }:
                    raise ValueError("queue message group does not match the company")
                parse_error = None
            except ValueError as exc:
                profile_url = None
                parse_error = str(exc)
            output.append(ReceivedProfileMessage(
                profile_url,
                raw["ReceiptHandle"],
                raw.get("MessageId", ""),
                int(raw.get("Attributes", {}).get("ApproximateReceiveCount", 1)),
                parse_error,
            ))
        return output

    def acknowledge(self, message: ReceivedProfileMessage) -> None:
        self.client.delete_message(QueueUrl=self.queue_url, ReceiptHandle=message.receipt_handle)

    def extend_visibility(self, message: ReceivedProfileMessage) -> None:
        """Keep a long-running sequential browser task invisible to other workers."""
        self.client.change_message_visibility(
            QueueUrl=self.queue_url,
            ReceiptHandle=message.receipt_handle,
            VisibilityTimeout=self.visibility_timeout_seconds,
        )

    def release_for_retry(self, message: ReceivedProfileMessage) -> None:
        """Release a known technical failure for immediate DLQ redrive.

        The message is intentionally not acknowledged. With the fast-fail
        receive limit of one, its next SQS delivery is redriven to the DLQ;
        the consumer skips any over-limit delivery rather than fetching X
        again. Releasing it avoids retaining the 180-second crash lease.
        """
        self.client.change_message_visibility(
            QueueUrl=self.queue_url,
            ReceiptHandle=message.receipt_handle,
            VisibilityTimeout=0,
        )

    def defer_for_manual_resume(self, message: ReceivedProfileMessage) -> bool:
        """Put untouched received work back before acknowledging this delivery.

        This deliberately bypasses run-local producer de-duplication: it is a
        handoff of an already received URL, not a new discovery source.  The
        fresh FIFO de-duplication ID prevents SQS from suppressing the
        replacement.  Sending first means an interruption cannot lose the
        URL; if acknowledgement fails, the original may later redrive but the
        replacement remains available and the normal idempotent consumer makes
        that duplicate safe.
        """
        if not message.profile_url:
            raise ValueError("cannot defer a queue message without a profile URL")
        replacement = QueueMessage.from_url(message.profile_url)
        self.client.send_message(
            QueueUrl=self.queue_url,
            MessageBody=replacement.body(),
            MessageGroupId=self.profile_group_id(replacement.profile_url),
            MessageDeduplicationId=hashlib.sha256(
                f"{self._run_id}:deferred:{message.message_id}:{uuid.uuid4().hex}:{replacement.profile_url}".encode("utf-8")
            ).hexdigest(),
        )
        self.acknowledge(message)
        return True

    def depth(self) -> int:
        response = self.client.get_queue_attributes(
            QueueUrl=self.queue_url,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )
        attrs = response.get("Attributes", {})
        return int(attrs.get("ApproximateNumberOfMessages", 0)) + int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0))

    def dead_letter_depth(self) -> int:
        if not self.dlq_url:
            return 0
        response = self.client.get_queue_attributes(
            QueueUrl=self.dlq_url,
            AttributeNames=["ApproximateNumberOfMessages", "ApproximateNumberOfMessagesNotVisible"],
        )
        attrs = response.get("Attributes", {})
        return int(attrs.get("ApproximateNumberOfMessages", 0)) + int(attrs.get("ApproximateNumberOfMessagesNotVisible", 0))
