# Feature Specification: Durable X Influencer Discovery Queue

**Feature Branch**: `001-durable-influencer-queue`

**Created**: 2026-08-21

**Status**: Draft

**Input**: User description: "Discover a broad pool of X influencer candidates for one company, queue profile URLs durably, evaluate each candidate independently, and retain one current leaderboard record per profile."

## Clarifications

### Session 2026-08-26

- Q: Should we use one shared FIFO queue per platform—such as one X queue for all companies—while keeping separate queues for Instagram and TikTok? → A: Yes. Use one shared durable FIFO queue per platform, with company and account context in each work item; do not use one global queue for all platforms.
- Q: When one account is slow or failing, should the worker stop that attempt after a bounded timeout, release it for retry or DLQ handling, and immediately continue with other accounts while keeping one sequential browser worker? → A: Yes. Keep one sequential browser worker with bounded attempts and immediate retry release.
- Q: Should this feature implement X now while defining a platform-neutral storage and queue contract for TikTok and Instagram, with their fetchers added later? → A: Yes. Implement X now and add TikTok and Instagram adapters later.
- Q: Should the implementation plan include a non-destructive migration of existing per-company collections and queues into the new shared collection and per-platform queue? → A: Yes. Include safe migration and rollback validation, preserving the old data and queues until the new path is verified.

## User Scenarios & Testing *(mandatory)*

### User Story 1 - Build a current company leaderboard (Priority: P1)

An operator supplies a company summary and a list of related terms, runs
discovery, and receives a leaderboard of eligible individual X accounts. Each
candidate is evaluated from its current bio and five most recent posts, then
stored with its latest profile data and final score.

**Why this priority**: A reliable, current leaderboard is the core business
outcome; discovery volume has no value if candidates cannot be judged and
retrieved consistently.

**Independent Test**: Run a supplied set of normalized profile URLs through
the evaluator with saved profile fixtures and confirm that only eligible
candidates appear once in the company leaderboard in descending score order.

**Acceptance Scenarios**:

1. **Given** an individual account with sufficient followers, current activity,
   and sufficient topic relevance, **When** it is evaluated, **Then** its
   current profile data and latest final score appear in the company leaderboard.
2. **Given** a stored eligible profile was updated more than 24 hours ago,
   **When** its URL is discovered again, **Then** it is evaluated and one
   existing leaderboard entry is refreshed rather than a second entry being
   created.
3. **Given** a stored eligible profile was updated within the previous 24
   hours, **When** its URL is discovered again, **Then** it is not submitted to
   the queue and is not retrieved, classified, or ranked.
4. **Given** a company account, an inactive account, an account below the
   follower minimum, or an insufficiently relevant account, **When** it is
   evaluated, **Then** it is not added to the leaderboard.

---

### User Story 2 - Continue discovery after interruption (Priority: P2)

An operator can collect profile URLs from all configured discovery sources and
stop the consumer without losing work. When it resumes, unfinished candidates
remain available for evaluation, while repeated URLs do not create duplicate
leaderboard entries.

**Why this priority**: Broad discovery is practical only when it can absorb a
large, uneven workload without requiring all browser processing to finish in a
single run.

**Independent Test**: Submit fixture URLs, stop processing after one item, then
restart processing and verify that unfinished URLs are handled and a repeated
URL results in either one refreshed candidate record after the freshness
interval or one producer-side freshness skip before the interval expires.

**Acceptance Scenarios**:

1. **Given** URLs found by several related terms or public sources, **When**
   they represent the same X profile, **Then** the profile is evaluated at most
   once within the active discovery run.
2. **Given** processing stops after a profile URL is received but before its
   result is completed, **When** processing resumes, **Then** that URL becomes
   available for retry.
3. **Given** a transient profile retrieval failure, **When** it is retried up
   to the configured limit, **Then** it is retried without being marked as an
   ineligible candidate; repeated technical failures are isolated for review.
4. **Given** three consecutive first-delivery X profile or timeline retrievals
   fail in one received batch, **When** the third has reached its
   technical-failure outcome, **Then** those three URLs follow the normal DLQ
   path, each later untouched received URL is handed back to the queue, the
   run stops before consuming another batch, and an operator-readable outcome
   report is saved for later manual resumption.
5. **Given** a fresh eligible candidate is found by an X, public, or snowball
   discovery source, **When** the producer applies the freshness interval,
   **Then** it is not submitted to the queue.

---

### User Story 3 - Discover candidates beyond direct X keyword results (Priority: P3)

An operator can use public-search articles as a complementary discovery source.
Relevant article links are filtered in batches, qualified articles are read,
and discovered X profile URLs join the same evaluation path as X keyword
results.

**Why this priority**: Public sources can surface specialists whom X search
does not rank highly, while retaining one consistent judgement process.

**Independent Test**: Use public-search and article fixtures containing X
profile links, and verify that extracted normalized URLs enter the same queue
and are subject to the same eligibility and scoring rules.

**Acceptance Scenarios**:

1. **Given** a set of public-search results with repeated article links,
   **When** the public lane is run, **Then** each unique article is considered
   once and its discovered profiles follow the normal evaluation path.
2. **Given** the public article filter fails, **When** X keyword discovery is
   also running, **Then** X keyword discovery continues and the run reports the
   degraded public lane.

---

### User Story 4 - Expand from proven influencers when requested (Priority: P4)

An operator can opt in to snowball discovery. A high-scoring candidate can
contribute profiles from relevant mentions, quote-post targets, and accounts it
follows; those profiles are evaluated normally without inheriting a bonus.

**Why this priority**: Snowball expansion increases reach but should remain
disabled until the base discovery and ranking path is trusted.

**Independent Test**: Evaluate a high-scoring fixture profile with extracted
mentions, quote targets, and Following URLs, then verify that these URLs enter
the normal path only when snowball is enabled.

**Acceptance Scenarios**:

1. **Given** snowball is disabled, **When** any candidate is scored, **Then**
   no related profiles are added from that candidate.
2. **Given** snowball is enabled and a candidate reaches the configured good
   hybrid-relevance threshold, **When** relevant relationship URLs are found, **Then**
   they are submitted for normal evaluation.
3. **Given** a snowball-discovered candidate, **When** it is evaluated,
   **Then** its score is based on its own profile and posts rather than on the
   source candidate.

---

### User Story 5 - Share candidate storage across companies and platforms (Priority: P1)

An operator can evaluate the same social account for more than one company and
can use the same data contract for different platforms. Company-specific
scores and eligibility decisions remain separate while common profile fields
and platform-specific fields remain understandable.

**Why this priority**: Shared storage is the core redesign requirement and must
be correct before multiple companies or platforms are added.

**Independent Test**: Evaluate one account for two companies and two platform
fixtures, then verify independent records, filtered leaderboards, and
platform-specific payloads.

**Acceptance Scenarios**:

1. **Given** the same account is relevant to two companies, **When** both jobs
   complete, **Then** two candidate relationship records exist with separate
   company-specific evaluations and no duplicate within either company.
2. **Given** two accounts have the same handle on different platforms, **When**
   both are evaluated, **Then** they remain separate platform identities.
3. **Given** a platform has fields unavailable on another platform, **When**
   both records are stored, **Then** common fields use the shared profile shape
   and additional fields remain inside platform-specific data.

---

### User Story 6 - Migrate existing company data safely (Priority: P2)

An operator can move existing company-scoped candidate data and unfinished
queue work into the shared collection and per-platform queues without losing
records or creating duplicates.

**Why this priority**: Existing work must remain recoverable during the schema
and queue cutover.

**Independent Test**: Run migration against fixture collections and queue
messages, rerun it, and compare target counts and sampled payloads.

**Acceptance Scenarios**:

1. **Given** an existing company candidate collection, **When** migration runs,
   **Then** records are mapped to the correct company, platform, account
   identity, profile, platform data, evaluation, and update time.
2. **Given** an unfinished source queue message, **When** its target message is
   sent successfully, **Then** the source message can be acknowledged; if the
   handoff fails, the source message remains recoverable.
3. **Given** migration runs twice, **When** the second run completes, **Then**
   target record counts do not increase and conflicting identities are
   reported rather than silently overwritten.

### Edge Cases

- A profile URL appears in different valid X URL forms or is found by several
  discovery paths in the same run; it is normalized and treated as one item.
- A profile page or its recent-post section has changed markup or omits a
  field; the item is retried as a technical failure rather than crashing the
  worker.
- Three consecutive first-delivery X profile or timeline failures in one
  received batch can indicate that X access is temporarily unavailable. The
  three failed URLs follow normal technical-failure/DLQ handling. Before the
  run stops, every later untouched received URL is sent back to the main queue
  and its old delivery is acknowledged; if that handoff fails, the batch keeps
  processing so no untouched URL is silently sent to the DLQ. A successful X
  fetch resets the streak. Non-X technical failures do not trigger this
  controlled stop.
- Fewer than five recent posts are visible; relevance is calculated from the
  available posts and the activity rule still requires one current-year post.
- A Following page is long or cannot be fully read within the browser safety
  budget; URLs already found are retained, incomplete exploration is reported,
  and no crawl cursor is stored.
- A candidate is later below an eligibility threshold after previously being on
  the leaderboard; its prior current-state record is removed rather than being
  retained as an eligible leaderboard result.
- An eligible candidate can have changed on X during the 24-hour freshness
  interval; its current leaderboard state remains visible until its next
  eligible refresh. Ineligible profiles are not retained and are therefore
  evaluated whenever rediscovered.
- A URL already queued before it becomes fresh, including a redelivered URL,
  is fetched when consumed; the operator accepts this occasional repeated work
  rather than adding a second freshness check at consumption.
- The same platform account is discovered for multiple companies; each company
  receives an independent job and candidate relationship record.
- Two platforms expose the same handle; they remain separate accounts unless a
  later identity-resolution feature explicitly links them.
- A platform-native account ID is unavailable; a canonical profile URL is used
  as a temporary account identity and the fallback is visible for later repair.
- One account reaches its timeout while other account groups are available; the
  failed job is released and unrelated groups continue before its retry.
- One platform has a broad access outage; only that platform's queue is subject
  to its circuit-breaker behavior, while other platform queues remain isolated.
- Migration encounters two source records that map to one target identity with
  conflicting current data; the collision is reported and source data remains
  recoverable.

## Requirements *(mandatory)*

### Functional Requirements

- **FR-001**: The system MUST accept a company name, company domain, required
  company summary, explicit related-term list, follower minimum, hybrid
  relevance minimum, good hybrid-relevance threshold, and snowball-enabled
  setting for one company.
- **FR-002**: The system MUST run all configured discovery searches for the
  active platform and submit every discovered normalized account reference to
  that platform's shared durable work queue without a permanent candidate-pool
  cap. The initial implementation MUST support X; additional platforms MUST
  use the same queue contract without changing the permanent collection model.
- **FR-003**: The system MUST support public-search discovery by collecting
  unique article links, filtering article links in batches, reading retained
  articles, and submitting extracted normalized account references to the
  active platform's shared work queue.
- **FR-004**: The system MUST process platform account work durably: unfinished
  work must be retryable after interruption, completed business outcomes must
  be acknowledged, and repeated technical failures must be isolated after the
  configured retry limit.
- **FR-005**: The system MUST use one sequential X browser worker while
  allowing valid fetched profiles from a receive batch to be name-classified
  together.
- **FR-006**: The system MUST reject a candidate before ranking when profile
  retrieval fails, it is the requesting company, it is classified as an
  organisation, followers are unavailable or below the configured minimum, it
  has no current-year post, or its independent topic relevance is below the
  configured minimum.
- **FR-007**: The system MUST calculate topic relevance independently for each
  candidate from exact related-term overlap in the bio and available recent
  posts plus semantic similarity between the company summary and the candidate
  bio/recent-post text.
- **FR-008**: The system MUST calculate an eligible candidate's final score
  from topic relevance, frequency of appearance in the current run, followers,
  recent activity, and engagement; discovery source MUST NOT add a score bonus.
- **FR-009**: The system MUST maintain exactly one permanent candidate record
  per company, platform, and account identity in one shared candidate collection.
  The record MUST contain a stable platform account ID when available, the
  current handle and profile URL, common profile fields, optional
  platform-specific data, the latest company-specific evaluation, and one
  `updated_at` timestamp. A canonical profile URL MAY be used as the account
  identity fallback when the platform-native ID is unavailable. The schema MUST
  not require a separate persisted `account_key` or `last_evaluated_at` field.
- **FR-010**: The system MUST allow the leaderboard to be retrieved ordered by
  latest final score.
- **FR-011**: When snowball is enabled, the system MUST submit relevant
  mention, quote-post target, and Following account references from candidates
  at or above the configured good hybrid-relevance threshold; when disabled it
  MUST submit none.
- **FR-012**: The system MUST report discovery progress, queue outcomes,
  eligibility outcomes, leaderboard writes/updates, snowball URLs, and queue
  depth for every run without adding these operational records to the permanent
  candidate data.
- **FR-013**: The system MUST save one local end-of-run JSON operational report
  containing the unique X-post/public-search handle funnel, fresh eligible
  skips, business rejections with reasons, evaluated low-relevance and eligible
  handles with scores, and technical retries with reasons. It MUST save the
  report for normal completion, controlled X-access stops, and operator-requested
  interruption, without adding it to the permanent candidate collection.
- **FR-014**: When three consecutive first-delivery X profile or timeline
  technical failures occur in one received batch, the system MUST apply the
  existing technical-failure/DLQ handling to those three account jobs. Before
  it stops, it MUST send a fresh platform-aware queue message for every later
  untouched received account and acknowledge the old delivery only after that
  send succeeds.
  If any handoff cannot complete, it MUST continue processing the batch rather
  than stop. A successful X fetch MUST reset the consecutive-failure count.
  The controlled stop MUST not consume another batch; untouched main-queue work
  remains available only to a later explicit `--resume` run. A normal discovery
  command MUST refuse a non-empty platform queue rather than consume it.
- **FR-015**: Before a newly discovered normalized account reference is
  submitted to the queue, the system MUST look up the candidate relationship
  for the same company and platform. An account with no eligible record or with
  an update time older than the configured refresh interval MUST be submitted
  for normal evaluation. A record updated within the interval MUST not be
  submitted, retrieved, classified, ranked, persisted, or used for snowball
  expansion. The default interval MUST be 24 hours. An account already in the
  queue is consumed normally without a second freshness lookup.

- **FR-016**: Each platform MUST have one shared durable FIFO queue for all
  companies using that platform. Queue messages MUST include `company_id`,
  `platform`, and an account reference containing `account_id` when available,
  current handle, and canonical profile URL. The queue MUST NOT use one global
  FIFO group for all work.

- **FR-017**: Queue deduplication and in-memory delivery grouping MUST use the
  complete job identity of company, platform, and account identity. The same
  platform account discovered for two companies MUST produce two independent
  evaluation jobs.

- **FR-018**: A failed or slow account MUST NOT synchronously wait for its retry
  before unrelated account jobs continue. The consumer MUST bound the current
  attempt, release failed work for retry or dead-letter handling, and continue
  with other FIFO message groups. A platform-specific browser worker MAY remain
  sequential, but one account's retry MUST NOT create queue-wide blocking.

- **FR-019**: Each platform account attempt MUST have a configurable maximum
  duration. When the attempt fails or reaches that bound, the consumer MUST
  release the current delivery for retry or dead-letter handling without waiting
  for another attempt, then continue processing other available FIFO groups.
  The bounded-attempt rule MUST apply to profile fetch, recent-content fetch,
  and other platform retrieval stages.

- **FR-020**: The rollout MUST provide a non-destructive migration path from
  existing per-company candidate collections and platform queues into the shared
  collection and per-platform queues. Existing data and unfinished work MUST be
  preserved until migration validation succeeds, and the migration MUST be
  repeatable without creating duplicate company-platform-account records.

### Key Entities *(include if feature involves data)*

- **Company discovery configuration**: One company's supplied summary, related
  terms, thresholds, and snowball choice for a run.
- **Platform account work item**: A company, platform, and account reference
  awaiting or undergoing evaluation; it has transient delivery and retry state
  only.
- **Candidate relationship**: The current observable account data and
  company-specific evaluation for one company-platform-account combination.
  Its update time determines whether a later discovery is fresh enough to skip
  before submission.
- **Leaderboard**: The ordering of eligible candidate relationship records for
  one company and platform by their latest final score.

## Success Criteria *(mandatory)*

### Measurable Outcomes

- **SC-001**: For a fixture set of 100 unique profile URLs, every URL is either
  persisted once as an eligible candidate, acknowledged as ineligible, or
  isolated after its configured technical retry limit; none is silently lost.
- **SC-002**: Re-submitting the same company-platform-account job within a run
  does not create more than one candidate record. The same account evaluated
  for two companies creates two company-specific records. A newly discovered
  saved account less than 24 hours old is not submitted; an older saved account
  is submitted, re-evaluated, and updates that same relationship record.
- **SC-003**: For fixed company inputs and candidate fixtures, independent
  topic relevance and final score are identical whether the candidate is
  evaluated alone or alongside any number of other candidates.
- **SC-004**: The system uses no more than one active browser worker for X
  operations during a run.
- **SC-005**: A failed public-search lane does not prevent configured X
  related-term searches from submitting their discovered profiles for
  evaluation.
- **SC-006**: With snowball disabled, zero relationship-derived URLs are
  submitted; with it enabled, only candidates meeting the configured good
  hybrid-relevance threshold may submit them.
- **SC-007**: For a fixture batch of ten first-delivery X retrieval failures,
  the system makes X requests for only the first three, releases those three
  through the configured fast-fail DLQ path, safely hands the other seven back
  to the main queue, consumes no later batch, and writes one report with three
  technical retry handles and seven `deferred_for_manual_resume` handles.
- **SC-008**: When one account in a received batch reaches its attempt timeout
  or fails, its delivery is released without an in-process retry wait and the
  other available account groups in that batch continue processing before the
  failed account is retried.
- **SC-009**: A migration rehearsal preserves all eligible source records and
  unfinished queue work, produces exactly one target record per
  company-platform-account identity, and can be rerun without increasing target
  record counts.

## Assumptions

- The operator provides a concise company summary and a curated related-term
  list; the system does not infer these inputs using an LLM.
- Initial business defaults are 10,000 minimum followers, 0.20 minimum hybrid
  relevance, and 0.45 good hybrid-relevance threshold for snowball expansion;
  operators may calibrate them.
- X is the first active platform implementation. The storage and queue contracts
  are platform-aware so additional platforms can be added without creating new
  company-specific collections.
- One shared FIFO queue is provisioned per platform. Each queue uses independent
  account/job message groups; there is no global ordering guarantee.
- X access uses an existing authenticated browser session and is subject to
  markup changes and platform limits.
- Relationship crawl progress is best effort per run; persistent relationship
  evidence and crawl cursors are outside this feature's scope.
- The refresh interval defaults to 24 hours. It applies only to stored eligible
  candidates; ineligible profiles are deliberately not cached.
