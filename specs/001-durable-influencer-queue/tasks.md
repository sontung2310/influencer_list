---
description: "Implementation tasks for Durable X Influencer Discovery Queue"
---

# Tasks: Durable X Influencer Discovery Queue

**Input**: Design documents from `/specs/001-durable-influencer-queue/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, quickstart.md, and contracts/

**Tests**: Tests are required by the specification and constitution. Write the listed test first and confirm its relevant behavior before marking implementation complete.

## Phase 1: Setup (Shared Infrastructure)

**Purpose**: Establish dependencies and explicit configuration required by every pipeline path.

- [X] T001 Add the boto3 SQS dependency to `pyproject.toml` and `requirements.txt`.
- [X] T002 Add queue, company-summary, threshold, and snowball configuration fields and environment parsing in `x_influencer_discovery/config.py`.
- [X] T003 Add the documented CLI inputs and defaults in `x_influencer_discovery/__main__.py`.
- [X] T004 [P] Add queue and LocalStack environment examples to `.env.example`.

---

## Phase 2: Foundational (Blocking Prerequisites)

**Purpose**: Build testable primitives shared by all user stories.

- [X] T005 [P] Add normalized X profile URL validation and canonicalization tests in `tests/test_queueing.py`.
- [X] T006 [P] Add independent lexical and hybrid relevance boundary tests in `tests/test_relevance.py`.
- [X] T007 Implement normalized `https://x.com/<handle>` URL helpers and FIFO queue message models in `x_influencer_discovery/queueing.py`.
- [X] T008 Implement deterministic lexical coverage and hybrid semantic relevance functions in `x_influencer_discovery/relevance.py`.
- [X] T009 Revise candidate final-score inputs to independent relevance, run frequency, followers, activity, and engagement in `x_influencer_discovery/scoring.py`.
- [X] T010 Remove candidate-pool caps and obsolete ranking controls while retaining browser safety budgets in `x_influencer_discovery/config.py`.

**Checkpoint**: Configuration and independently testable scoring primitives are ready.

---

## Phase 3: User Story 1 - Build a current company leaderboard (Priority: P1) 🎯 MVP

**Goal**: Evaluate profile fixtures and persist one current eligible record per profile, retrievable by latest score.

**Independent Test**: Evaluate eligible, ineligible, and refreshed profile fixtures and confirm a descending, duplicate-free leaderboard.

- [X] T011 [P] [US1] Add Mongo candidate upsert and descending leaderboard retrieval tests with a fake collection in `tests/test_candidate_storage.py`.
- [X] T012 [P] [US1] Add evaluator eligibility and score-independence fixture tests in `tests/test_pipeline.py`.
- [X] T013 [US1] Implement company-scoped collection naming, unique profile index, current-state-only upsert, and leaderboard query in `x_influencer_discovery/storage.py`.
- [X] T014 [US1] Implement ordered candidate eligibility checks and profile evaluation using independent relevance in `x_influencer_discovery/evaluation.py`.
- [X] T015 [US1] Integrate required company inputs, evaluator results, and leaderboard reporting in `x_influencer_discovery/pipeline.py`.

**Checkpoint**: User Story 1 is independently functional with idempotent candidate persistence.

---

## Phase 4: User Story 2 - Continue discovery after interruption (Priority: P2)

**Goal**: Submit canonical URLs to a durable FIFO queue and safely consume them across restarts.

**Independent Test**: Stop after receiving one fixture message, allow it to reappear, then verify retry/DLQ behavior and one refreshed Mongo record for duplicate deliveries.

- [X] T016 [P] [US2] Add queue send, in-run deduplication, acknowledgement, retry, and dead-letter behavior tests using a fake SQS client in `tests/test_queueing.py`.
- [X] T017 [P] [US2] Add sequential-fetch and batch-classification consumer tests with fake browser and classifier clients in `tests/test_pipeline.py`.
- [X] T018 [US2] Implement LocalStack SQS FIFO/DLQ provisioning, URL-only sends, bounded receives, deletion, retry inspection, and queue depth in `x_influencer_discovery/queueing.py`.
- [X] T019 [US2] Implement the bounded consumer that fetches profiles sequentially, batches valid name classification, acknowledges business outcomes only after handling, and leaves technical failures for retry in `x_influencer_discovery/pipeline.py`.
- [X] T020 [US2] Add per-run source, queue, eligibility, write/update, and remaining-depth operational reporting in `x_influencer_discovery/pipeline.py`.

**Checkpoint**: Interrupted queue work is durable and idempotent, with one active X browser worker.

---

## Phase 5: User Story 3 - Discover candidates beyond direct X keyword results (Priority: P3)

**Goal**: Send every eligible X-search or public-article-discovered URL through the common queue without a global candidate cap.

**Independent Test**: Run X-search and public-search fixtures with duplicated profile/article URLs, then verify each canonical profile URL is sent once and a public-lane failure does not stop X discovery.

- [X] T021 [P] [US3] Add X term-discovery queue-submission and no-cap tests in `tests/test_x_post_search.py`.
- [X] T022 [P] [US3] Add public article deduplication, batch filtering, profile extraction, and degraded-lane tests in `tests/test_duckduckgo_discovery.py`.
- [X] T023 [US3] Route every configured X Latest search author URL through the queue producer in `x_influencer_discovery/x_post_search.py`.
- [X] T024 [US3] Route canonical public article results, batched article filtering, article extraction, and degraded-lane reporting through the queue producer in `x_influencer_discovery/discovery.py`.
- [X] T025 [US3] Orchestrate independent X and public discovery lanes before consumer execution in `x_influencer_discovery/pipeline.py`.

**Checkpoint**: All configured discovery lanes share durable URL work; failure in the public lane is isolated.

---

## Phase 6: User Story 4 - Expand from proven influencers when requested (Priority: P4)

**Goal**: Optionally enqueue relationship-derived profiles after qualifying relevance without changing their scores.

**Independent Test**: Use profile fixtures with mentions, quote targets, and Following entries to confirm zero sends while disabled and canonical sends only above the configured relevance threshold while enabled.

- [X] T026 [P] [US4] Add fixture tests for mention, quote-target, and Following URL extraction including incomplete-scroll reporting in `tests/test_snowball_extractors.py`.
- [X] T027 [P] [US4] Add enabled/disabled snowball queue-submission and no-source-score-bonus tests in `tests/test_pipeline.py`.
- [X] T028 [US4] Implement resilient mention, outbound quote-target, and Following URL extraction with explicit scroll-budget status in `x_influencer_discovery/extractors.py` and `x_influencer_discovery/x_profile_posts.py`.
- [X] T029 [US4] Enqueue normalized snowball URLs only for candidates meeting the configured good relevance threshold in `x_influencer_discovery/pipeline.py`.

**Checkpoint**: Snowball expansion is opt-in, budgeted, and routed through the normal queue path.

---

## Phase 7: Polish & Cross-Cutting Validation

**Purpose**: Validate the complete contract and document local operation.

- [X] T030 [P] Add a LocalStack-backed queue contract integration test covering visibility retry and DLQ routing in `tests/test_queueing_integration.py`.
- [X] T031 [P] Add saved changed/missing-X-markup fixtures and parser isolation tests in `tests/test_browser_validation.py`.
- [X] T032 Update queue setup, environment configuration, metrics, and verification instructions in `README.md` and `specs/001-durable-influencer-queue/quickstart.md`.
- [X] T033 Run the relevant pytest suite and quickstart verification, resolving all failures across `tests/`.

---

## Dependencies & Execution Order

- Phase 1 → Phase 2 → User Story 1 → User Story 2 → User Story 3 → User Story 4 → Polish.
- T005–T006 can run in parallel; T007 precedes queue consumers, and T008–T009 precede evaluation.
- T011–T012 are written before T013–T015. T016–T017 are written before T018–T020.
- Discovery lanes in Phase 5 require the queue producer from T018. Snowball in Phase 6 requires the consumer and relevance result.

## Parallel Opportunities

- T004, T005, and T006 affect distinct files and can run in parallel.
- Each pair of test tasks marked `[P]` within a story can run in parallel before its implementation tasks.
- T030 and T031 can run in parallel after all story phases.

## Implementation Strategy

### MVP first

1. Complete Phases 1–3.
2. Run the User Story 1 fixture tests and confirm current leaderboard behavior.
3. Add durable queue handling (Phase 4) before enabling discovery at scale.

### Incremental delivery

1. Independent relevance and leaderboard.
2. Durable queue consumption and metrics.
3. X/public discovery producers.
4. Opt-in snowball exploration.

---

## Phase 8: Convergence

- [X] T034 Deduplicate already-handled profile URLs across later receive batches
  in the same active run, while preserving technical-failure retries, per
  US2/AC1.
- [X] T035 Drive LocalStack's post-visibility receive transition and assert FIFO
  DLQ redrive reliably, per plan Phase 1 and T030.

---

## Phase 9: Convergence

- [X] T036 Remove the unreachable capped/BM25 legacy runtime and its obsolete
  compatibility assertions, per plan Phase 0 and Constitution I (unrequested).
- [ ] T037 Prove that a queued FIFO message survives a LocalStack container
  restart backed by the documented persistent volume, per plan rollout step 2
  (partial).
- [X] T038 Add a deterministic 100-URL durable-work contract test covering
  terminal handling without silent loss, per SC-001 (partial).
- [ ] T039 Run and record the small authenticated-X smoke test when a valid
  local X session is configured, per plan rollout step 3 (partial).
- [ ] T040 Compare the durable relevance output with the saved synchronous
  baseline once that baseline artifact is supplied, per plan rollout step 1
  (blocked: no saved synchronous output exists in this repository).

---

## Phase 10: Per-profile FIFO progress and X-worker exclusivity

**Purpose**: Prevent one retrying URL from stalling unrelated profile work while
preserving exactly one local Playwright X worker.

- [X] T041 Add deterministic per-profile `MessageGroupId` generation and
  legacy company-group acceptance in `x_influencer_discovery/queueing.py`, with
  fake-SQS contract coverage in `tests/test_queueing.py`.
- [X] T042 Add a global non-blocking local worker lock held before all X
  discovery and consumer work, with contention coverage in `tests/test_pipeline.py`.
- [X] T043 Continue idle polling while main-queue depth is non-zero, with a
  regression test for temporarily invisible retry work in `tests/test_pipeline.py`.
- [X] T044 Handle partial classifier output per profile so resolved profiles are
  acknowledged and only unresolved profiles retry, with batch coverage in
  `tests/test_pipeline.py`.
- [X] T045 Add a LocalStack contract test showing a retrying profile group does
  not prevent another group from being received and processed.

---

## Phase 11: Fast-fail technical delivery budget

**Purpose**: Limit each technical profile failure to two local X attempts in
one SQS delivery, then isolate it in the DLQ without delaying healthy profiles.

- [X] T046 Change the configured defaults to 180-second crash visibility and
  one maximum SQS receive in `x_influencer_discovery/config.py` and queue docs.
- [X] T047 Limit transient profile/timeline fetches to two local attempts with
  a single five-second delay in `x_influencer_discovery/pipeline.py`.
- [X] T048 Immediately release every technical delivery for redrive, prevent
  over-limit LocalStack redeliveries from being fetched again, and add fake
  queue coverage in `tests/test_pipeline.py`.
- [X] T049 Add LocalStack coverage that one failed delivery redrives to the DLQ
  while a healthy profile continues, in `tests/test_queueing_integration.py`.

---

## Phase 12: Initial full-batch X-access stop and run outcome reports (superseded by Phase 13)

**Purpose**: Initially stop additional X traffic after a full all-technical X-fetch
batch, without changing its immediate DLQ handling, and retain a local outcome
report for every run end.

- [X] T050 Update the specification, plan, queue contract, data model,
  research, quickstart, README, and `change_differently.md` for the narrow
  full-batch X-access circuit-breaker and `logs/` report contract.
- [X] T051 Add fixture/fake tests in `tests/test_pipeline.py` for full-batch
  stop after normal fast-fail release, partial-batch continuation, and
  successful/failed URL report content on normal and stopped runs.
- [X] T052 Implement the in-memory X-fetch outcome tracker, guaranteed local
  JSON report write at run end, and the full-batch stop in
  `x_influencer_discovery/pipeline.py`; add the local log setting in
  `x_influencer_discovery/config.py` and ignore generated `logs/` files.
- [X] T053 Run the focused and full pytest suites, verifying that the existing
  LocalStack fast-fail/DLQ contract remains unchanged.

---

## Phase 13: Three-consecutive-failure X-access stop

**Purpose**: Stop X traffic after three consecutive first-delivery X fetch
failures while preserving all later messages received in the same ten-message
batch for an explicit manual `--resume`.

- [X] T054 Add fake-SQS and pipeline coverage for send-before-ack deferral,
  three-failure stopping, success-reset behavior, and handoff-failure fallback
  in `tests/test_queueing.py` and `tests/test_pipeline.py`.
- [X] T055 Add the configured three-failure streak, safe URL-only replacement
  handoff, explicit-`--resume` pending-queue guard, outcome-report deferred
  URLs, and the matching specification, plan, queue/CLI contract, environment,
  README, quickstart, and decision updates.
- [X] T056 Run focused and full pytest suites, including the existing queue
  and LocalStack-marked contract coverage where available.

---

## Phase 14: Eligible-candidate freshness gate

**Purpose**: Avoid repeated X and ranking work for a recently updated eligible
candidate without retaining rejected profiles or changing the URL-only queue
contract.

- [X] T057 Update the constitution, feature specification, workflow, data
  model, queue contract, research decisions, quickstart, README, and decision
  log for the accepted 24-hour eligible-candidate freshness policy. Do not add
  its setting to `.env.example`.
- [X] T058 Add storage and regression tests for an eligible freshness skip, an
  exactly-24-hour boundary, a stale refresh, and an absent candidate record.
- [X] T059 Add the `PROFILE_REFRESH_AFTER_HOURS` setting, defaulting to 24, and
  an exact normalized-URL update-time lookup in configuration and storage.
- [X] T060 Add the eligible-candidate freshness policy while preserving
  duplicate, retry, resume, and stale-refresh behaviour in
  `x_influencer_discovery/pipeline.py` (later moved before submission by T067).
- [X] T061 Run focused and full pytest verification for the freshness gate.

---

## Phase 15: Run-lifetime model reuse

**Purpose**: Avoid reinitializing local embedding models or OpenAI classifier
clients for later receive batches in the same discovery run.

- [X] T062 Add isolated tests showing that one `LocalEmbeddingMatcher` loads
  its embedding model once and one `ProfileClassifier` creates its client once
  across multiple inference calls.
- [X] T063 Cache the embedding model and optional OpenAI classifier client on
  their existing run-lifetime instances without changing scoring inputs or
  queue processing.
- [X] T064 Run focused and full pytest verification for model reuse.

---

## Phase 16: Producer-side freshness filtering

**Purpose**: Skip recently updated eligible profiles before they enter the
durable queue, while processing every URL that has already been received from
the queue.

- [X] T065 Update the constitution, feature specification, workflow, data
  model, queue contract, research decisions, quickstart, README, and decision
  log for producer-side 24-hour freshness filtering and the accepted queued
  message boundary.
- [X] T066 Add regression tests for producer-side fresh skips, stale or absent
  submissions, and normal processing of a fresh candidate already in the queue.
- [X] T067 Apply the freshness check to X, public, and snowball submissions;
  remove the consumer-side freshness skip without changing the URL-only queue
  contract or run-scoped queue deduplication.
- [X] T068 Run focused and full pytest verification for producer-side freshness
  filtering.

---

## Phase 17: Handle-only operational funnel report

**Purpose**: Make each local run report explain discovery, freshness skips,
business outcomes, score outcomes, and technical retry work without storing
operational history in MongoDB.

- [X] T069 Add focused report-contract coverage for source overlap, freshness
  skips, rejected/low-score/eligible decisions, and technical retry reasons in
  `tests/test_pipeline.py`.
- [X] T070 Record source provenance before freshness filtering; record fresh
  skips, final business/evaluation outcomes, and retry/defer outcomes in
  `x_influencer_discovery/pipeline.py`, `discovery.py`, and `x_post_search.py`.
- [X] T071 Update the specification, plan, data model, README, and decision
  log for the handle-only `logs/` report contract.
- [X] T072 Run focused and full pytest verification for the new report schema.

---

## Phase 18: Concise console run diary

**Purpose**: Give the operator one readable console workflow without changing
queue, retrieval, classification, or scoring behaviour.

- [X] T073 Add regression coverage for retry attempts, batch boundaries, and
  per-handle classification/scoring/persistence/retry logging in the focused
  pipeline and public-discovery tests.
- [X] T074 Emit keyword discovery results, source/queue summaries, batch
  delimiters, and per-handle lifecycle states while moving noisy progress
  details to debug level.
- [X] T075 Run focused and full pytest verification for the console log format.
