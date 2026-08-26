"""Print current SQS work and DLQ counts for one company."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

# Allow ``python scripts/queue_status.py`` from the repository root without
# requiring the package to be installed into the virtual environment.
PROJECT_ROOT = Path(__file__).resolve().parents[1]
if str(PROJECT_ROOT) not in sys.path:
    sys.path.insert(0, str(PROJECT_ROOT))

from x_influencer_discovery.config import load_settings
from x_influencer_discovery.queueing import DurableProfileQueue


def _counts(queue: DurableProfileQueue, queue_url: str) -> tuple[int, int]:
    attributes = queue.client.get_queue_attributes(
        QueueUrl=queue_url,
        AttributeNames=[
            "ApproximateNumberOfMessages",
            "ApproximateNumberOfMessagesNotVisible",
        ],
    )["Attributes"]
    visible = int(attributes.get("ApproximateNumberOfMessages", 0))
    in_flight = int(attributes.get("ApproximateNumberOfMessagesNotVisible", 0))
    return visible, in_flight


def main() -> None:
    parser = argparse.ArgumentParser(description="Show LocalStack SQS queue counts for a company.")
    parser.add_argument("--company-name", required=True, help="Company name used to derive the queue name.")
    parser.add_argument("--env-file", help="Optional path to a dotenv file.")
    args = parser.parse_args()

    queue = DurableProfileQueue.from_settings(load_settings(args.env_file), args.company_name)
    main_visible, main_in_flight = _counts(queue, queue.queue_url)
    dlq_visible, dlq_in_flight = _counts(queue, queue.dlq_url)

    print(f"Company: {args.company_name}")
    print(f"Main queue: visible={main_visible} in_flight={main_in_flight} total={main_visible + main_in_flight}")
    print(f"DLQ:        visible={dlq_visible} in_flight={dlq_in_flight} total={dlq_visible + dlq_in_flight}")


if __name__ == "__main__":
    main()
