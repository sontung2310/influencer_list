# Implementation Plan: Platform-Aware Influencer Discovery

**Branch**: `001-durable-influencer-queue` | **Date**: 2026-08-26 | **Spec**: [spec.md](spec.md)

## Summary

Replace company-specific candidate collections and company-scoped URL-only
queues with one shared MongoDB candidate collection and one durable FIFO queue
per platform. Each permanent record represents one
`company_id + platform + account_id` relationship, so the same social account
can be evaluated independently for multiple companies. Each queue message
contains company, platform, and account context. X is implemented first;
TikTok and Instagram receive platform-neutral contracts and adapter boundaries
but are outside this implementation.

The X queue uses independent per-account FIFO groups and job-scoped
deduplication. The consumer keeps one sequential authenticated X browser
worker, but every account attempt has a configurable timeout. Failed work is
released immediately for retry or DLQ handling; the worker never waits through
an in-process retry before continuing with other available account groups. A
platform-specific access circuit breaker remains for repeated shared failures.

The rollout includes a repeatable, non-destructive migration from existing
per-company candidate collections and queues. Old sources remain recoverable
until target records, queue handoffs, and sampled payloads are validated.

## Technical Context

**Language/Version**: Python 3.11+

**Primary Dependencies**: Playwright, pymongo, sentence-transformers MiniLM,
existing local name classifier, DDGS, boto3-compatible SQS client

**Storage**: One MongoDB collection, `influencer_candidates`, for all companies
and platforms; LocalStack SQS FIFO work queue and DLQ per platform

**Testing**: pytest with fake SQS/Mongo clients, saved X-like HTML fixtures,
platform-account fixtures, migration fixtures, and LocalStack integration tests
where practical

**Target Platform**: Local macOS development with Docker/LocalStack, MongoDB,
and an authenticated Playwright X browser session

**Project Type**: Python CLI pipeline

**Performance Goals**: No queue-wide retry blocking; failed account attempts
release within the configured timeout; unrelated FIFO groups continue before a
failed account is retried; exactly one active X browser worker; one batched
classifier call per received valid-profile batch; no ordinary-stop loss of
received work

**Constraints**: One shared collection; one FIFO queue per platform; queue
messages contain account context but not full profile payloads; deterministic
independent FIFO groups; bounded per-account attempts; one X browser worker;
company-specific evaluation and freshness; no permanent evidence, queue job,
eligibility history, or score history; X is the only adapter implemented now

**Scale/Scope**: Multiple companies may share the X queue and collection;
receive up to ten messages; one sequential X browser worker; roughly 20 topic
terms plus public discovery and optional snowball; TikTok and Instagram
contracts are defined but adapters are deferred

## Constitution Check

*GATE: Must pass before Phase 0 research. Re-check after Phase 1 design.*

| Gate | Status | Plan response |
| --- | --- | --- |
| Independent relevance | Pass | Preserve deterministic lexical overlap and local semantic similarity; score each company-platform-account relationship independently. |
| Durable, non-blocking queue work | Pass | Use one queue per platform, independent account/job groups, job-scoped deduplication, bounded attempts, immediate release, retry/DLQ, and no synchronous retry wait. |
| Platform session safety | Pass | Keep one locked sequential X browser worker; bound each browser retrieval attempt and continue with other queue groups after release. |
| Shared minimal candidate data | Pass | Use one shared collection, compound relationship identity, common profile fields, platform payload, company evaluation, and one `updated_at`; no extra history collections. |
| Migration safety | Pass | Preserve source collections and queues until repeatable target validation succeeds; make upserts idempotent and collisions visible. |
| Testable boundaries | Pass | Test storage identity, queue grouping, retry progress, timeout release, adapters, migration, parser fixtures, and lock contention independently. |

**Post-design re-check**: Pass. The data model, queue contract, CLI contract,
and migration boundary preserve company-specific evaluation without allowing a
single retrying account or platform to block unrelated work.

## Project Structure

```text
specs/001-durable-influencer-queue/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── cli.md
│   └── queue-message.md
├── checklists/requirements.md
└── tasks.md

x_influencer_discovery/
├── __main__.py                 # CLI, company/platform inputs, export
├── config.py                   # queue, thresholds, timeout, platform settings
├── models.py                   # AccountRef, platform-neutral profile/evaluation data
├── platforms.py                # adapter contract and X adapter registry boundary
├── pipeline.py                 # queue orchestration and company evaluation
├── discovery.py                # public-search discovery
├── x_post_search.py            # X Latest discovery
├── x_people_search.py          # X profile search helpers
├── browser.py                  # locked X browser operations
├── x_profile_posts.py          # X posts and relationship helpers
├── extractors.py               # X profile and relationship parsing
├── queueing.py                 # per-platform SQS producer/consumer abstraction
├── storage.py                  # shared CandidateStore and freshness/leaderboard queries
├── migration.py                # non-destructive legacy collection/queue migration
├── relevance.py                # independent relevance logic
├── scoring.py                  # company-specific final score
└── local_classifier.py

tests/
├── test_candidate_storage.py
├── test_queueing.py
├── test_queueing_integration.py
├── test_migration.py
├── test_platform_contract.py
├── test_relevance.py
├── test_pipeline.py
└── existing parser/scoring tests
```

**Structure Decision**: Extend the existing single Python package. Add a
platform adapter boundary and a migration module, and refactor the existing X
fetchers behind those boundaries. Keep discovery, browser, classifier,
embedding, parser, scoring, and queue components independently testable.

## Implementation Phases

### Phase 0 — Finalize shared contracts and configuration

1. Add stable `company_id` and active `platform` inputs while retaining
   `company_name` as a display value.
2. Define `AccountRef` with `account_id`, `handle`, and canonical
   `profile_url`; use a canonical URL as the temporary identity fallback when
   no native platform ID is available.
3. Define the platform adapter boundary for normalize, fetch, extract, and
   recent-content operations. Register X as the only active adapter; reserve
   TikTok and Instagram names without implementing their fetchers.
4. Add a configurable account-attempt timeout and document that it applies to
   profile, recent-content, and relationship retrieval. Keep one X browser
   worker and the exclusive local lock.
5. Preserve the existing independent relevance and scoring design.

### Phase 1 — Shared MongoDB candidate collection

1. Replace `CompanyCandidateStore` with a shared `CandidateStore` that opens
   `influencer_candidates` rather than deriving a collection from the company
   name.
2. Create the unique compound index on
   `company_id + platform + account.account_id`, the company/platform score
   index, and the freshness index.
3. Upsert one relationship document with common `profile` fields,
   `platform_data`, company-specific `evaluation`, and `updated_at`. Do not
   persist `account_key` or `last_evaluated_at`.
4. Require company and platform context for `upsert`, `delete`, `is_fresh`, and
   `leaderboard`. A rejection for one company MUST not delete another company's
   relationship record.
5. Add tests for same account across two companies, same company across two
   platforms, idempotent refresh, handle changes with stable IDs, URL fallback,
   freshness, deletion, and leaderboard filtering.

### Phase 2 — Per-platform queues with non-blocking retry behavior

1. Refactor `QueueMessage` from URL-only to the platform queue contract:
   `company_id`, `platform`, and account reference.
2. Refactor queue construction from company-derived names to platform-derived
   names. Provision one queue and DLQ per platform; begin with
   `x-profile-jobs.fifo` and its DLQ.
3. Replace URL-only `_seen_urls`, appearance counts, and delivery grouping with
   complete job identities. The same account for two companies MUST not be
   collapsed.
4. Generate independent FIFO groups from platform/account identity and
   deduplication IDs from transient run ID plus complete job identity. Never
   use one group for the whole queue.
5. Add bounded attempt handling. On timeout or technical failure, release the
   delivery immediately for retry/DLQ processing and continue the current
   batch or next available group. Do not synchronously wait for the retry.
6. Preserve the X-access circuit breaker only for the configured consecutive
   failure threshold. Requeue untouched received jobs before stopping and save
   a report; one isolated account failure MUST continue normally.
7. Test B timeout/failure followed by C and D progress, same account for two
   companies, duplicate delivery, receive limits, DLQ, circuit-breaker handoff,
   and worker-lock contention.

### Phase 3 — Pipeline and X adapter integration

1. Pass company and platform context from each queue message into fetching,
   classification, relevance, evaluation, persistence, metrics, and reporting.
2. Adapt current X profile extraction and recent-post results into the common
   profile and platform-data shape without changing X parsing behavior.
3. Keep browser work sequential, but apply the attempt timeout to profile,
   timeline, and relationship fetches. Ensure a failed attempt cannot trigger
   an in-process retry loop that holds later jobs.
4. Batch only valid fetched profiles for name classification and embeddings;
   persist each eligible relationship before acknowledging its job.
5. Filter leaderboards and exports by company and platform. Update reports to
   identify company, platform, account ID, current handle, and timeout/retry
   outcomes.
6. Keep X public discovery and optional snowball on the X queue. Queue
   relationship accounts with the same company/platform context and do not add
   source bonuses.

### Phase 4 — Non-destructive migration

1. Add a migration command/module that reads existing per-company candidate
   collections and maps their source context to `company_id` and `platform=x`.
2. Map old URL identity to the normalized account ID fallback, old profile
   fields to `profile`, X-specific fields and posts to `platform_data`, old
   score to `evaluation`, and old update time to `updated_at`.
3. Upsert into the shared collection using the compound identity. Report
   collisions and ambiguous mappings; never silently overwrite conflicting
   source records.
4. Convert unfinished old company queue messages into the X queue contract.
   A source message is acknowledged only after the target message is confirmed
   sent. Preserve source queues and collections during validation.
5. Make migration repeatable and provide dry-run/count/sample validation for
   source records, target records, queue handoffs, and duplicate identities.
6. Retire old collections and queues only after an explicit validation step;
   keep rollback instructions in the migration documentation.

### Phase 5 — Verification and rollout

1. Run unit and fixture tests for storage, queueing, adapters, migration,
   relevance, scoring, and pipeline boundaries.
2. Run LocalStack tests for independent FIFO groups, immediate retry release,
   DLQ, circuit-breaker requeue, and continued progress after B fails.
3. Run a migration rehearsal, rerun it, compare source/target counts, and
   inspect sampled records and queue messages.
4. Run a small authenticated X smoke test and confirm one browser worker,
   shared target collection, company-filtered leaderboard, and timeout metrics.
5. Do not enable TikTok or Instagram consumption until their adapters provide
   the same account, profile, platform-data, queue, and evaluation contracts.

## Rollout and Verification

## Implementation Notes

The implementation keeps a small compatibility boundary during migration:

- The normal runtime path uses `influencer_candidates` and
  `<platform>-profile-jobs.fifo`. The old `CompanyCandidateStore` and URL-only
  queue body remain readable only so old fixtures and source queues can be
  migrated or rolled back safely.
- `--company-id` is accepted by the CLI and is the persisted/queue identity.
  If an older invocation omits it, the implementation derives a stable slug
  from `--company-name` until those callers are updated.
- The existing X fetcher retains its bounded two-attempt browser boundary.
  `X_LOCAL_RETRY_DELAY_SECONDS` defaults to `0`; the account-level timeout and
  immediate SQS release ensure a failed account does not introduce a queue-wide
  retry wait. `SQS_MAX_RECEIVE_COUNT=1` preserves the approved fast-fail DLQ
  behavior.
- TikTok and Instagram have URL/account normalization and queue contracts, but
  their fetchers are intentionally not enabled by this feature.

The final LocalStack rehearsal and authenticated quickstart smoke test remain
rollout checks rather than being run automatically in the offline test suite.

The safe rollout order is:

```text
new schema/indexes
      ↓
shared X queue in shadow/validation mode
      ↓
repeatable source migration
      ↓
sample/count verification
      ↓
explicit cutover
      ↓
old collection/queue retirement
```

Success requires that no source record or unfinished queue work is silently
lost, the same account can be evaluated for multiple companies, B's timeout or
failure does not prevent C and D from progressing, and all X browser actions
remain inside the single-worker lock.

## Complexity Tracking

No constitution violations. The added platform adapter and migration boundary
are required by the agreed shared collection and per-platform queue decisions.
They are limited to stable contracts and X implementation; TikTok and
Instagram retrieval remain deferred.
