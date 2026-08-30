# CLI and Configuration Contract

## Required Inputs

```text
--company-id <stable-id>
--company-name <display-name>
--company-domain <domain>
--company-summary <summary>
--platform x
--related-terms <term[,term...]>
```

`company_id` is the immutable identity used in MongoDB and queue messages.
`company_name` is a display value and may change. The initial supported
platform is `x`; `instagram` and `tiktok` are reserved for later adapters.

## Optional Thresholds and Controls

```text
--minimum-followers 10000
--minimum-relevance-score 0.20
--good-hybrid-relevance-threshold 0.45
--account-attempt-timeout-seconds 30
--enable-snowball
--resume
```

Snowball defaults to disabled. X browser concurrency remains fixed at one.
The account-attempt timeout applies to profile, recent-content, and
relationship retrieval stages and releases failed work without an in-process
retry wait.

## Environment Configuration

```text
MONGODB_URL=mongodb://localhost:27017/influencer_discovery
DATABASE_HOST=<dashboard-mongo-host>
DATABASE_NAME=<dashboard-database>
DATABASE_USERNAME=<dashboard-mongo-user>
DATABASE_PASSWORD=<dashboard-mongo-password>
LEADERBOARD_MAX_AGE_DAYS=30
SQS_ENDPOINT_URL=http://localhost:4566
SQS_QUEUE_NAME=x-profile-jobs.fifo
SQS_VISIBILITY_TIMEOUT_SECONDS=180
SQS_RECEIVE_BATCH_SIZE=10
SQS_RECEIVE_WAIT_TIME_SECONDS=2
SQS_IDLE_POLL_SECONDS=5
SQS_MAX_RECEIVE_COUNT=1
ACCOUNT_ATTEMPT_TIMEOUT_SECONDS=30
PLAYWRIGHT_CONCURRENCY=1
X_WORKER_LOCK_PATH=/tmp/x-influencer-discovery.x-worker.lock
X_FETCH_LOG_DIR=logs
X_ACCESS_FAILURE_STREAK_LIMIT=3
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
ENABLE_SNOWBALL=false
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
COMPANY_SUMMARY=<summary>
```

`SQS_QUEUE_NAME` must match the selected platform queue. Queue provisioning is
per platform, not per company. Existing company queue names are accepted only
by the migration or compatibility path.

`run --resume` consumes pending work from the selected platform queue without
starting new discovery sources. A normal run refuses a non-empty queue unless
the operator explicitly requests resume. No automatic process restart is
permitted.

The `export` command requires `--company-domain`, selects only candidates
updated within `LEADERBOARD_MAX_AGE_DAYS`, and publishes the mapped X rows to
the dashboard MongoDB document for that domain. `--dry-run` validates the
payload without replacing the dashboard array.

## Migration Command Contract

The migration workflow MUST accept a source company collection or source queue
mapping and a target platform. It MUST report:

```text
source records
target inserted
target updated
target identity collisions
source messages inspected
target messages sent
source messages acknowledged
validation status
```

Source data and messages remain recoverable until validation succeeds.
