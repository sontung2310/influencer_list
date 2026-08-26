# Quickstart: Local Verification

## Prerequisites

- Python 3.11+ with project dependencies and Playwright Chromium installed.
- Docker running LocalStack with a persisted volume.
- Local MongoDB for the one current-state company collection.
- An authenticated X browser session for a live X smoke test.

Start the two local services:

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

## Configure one company run

Copy `.env.example` and set the durable inputs. `SQS_QUEUE_NAME` is optional;
when supplied it must equal `<company-slug>-profile-urls.fifo`.

```text
MONGODB_URL=mongodb://localhost:27017/influencer_discovery
COMPANY_SUMMARY="Marketing Eye's summarized bio"
SQS_ENDPOINT_URL=http://localhost:4566
AWS_ACCESS_KEY_ID=test
AWS_SECRET_ACCESS_KEY=test
AWS_DEFAULT_REGION=us-east-1
AWS_EC2_METADATA_DISABLED=true
SQS_QUEUE_NAME=marketing-eye-profile-urls.fifo
SQS_VISIBILITY_TIMEOUT_SECONDS=180
SQS_RECEIVE_BATCH_SIZE=10
SQS_RECEIVE_WAIT_TIME_SECONDS=2
SQS_IDLE_POLL_SECONDS=5
SQS_MAX_RECEIVE_COUNT=1
PLAYWRIGHT_CONCURRENCY=1
X_WORKER_LOCK_PATH=/tmp/x-influencer-discovery.x-worker.lock
X_FETCH_LOG_DIR=logs
X_ACCESS_FAILURE_STREAK_LIMIT=3
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
ENABLE_SNOWBALL=false
FOLLOWING_MAX_SCROLLS=8
EMBEDDING_ENABLED=true
```

Run a small discovery:

```bash
python -m x_influencer_discovery run \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --field Marketing \
  --related-terms "marketing strategy,marketing automation" \
  --limit 5
```

Run this as a single foreground process, without a surrounding `while true`
restart loop. Use `Ctrl-C` (or send `SIGTERM`) to stop safely; the CLI closes
its browser resources, releases the local X-worker lock, and exits with status
`130`. Resume unfinished queue work with the same command plus `--resume`.
A normal `run` refuses a non-empty company queue, so it cannot silently resume
the unfinished work.

## Verify in order

1. Run `python -m pytest -q` for the deterministic unit and fixture suite.
2. Start LocalStack, then run
   `RUN_LOCALSTACK_TESTS=1 python -m pytest -q -m localstack` to verify FIFO
   provisioning, immediate fast-fail redrive, and DLQ routing.
3. Submit the same fixture URL twice in one run; verify one queue send and one
   current Mongo candidate document. Begin a fresh run and verify that the same
   URL is not submitted to FIFO while its eligible record is less than 24 hours
   old. Set its saved update time older than 24 hours and verify it is submitted
   and produces one normal refresh of that same document.
4. Receive a URL, force its technical fast-fail release, and verify it is
   redriven to `<company-slug>-profile-urls-dlq.fifo` without another X fetch.
   A second profile-group message must remain processable.
5. Seed one legacy company-slug group message, then send a new profile-group
   message; verify that the consumer accepts and handles both. Start one run and
   attempt a second local run: the second must fail before starting Playwright
   or consuming a message.
6. Inspect a completed run's metrics: `remaining_depth` should reach zero and
   `dead_letter_depth` should expose isolated failures. During a run, retryable
   messages can remain temporarily invisible while the consumer keeps polling.
   `degraded_sources` records partial X/public/snowball failures.
7. Force a ten-message X-fetch technical-failure fixture batch. Confirm that
   only the first three messages reach X and follow the normal DLQ path; the
   other seven are sent back to the main queue before their original deliveries
   are acknowledged. Confirm no later batch is consumed and
   `logs/<company>-*-x-fetch-report.json` lists the three technical retry
   handles and seven `deferred_for_manual_resume` handles, alongside the
   source/freshness/evaluation funnel. Resume that work only by running the
   command with `--resume`.
8. Enable public discovery, then `--enable-snowball`, only after the base
   queue and current leaderboard are healthy. A Following scroll-budget hit is
   reported but does not persist crawl state.

The consumer uses a bounded two-second SQS long poll by default
(`SQS_RECEIVE_WAIT_TIME_SECONDS`, 0–20) and then waits five seconds by default
(`SQS_IDLE_POLL_SECONDS`, 1–60) whenever SQS reports temporarily invisible
retry work. This prevents a transient short-poll miss from prematurely ending a
run. The eligible-candidate refresh interval defaults to 24 hours and is
configured in the application; it is intentionally not included in the example
environment file. Semantic embeddings are required for this durable workflow;
keep `EMBEDDING_ENABLED=true`.
