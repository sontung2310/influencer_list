# CLI and Configuration Contract

## Required inputs

```text
--company-name <name>
--company-domain <domain>
--company-summary <summary>
--related-terms <term[,term...]>
```

`--company-summary` is used only for local semantic similarity. `--related-terms`
is used for X discovery and deterministic lexical overlap.

## Optional thresholds and controls

```text
--minimum-followers 10000
--minimum-relevance-score 0.20
--good-hybrid-relevance-threshold 0.45
--enable-snowball
```

Snowball defaults to disabled. Browser concurrency is fixed at one.

## Environment configuration

```text
SQS_ENDPOINT_URL=http://localhost:4566
SQS_QUEUE_NAME=<company-slug>-profile-urls.fifo
SQS_VISIBILITY_TIMEOUT_SECONDS=180
SQS_RECEIVE_BATCH_SIZE=10
SQS_RECEIVE_WAIT_TIME_SECONDS=2
SQS_IDLE_POLL_SECONDS=5
SQS_MAX_RECEIVE_COUNT=1
PLAYWRIGHT_CONCURRENCY=1
X_FETCH_LOG_DIR=logs
X_ACCESS_FAILURE_STREAK_LIMIT=3
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
ENABLE_SNOWBALL=false
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
COMPANY_SUMMARY=<summary>
```

Existing X session, MongoDB, local classifier, embedding, and article-filter
settings continue to apply. `EMBEDDING_ENABLED` must remain `true` for a
durable run so semantic relevance is not silently omitted. `X_FETCH_LOG_DIR`
defaults to `logs`; every run writes one URL/error report there, including a
controlled X-access stop. `X_ACCESS_FAILURE_STREAK_LIMIT` defaults to `3` and
must not exceed `SQS_RECEIVE_BATCH_SIZE`.

`run --resume` drains pending company queue work without producing discovery
sources. A normal `run` refuses a non-empty company queue and tells the
operator to use `--resume`; no process restarts it automatically.
