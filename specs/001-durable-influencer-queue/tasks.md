# Tasks: Platform-Aware Influencer Discovery

**Input**: Design documents from `/specs/001-durable-influencer-queue/`

**Prerequisites**: plan.md, spec.md, research.md, data-model.md, contracts/

**Tests**: Existing tests are retained and updated; new contract, migration,
and queue-progress tests are required by the specification.

## Phase 1: Setup

- [X] T001 Add shared platform queue and candidate-store configuration names to `x_influencer_discovery/config.py`.
- [X] T002 Add `company_id` and `platform` CLI inputs with X-compatible defaults and validation in `x_influencer_discovery/__main__.py`.
- [X] T003 [P] Add the platform adapter contract and X registry boundary in `x_influencer_discovery/platforms.py`.
- [X] T004 [P] Add `AccountRef` and platform-neutral profile/evaluation model types in `x_influencer_discovery/models.py`.

## Phase 2: Foundational Shared Storage and Queue Contracts

- [X] T005 [P] Add shared candidate document and compound-index tests in `tests/test_platform_contract.py`.
- [X] T006 Implement `CandidateStore` on `influencer_candidates` with company/platform/account identity, profile payload, platform data, evaluation, and `updated_at` in `x_influencer_discovery/storage.py`.
- [X] T007 Update freshness, deletion, leaderboard filtering, and export context to require company and platform in `x_influencer_discovery/storage.py` and `x_influencer_discovery/__main__.py`.
- [X] T008 [P] Add platform-aware queue message and group/deduplication contract tests in `tests/test_queueing.py`.
- [X] T009 Implement per-platform queue provisioning, account-aware messages, independent FIFO groups, and job-scoped deduplication in `x_influencer_discovery/queueing.py`.
- [X] T010 Add configurable account attempt timeout, local retry delay, and per-platform queue settings in `x_influencer_discovery/config.py`.
- [X] T011 Update queue contract and model tests for two companies sharing one account and one platform account fallback identity in `tests/test_queueing.py` and `tests/test_platform_contract.py`.

**Checkpoint**: Shared storage and queue contracts pass isolated unit tests before pipeline integration begins.

## Phase 3: User Story 1 - Build a Current Multi-Company Leaderboard (Priority: P1) 🎯 MVP

**Goal**: Store one company-platform-account relationship per shared collection record and retrieve company/platform-filtered leaderboards.

**Independent Test**: Evaluate the same X account for two companies and verify two independent records and leaderboards.

- [X] T012 [P] [US1] Update storage fixture builders and expected documents for common profile fields, `platform_data`, evaluation, and `updated_at` in `tests/test_platform_contract.py`.
- [X] T013 [US1] Integrate company/platform/account context into candidate evaluation and persistence in `x_influencer_discovery/pipeline.py`.
- [X] T014 [US1] Adapt X profile and recent-post results into the shared candidate document without changing X parsing behavior in `x_influencer_discovery/pipeline.py` and `x_influencer_discovery/platforms.py`.
- [X] T015 [US1] Update leaderboard export and JSON output to filter by company ID and platform in `x_influencer_discovery/__main__.py` and `x_influencer_discovery/pipeline.py`.
- [X] T016 [US1] Add integration coverage for same account across companies, same handle across platforms, handle refresh, and no `account_key`/`last_evaluated_at` fields in `tests/test_platform_contract.py` and `tests/test_migration.py`.

**Checkpoint**: US1 is complete when shared persistence and filtered leaderboard tests pass.

## Phase 4: User Story 2 - Continue Work Without Retry Blocking (Priority: P2)

**Goal**: A slow or failing account is bounded, released, and isolated while other account groups continue.

**Independent Test**: Force B to fail or time out and verify C and D complete before B is retried or isolated.

- [X] T017 [P] [US2] Add tests for bounded attempts, immediate release, independent groups, and DLQ behavior in `tests/test_queueing.py` and `tests/test_queueing_integration.py`.
- [X] T018 [US2] Update X fetch processing to enforce per-account timeout and continue after technical failure in `x_influencer_discovery/pipeline.py`.
- [X] T019 [US2] Replace URL-only in-memory deduplication, appearance counts, delivery grouping, and handled-work tracking with complete job identities in `x_influencer_discovery/queueing.py` and `x_influencer_discovery/pipeline.py`.
- [X] T020 [US2] Preserve the X access circuit breaker while requeuing untouched platform-aware messages before stopping in `x_influencer_discovery/pipeline.py` and `x_influencer_discovery/queueing.py`.
- [X] T021 [US2] Add timeout, retry, DLQ, queue-depth, company, and platform metrics to the operational report in `x_influencer_discovery/pipeline.py`.

**Checkpoint**: US2 is complete when B failure does not prevent C and D progress and no third X fetch occurs after fast-fail isolation.

## Phase 5: User Story 3 - Route Discovery Through the Platform Queue (Priority: P3)

**Goal**: X Latest, public search, and optional snowball all produce the shared X queue contract.

**Independent Test**: Run discovery fixtures and verify all sources submit company/platform/account jobs to the same X queue.

- [X] T022 [P] [US3] Update X discovery and public-search queue producer tests for platform-aware job messages in `tests/test_queueing.py`, `tests/test_requested_query_contract.py`, and `tests/test_pipeline.py`.
- [X] T023 [US3] Update `x_influencer_discovery/discovery.py` and `x_influencer_discovery/x_post_search.py` to submit account references with company/platform context.
- [X] T024 [US3] Update snowball relationship submission to preserve company/platform context and job identity in `x_influencer_discovery/pipeline.py`.
- [X] T025 [US3] Apply company/platform freshness checks before source submission using the shared candidate store in `x_influencer_discovery/pipeline.py`.

## Phase 6: User Story 4 - Expand from Proven Influencers (Priority: P4)

- [ ] T026 [P] [US4] Update snowball fixture tests for platform-aware relationship jobs in `tests/test_snowball_extractors.py` and `tests/test_pipeline.py`.
- [X] T027 [US4] Verify optional snowball remains disabled by default and does not add source-based score bonuses in `x_influencer_discovery/pipeline.py`.

## Phase 7: User Story 5 - Shared Platform Contract (Priority: P1)

**Goal**: X is implemented now while TikTok and Instagram have reserved adapter and queue contracts.

- [X] T028 [P] [US5] Add platform contract tests for common account identity, profile fields, and platform-specific payload handling in `tests/test_platform_contract.py`.
- [ ] T029 [US5] Refactor X-specific normalization and fetching behind the platform adapter boundary in `x_influencer_discovery/platforms.py`, `x_influencer_discovery/queueing.py`, and `x_influencer_discovery/pipeline.py`.
- [X] T030 [US5] Validate unsupported platform behavior and reserve Instagram/TikTok queue names without implementing their fetchers in `x_influencer_discovery/platforms.py` and `x_influencer_discovery/config.py`.

## Phase 8: User Story 6 - Non-Destructive Migration (Priority: P2)

**Goal**: Existing company collections and unfinished queue messages migrate safely into the shared design.

**Independent Test**: Migrate fixtures twice and verify target counts, identities, source preservation, and collision reporting.

- [X] T031 [P] [US6] Add legacy candidate collection and queue fixtures plus repeatability and collision tests in `tests/test_migration.py`.
- [X] T032 [US6] Implement candidate document mapping and repeatable upsert migration in `x_influencer_discovery/migration.py`.
- [X] T033 [US6] Implement source queue to platform queue handoff with acknowledge-after-send semantics in `x_influencer_discovery/migration.py` and `x_influencer_discovery/queueing.py`.
- [X] T034 [US6] Add migration CLI reporting for source counts, target counts, collisions, queue handoffs, and validation status in `x_influencer_discovery/__main__.py`.
- [X] T035 [US6] Document dry-run, validation, cutover, and rollback steps in `specs/001-durable-influencer-queue/quickstart.md`.

## Phase 9: Polish and Cross-Cutting Validation

- [X] T036 [P] Update README and environment examples for shared collection, per-platform queues, company IDs, and bounded attempts in `README.md` and `.env.example`.
- [ ] T037 [P] Update all affected existing tests and fixtures for renamed store, queue, and account contracts in `tests/`.
- [ ] T038 Run the full pytest suite and LocalStack queue tests; fix regressions in source and tests.
- [ ] T039 Run the quickstart migration and B/C/D progress scenarios and record any implementation deviation in `specs/001-durable-influencer-queue/plan.md`.

## Dependencies and Execution Order

- Phase 1 precedes all other phases.
- Phase 2 blocks all user stories.
- US1 and US2 depend on Phase 2; US2 also depends on the queue contract tests.
- US3 depends on US1 and US2 because discovery must submit jobs consumed by the new pipeline.
- US4 depends on US3.
- US5 can begin after Phase 2 but must be integrated before US3 is complete.
- US6 depends on the final storage and queue contracts from Phases 2–5.
- Phase 9 follows all desired user stories.

## Parallel Opportunities

- T003, T004, T005, and T008 can proceed in parallel before their dependent implementations.
- T012 and T017 can proceed in parallel after foundational contracts.
- T022, T026, T028, and T031 are parallel test preparation tasks when their target interfaces are stable.
- T036 and T037 can proceed in parallel after core implementation.

## Implementation Strategy

1. Complete shared storage and queue contracts.
2. Implement US1 and validate the shared leaderboard as the MVP.
3. Implement US2 and verify B/C/D retry isolation before enabling broader discovery.
4. Route existing discovery lanes and snowball through the new contract.
5. Add the platform adapter boundary without implementing TikTok or Instagram.
6. Migrate existing data and queues only after the new path passes tests.
7. Run full regression and quickstart validation.
