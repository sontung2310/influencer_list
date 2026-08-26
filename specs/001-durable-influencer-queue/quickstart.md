# Quickstart: Platform-Aware Queue and Storage Verification

## Prerequisites

- Python 3.11+ with project dependencies and Playwright Chromium installed.
- Docker running LocalStack with a persisted volume.
- Local MongoDB with the `influencer_discovery` database.
- An authenticated X browser session for a live smoke test.

Start the services:

```bash
docker volume create influencer-localstack
docker run --rm --name influencer-localstack -p 4566:4566 \
  -e SERVICES=sqs -e PERSISTENCE=1 \
  -v influencer-localstack:/var/lib/localstack \
  localstack/localstack:3

docker volume create influencer-mongo
docker run --rm --name influencer-mongo -p 27017:27017 \
  -v influencer-mongo:/data/db mongo:7
```

## Configure an X run

```text
MONGODB_URL=mongodb://localhost:27017/influencer_discovery
SQS_ENDPOINT_URL=http://localhost:4566
SQS_QUEUE_NAME=x-profile-jobs.fifo
COMPANY_ID=company_marketing_eye
COMPANY_SUMMARY="Marketing Eye's summarized bio"
ACCOUNT_ATTEMPT_TIMEOUT_SECONDS=30
SQS_VISIBILITY_TIMEOUT_SECONDS=180
SQS_RECEIVE_BATCH_SIZE=10
SQS_RECEIVE_WAIT_TIME_SECONDS=2
SQS_IDLE_POLL_SECONDS=5
SQS_MAX_RECEIVE_COUNT=1
PLAYWRIGHT_CONCURRENCY=1
X_WORKER_LOCK_PATH=/tmp/x-influencer-discovery.x-worker.lock
X_ACCESS_FAILURE_STREAK_LIMIT=3
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
ENABLE_SNOWBALL=false
```

Run a small discovery:

```bash
python -m x_influencer_discovery run \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --platform x \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --field Marketing \
  --related-terms "marketing strategy,marketing automation" \
  --limit 5
```

Run one foreground process. If interrupted, resume explicitly with `--resume`.
A normal run must refuse a non-empty platform queue rather than consuming
unfinished work implicitly.

## Verify the data model

1. Run `python -m pytest -q` for unit and fixture tests.
2. Start LocalStack and run the LocalStack integration tests.
3. Evaluate the same X account for two companies. Verify that the shared
   collection contains two records with different `company_id` values.
4. Evaluate one company on two platforms using adapter fixtures. Verify that
   `platform` is part of the identity and leaderboard filter.
5. Submit the same company-platform-account twice in one run. Verify one target
   record and one deduplicated job.
6. Verify that a handle change updates the current handle without creating a
   duplicate when the stable platform account ID is unchanged.
7. Verify that `profile` contains normalized fields, `platform_data` contains
   platform-specific fields, and no `account_key` or `last_evaluated_at` is
   persisted.

## Verify queue progress

1. Submit B, C, and D with independent FIFO groups.
2. Force B to time out or fail.
3. Confirm B is released immediately for retry/DLQ handling.
4. Confirm C and D are processed before B is retried.
5. Force several consecutive X failures and verify that the circuit breaker
   safely requeues untouched received messages before stopping.
6. Run a competing process and verify the X worker lock prevents it from
   opening a second browser or consuming work.

## Verify migration

1. Seed an existing per-company candidate collection and old company queue.
2. Run the migration in dry-run or validation mode.
3. Confirm target records map to the correct company, platform, and account ID.
4. Rerun the migration and verify target counts do not increase.
5. Confirm source collections and queues remain unchanged until validation
   succeeds.
6. Verify that a migration collision is reported rather than silently merged.

TikTok and Instagram queues are reserved by the contract but are not consumed
until their adapters are implemented.
