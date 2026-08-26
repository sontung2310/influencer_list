# X Influencer Discovery

This project discovers X profiles for one company, evaluates each profile
independently, and stores a current company leaderboard. It uses a durable
LocalStack SQS FIFO queue so interrupted browser work can resume safely.

```text
X Latest + public articles
          │ normalized profile URL only
          ▼
per-profile FIFO groups ──► one locked sequential X worker ──► current Mongo leaderboard
              │                                                  (one document/profile)
              └── independent retries / DLQ
```

The queue body contains only `{"profile_url":"https://x.com/<handle>"}`.
Mongo stores current profile fields, up to five recent posts, the latest score,
and update time—never queue history, article evidence, or snowball parents.
Duplicate sends collapse within a run; a transient producer-only run ID lets a
later run resubmit the same URL immediately. Before a discovery source submits
a URL, a stored eligible candidate updated in the previous 24 hours is skipped;
an older candidate is submitted and refreshed. Messages already in the queue
are processed normally. Ineligible profiles are not retained and are evaluated
when rediscovered.

## Setup

Install Python dependencies and Chromium:

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env
```

Start local services. The named volumes preserve data across container restarts.

```bash
docker volume create influencer-localstack
docker run --name influencer-localstack -p 4566:4566 \
  -e SERVICES=sqs -e PERSISTENCE=1 \
  -v influencer-localstack:/var/lib/localstack \
  localstack/localstack:3

docker volume create influencer-mongo
docker run --rm --name influencer-mongo -p 27017:27017 \
  -v influencer-mongo:/data/db mongo:7
```

Set the required values in `.env`. LocalStack accepts the included dummy AWS
credentials; `MONGODB_URL`, `COMPANY_SUMMARY`, and the company CLI inputs are
required for a durable run.

```dotenv
MONGODB_URL=mongodb://localhost:27017/influencer_discovery
SQS_ENDPOINT_URL=http://localhost:4566
AWS_ACCESS_KEY_ID=test
AWS_SECRET_ACCESS_KEY=test
AWS_DEFAULT_REGION=us-east-1
AWS_EC2_METADATA_DISABLED=true
COMPANY_SUMMARY="A concise description of the company and its work"
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
ENABLE_SNOWBALL=false
FOLLOWING_MAX_SCROLLS=8
PLAYWRIGHT_CONCURRENCY=1
SQS_RECEIVE_WAIT_TIME_SECONDS=2
SQS_IDLE_POLL_SECONDS=5
X_WORKER_LOCK_PATH=/tmp/x-influencer-discovery.x-worker.lock
X_FETCH_LOG_DIR=logs
X_ACCESS_FAILURE_STREAK_LIMIT=3
```

The queue is created automatically as
`<company-slug>-profile-urls.fifo` with a matching `-dlq.fifo` queue. If you
set `SQS_QUEUE_NAME`, it must match that exact company-scoped name.

Each message has a deterministic FIFO group derived from its profile URL. If
one URL is retrying, other URLs can still be received. The body stays URL-only.
Before any X browser action, the command acquires the host-global lock at
`X_WORKER_LOCK_PATH`; a second local `run` command exits safely instead of
opening a concurrent X session.

For the persistence rollout check, stop and restart the same container after
submitting a test message:

```bash
docker restart influencer-localstack
```

## Run discovery

Supply a company identity, required semantic summary, and explicit related
terms. The terms are not inferred with an LLM.

```bash
python -m x_influencer_discovery run \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --field "Marketing" \
  --related-terms "marketing strategy,marketing automation,digital marketing" \
  --limit 10 \
  --output data/influencers/marketing_x_influencers.json
```

`--query`/`--n` remain aliases for `--field`/`--limit`. Use
`--enable-snowball` only after the base queue and leaderboard look healthy.
Snowball submits relevant mentions, quote targets, and Following URLs back to
the same queue; it never adds a parent/source score bonus.

If a durable run is interrupted after discovery has submitted messages, resume
that same queue without creating a second set of source messages:

```bash
python -m x_influencer_discovery run \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --field "Marketing" \
  --related-terms "marketing strategy,marketing automation" \
  --limit 5 \
  --resume \
  --output data/influencers/test_x_influencers.json
```

A normal `run` now refuses a non-empty company queue and tells you to use
`--resume`; it will not quietly consume unfinished work from a prior run.

Run discovery as one foreground command. `Ctrl-C` and `SIGTERM` stop it
gracefully: Playwright closes, the local X-worker lock is released, and any
received but unacknowledged message is left for SQS retry. The command exits
with status `130` and logs the matching `--resume` instruction. Do not wrap it
in a `while true` restart loop; that loop can immediately create a second
worker while an operator is trying to stop or resume the first one.

To refresh a JSON file from MongoDB's current company leaderboard without
starting discovery or consuming queue work:

```bash
python -m x_influencer_discovery export \
  --company-name "Marketing Eye" \
  --limit 5 \
  --output data/influencers/test_x_influencers.json
```

## What the run reports

The JSON output includes the current leaderboard plus operational metrics:

- `sources`: accepted URLs from X and public discovery.
- `degraded_sources`: a failed X term, public lane/filter, or snowball pass.
- `queue.submitted`: successful source-to-SQS sends. In a fresh discovery run,
  it equals the sum of `sources.x_post` and `sources.public`.
- `queue.received`: SQS delivery attempts. Under the fast-fail policy, a
  technical message is immediately released for redrive after its first
  delivery. The remaining queue fields report acknowledgements, technical
  failures, remaining work, and DLQ depth.
- `eligibility` and `leaderboard`: business outcomes and current-state writes.
- `snowball`: submitted URLs and whether Following scrolling hit its safety
  budget.

Technical browser and timeline work has two X attempts in one SQS delivery,
with one five-second delay. Any technical browser, parser, classifier,
embedding, queue, or persistence failure is then immediately released for SQS
redrive. With `SQS_MAX_RECEIVE_COUNT=1`, SQS moves it to the per-company DLQ
without another X fetch. Successful business rejections are acknowledged and
remove a stale current leaderboard record if one exists. A run keeps polling
while queue depth is non-zero but messages are temporarily invisible or pending
redrive.

If three consecutive first-delivery X profile/timeline retrievals fail in one
received batch, those three follow the normal fast-fail/DLQ handling and the
run stops before another receive. Before stopping, each later untouched
received URL is sent back to the main queue, then its old delivery is
acknowledged. This is an X-access circuit breaker, not a claim that an IP ban
is certain. A successful X fetch resets the streak. If the safe handoff cannot
complete, the batch continues instead of risking loss. Every run writes
`logs/<company>-*-x-fetch-report.json`. It records a handle-only funnel:
unique X/public discovery counts and overlap, fresh skips, business rejections,
low-relevance and eligible scores, plus technical retry reasons. URLs deferred
for a manual `--resume` are recorded as `deferred_for_manual_resume` retries.
Its timestamps use `Australia/Sydney` time (GMT+10 AEST or GMT+11 AEDT).

Console logs are deliberately a concise run diary: each X/public keyword start
and unique-handle result, one discovery/queue-submission summary, bounded batch
start/end blocks, and each handle's fetch, classification, evaluation, score,
persistence, rejection, or technical-release state. Classification and semantic
matching remain batch operations even though their outcome is logged per handle.

Durable discovery requires `EMBEDDING_ENABLED=true`, so every evaluated
candidate uses the specified hybrid lexical-and-semantic relevance contract.

## Verify

Run the regular offline suite:

```bash
python -m pytest -q
```

With LocalStack running, exercise FIFO provisioning, visibility retry, and DLQ
redrive:

```bash
RUN_LOCALSTACK_TESTS=1 python -m pytest -q -m localstack
```

To permanently clear one company's main queue and DLQ, inspect it first with
`python scripts/queue_status.py --company-name "Marketing Eye"`, then run:

```bash
python scripts/purge_company_queues.py --company-name "Marketing Eye" --yes
```

SQS purge is destructive and its approximate message counts can take up to 60
seconds to update.

For a live X smoke test, use a small term list and an authenticated
`X_browser_session`, then inspect the output metrics. Confirm that the queue
depth returns to zero (or that expected technical failures appear in the DLQ)
and that Mongo contains only the company’s `<slug>_candidates` collection.
