# Persistent, Company-Specific X Influencer Discovery Plan

## 1. Objective

For one company, build a discovery pipeline that continually finds as many
plausible X influencer candidates as possible, while applying the **existing**
ranking pipeline to decide which candidates are good.

The pipeline must avoid two common failures:

1. Reprocessing the same handle many times inside one exploration run because
   it was found by several keywords or graph paths.
2. Treating a person as irrelevant to Company C merely because they were
   already evaluated for Company B.

The company is the unit of evaluation. The same X handle can have different
evidence, relevance, and score for different companies.

## 2. Core Principles

### 2.1 Discovery is broad; judgement is shared

Keyword searches, mentions, quote-posts, public lists, and (later) social
graph lists are only ways to discover a handle. They do not each receive their
own ranker.

Every discovered handle enters the same company-specific pipeline:

```text
discover handle
  -> normalize and deduplicate for this company/run
  -> fetch profile and recent posts
  -> existing eligibility checks
  -> existing soft ranking / processing priority
  -> existing BM25 + semantic + influencer score breakdown
  -> persist result
```

The existing final score remains the authority for deciding whether a person is
strong enough to be used for graph expansion. There is no `seed_score`.

### 2.2 Candidate separation is company-specific

`@person_a` may be a strong influencer for Company B but weak for Company C.
Therefore candidate data is keyed by:

```text
(company_id, platform, normalized_handle)
```

not by handle alone.

For example:

```text
Company B + X + person_a -> score 86 for Company B's terms
Company C + X + person_a -> score 42 for Company C's terms
```

Both records must exist independently.

### 2.3 Deduplicate within a run, not permanently across runs

The intended behaviour is:

```text
Same run:
  A handle found by five keywords and three graph paths -> one candidate job.

Future run:
  A handle found again -> update evidence and allow a new evaluation.
```

The database is a history and operational queue. It is not a permanent
blacklist of previously seen handles.

### 2.4 Persistent queue, not a one-shot capped batch

The system should collect all discovered candidates and persist them. It may
process them slowly because Playwright/X browsing is rate-limited, but it must
not silently discard candidates merely because the current run has already
seen a fixed number.

Processing limits are permitted as operational budgets; candidate caps are not.

For example, a run may process 200 profiles, then leave 800 safely queued for
later. This is different from taking only the first 200 and losing the other
800.

## 3. Current Codebase: Relevant Starting Point

The current implementation already provides the main components:

| Current component | Location | Existing responsibility |
| --- | --- | --- |
| X keyword discovery | `x_influencer_discovery/x_post_search.py` | Authenticated Playwright search of X Latest posts. |
| Profile extraction | `x_influencer_discovery/browser.py`, `extractors.py` | Fetch and parse a public X profile. |
| Recent-post extraction | `x_influencer_discovery/x_profile_posts.py` | Read recent non-pinned posts and visible engagement. |
| Candidate/evidence model | `x_influencer_discovery/discovery.py`, `models.py` | Merge a handle's discovery evidence. |
| Existing scoring | `x_influencer_discovery/pipeline.py`, `scoring.py` | Soft priority, then BM25, local semantic relevance, follower/activity/engagement/person confidence. |
| Persistence | `x_influencer_discovery/storage.py` | Save JSON and optionally write a whole run to MongoDB. |

The current settings contain discovery/final-ranking caps, including:

```text
x_topic_query_count = 6
x_authors_per_query = 20
public_candidate_cap = 240
total_candidate_cap = 360
detailed_ranking_pool = 50
```

Those make sense for a short synchronous run, but they prevent discovery from
compounding. The persistent-queue implementation will replace them as final
truncation points.

## 4. Scope of the First Version

Build only for one company and X, using the existing authenticated Playwright
browser session. Do not introduce the X API as a dependency.

Initial discovery sources:

1. Existing X Latest keyword search.
2. Existing public web/list discovery, if retained.
3. Mentions in relevant recent posts from already-qualified candidates.
4. Quote-post relationships in relevant recent posts from already-qualified
   candidates.

Explicitly out of scope for the first version:

- Crawling complete follower lists.
- Crawling complete following lists.
- A new seed score or a second ranking model.
- LLM-based judgement of who is a seed.
- Multi-company scheduling or cross-company profile caching.

## 5. Company Configuration

Create one configuration document or file for the first company. It should
contain business context and discovery terms only; it must not contain manual
lists of preferred influencer handles.

Example:

```json
{
  "company_id": "robotic-marketer",
  "company_name": "Robotic Marketer",
  "company_domain": "roboticmarketer.com",
  "platform": "X",
  "field": "Martech",
  "related_terms": [
    "marketing technology",
    "marketing automation",
    "AI marketing",
    "B2B marketing",
    "demand generation",
    "marketing operations",
    "growth marketing",
    "customer data platform",
    "CRM",
    "go-to-market",
    "marketing strategy",
    "digital marketing",
    "content marketing",
    "brand strategy",
    "marketing analytics",
    "marketing leadership",
    "CMO",
    "marketing newsletter",
    "marketing podcast",
    "marketing trends"
  ],
  "graph_expansion_min_total": 70
}
```

The terms should later be managed in the application/database, rather than
being hard-coded in Python.

### 5.1 Keyword groups

The list should deliberately cover different routes into the same audience:

| Group | Purpose | Example terms |
| --- | --- | --- |
| Core field | Direct experts | Martech, marketing technology, marketing automation |
| Buyer role | People the company wants to influence | CMO, demand generation, marketing operations |
| Problems | Practitioners who discuss the pain being solved | lead generation, campaign performance, content operations |
| Adjacent expertise | Strong relevant neighbours who may not use the core label | B2B SaaS, AI marketing, CRM, CDP |
| Creator intent | People who actively publish expertise | marketing newsletter, marketing podcast, marketing playbook |

This broadens recall without making the ranking rules looser.

## 6. Persistent Data Design

MongoDB is the natural initial persistence option because it is already
optional in the project. Local JSON remains useful as a run export, but it is
not sufficient for queue claims and run history.

### 6.1 `company_candidates`

One document per handle per company.

```javascript
{
  _id: ObjectId,
  company_id: "robotic-marketer",
  platform: "X",
  normalized_handle: "chiefmartec",
  handle: "chiefmartec",

  status: "queued", // queued | processing | ranked | rejected | failed
  first_seen_at: ISODate,
  last_seen_at: ISODate,
  last_run_id: "run_...",
  last_ranked_at: ISODate,

  matched_terms: ["Martech", "marketing automation"],
  discovery_methods: ["x_keyword", "graph_mention"],
  graph_parent_handles: ["another_creator"],
  discovery_evidence: [/* CandidateEvidence-like records */],

  latest_profile: {/* serialised XProfile */},
  latest_recent_posts: [/* visible recent X posts */],
  latest_score_breakdown: {
    topic_relevance: 31,
    authority: 8,
    followers: 14,
    recent_activity: 8,
    engagement: 4,
    person_confidence: 5,
    total: 70
  },
  latest_rank: 12,
  latest_outcome: "ranked", // ranked | rejected + rejection reason
  rejection_reason: null,

  processing: {
    claimed_by: null,
    claimed_at: null,
    attempts: 1,
    last_error: null
  }
}
```

Required indexes:

```javascript
db.company_candidates.createIndex(
  { company_id: 1, platform: 1, normalized_handle: 1 },
  { unique: true }
)

db.company_candidates.createIndex(
  { company_id: 1, status: 1, last_seen_at: 1 }
)

db.company_candidates.createIndex(
  { company_id: 1, "latest_score_breakdown.total": -1 }
)
```

### 6.2 `company_runs`

One record per exploration invocation.

```javascript
{
  run_id: "run_2026_08_20_...",
  company_id: "robotic-marketer",
  started_at: ISODate,
  completed_at: ISODate,
  configuration_snapshot: {/* company terms and thresholds */},
  status: "running", // running | completed | failed
  summary: {
    keyword_queries_completed: 20,
    handles_discovered: 0,
    handles_new_to_this_run: 0,
    duplicates_in_run: 0,
    graph_handles_discovered: 0,
    candidates_processed: 0,
    ranked: 0,
    rejected: 0,
    failed: 0,
    queue_remaining: 0
  }
}
```

### 6.3 `company_candidate_events`

Append-only event records make the pipeline explainable and measurable.

```javascript
{
  company_id: "robotic-marketer",
  run_id: "run_...",
  normalized_handle: "examplecreator",
  event_type: "discovered", // discovered | queued | claimed | ranked | rejected | graph_expanded
  occurred_at: ISODate,
  payload: {
    discovery_method: "graph_mention",
    parent_handle: "chiefmartec",
    source_post_url: "https://x.com/.../status/..."
  }
}
```

This collection is valuable because it answers *why* a candidate entered the
pipeline and which discovery lanes produce useful people.

## 7. Queue Semantics

### 7.1 Enqueue a discovered handle

Every source emits a normalized handle plus evidence. The enqueue operation
must be an upsert using the company-specific unique key.

```text
if candidate does not exist for this company:
  create it with status = queued

if candidate exists:
  merge evidence, discovery method, terms, and last_seen_at
  make it eligible for this run's fresh evaluation
```

The current run maintains an in-memory `seen_handles` set to prevent duplicated
enqueue attempts, but the unique database index remains the concurrency-safe
backstop.

### 7.2 Claim work atomically

The worker claims exactly one record at a time:

```text
find one queued candidate for the company
sort by existing processing priority / age
atomically set status = processing and claimed_at = now
```

Never fetch a list and mark it later; two workers could otherwise process the
same handle.

### 7.3 Recover from browser failures

If a worker exits or a browser operation hangs:

```text
processing candidate older than timeout -> return to queued
increment attempts
record error
```

After a small number of repeated technical failures, use `failed` rather than
`rejected`. A technical failure is not evidence that an account is a bad
influencer.

### 7.4 Fresh evaluation in a later run

At the start of a new company run, previously seen candidates may be put back
into the current evaluation flow when encountered again. Their new result
overwrites `latest_*` fields but prior events and score snapshots remain
available in history.

An optional future optimisation is to skip profile refetching only when the
record is very fresh. That is an efficiency optimisation, not a permanent
deduplication policy, and should not be implemented until the basic flow works.

## 8. Discovery Flow

### 8.1 Keyword discovery

For each company term:

1. Build the existing X Latest query.
2. Scrape visible author/post records with Playwright.
3. Normalize every author handle.
4. Attach an `x_keyword` evidence record.
5. Enqueue the handle for this company.

Example evidence:

```json
{
  "type": "x_post",
  "discovery_method": "x_keyword",
  "query": "marketing automation",
  "post_url": "https://x.com/example/status/123",
  "posted_at": "2026-08-20T01:00:00Z",
  "text": "...",
  "likes": 250,
  "reposts": 24,
  "replies": 12,
  "views": 12000
}
```

The current `min_faves:200` query filter should be made configurable. It is a
discovery heuristic, not a proof that an account is influential. A high value
can miss credible niche experts; a low value increases queue volume. Begin by
recording the value used per run so its impact can be measured.

### 8.2 Public web/list discovery

The existing public-search lane can remain as a complementary source because
it finds established people whom X's latest search does not surface. It should
also enqueue all extracted handles rather than stop at `public_candidate_cap`.

Use evidence fields already present in `CandidateEvidence`:

```text
source URL
source domain
source title
source rank
matched company term
```

### 8.3 Graph expansion: the first implementation

Do not calculate any new seed score.

An account is eligible to expand only when its latest **existing final score**
passes the configured company threshold:

```text
latest_score_breakdown.total >= graph_expansion_min_total
```

Alternative policy if preferred later:

```text
expand only accounts in the current run's final top N
```

The initial implementation should use the score threshold because it allows
more than the displayed top N to contribute graph discovery without creating a
new scoring system.

#### Mention expansion

For each eligible parent account:

1. Use its existing recent-post sample.
2. Keep only posts matching at least one company term using existing
   `text_matches_query` logic.
3. Extract `@handle` mentions from post text or the X post DOM.
4. Ignore the parent itself and invalid handles.
5. Enqueue every mentioned handle with graph evidence.

```json
{
  "type": "x_graph_mention",
  "discovery_method": "graph_mention",
  "parent_handle": "qualified_parent",
  "parent_final_score": 78,
  "source_post_url": "https://x.com/qualified_parent/status/123",
  "text": "Relevant post that mentions @new_candidate"
}
```

#### Quote-post expansion

For each eligible parent account, inspect its relevant posts for quote-post
relationships. Save the relationship that can be observed reliably in the X
DOM:

- Parent quotes another author: discover the quoted author.
- A parent post is quoted by another author: this requires visiting the post's
  quote-post view and should be a later incremental addition.

The first version only needs outbound quote targets. It is cheaper, avoids
large result sets, and fits naturally into timeline scraping.

### 8.4 Why follower/following lists are deferred

Playwright can navigate public X follower/following surfaces when access is
available, but exhaustive crawling is a poor first feature:

- Lists can be extremely large.
- Relevance is weak: people follow friends, celebrities, and unrelated topics.
- Many scrolls increase latency and the chance of X session restrictions.
- The visual/DOM structure is likely more fragile than timeline extraction.

Only add a small, sampled following/follower expansion after the run metrics
show that mention and quote discovery do not produce enough qualified handles.

## 9. Processing and Ranking Flow

The worker applies existing logic to every claimed candidate:

```text
claim queued candidate
  -> fetch X profile
  -> fetch available recent non-pinned posts
  -> existing account/person validation
  -> existing followers and current-year activity checks
  -> existing soft priority where required
  -> existing BM25 + local semantic relevance
  -> existing follower, activity, engagement, authority and person-confidence points
  -> persist final score or rejection reason
```

No source receives a bonus merely for being graph-derived. Graph parentage is
stored as evidence only.

### 9.1 Existing final ranking components

The current final score is composed of:

```text
topic relevance
authority
followers
recent activity
engagement
person confidence
```

Topic relevance is already based on BM25 plus local semantic similarity over
the profile bio and recent post sample. Current safeguards already prevent one
matching post from being treated as proof of expertise. Those safeguards are
especially important for graph-discovered candidates and should be retained.

### 9.2 Existing soft rank

`_soft_rank` is already in the codebase. It can prioritize which candidate to
process next when the queue is large, but it must never cause lower-priority
candidates to be deleted or ignored.

Suggested processing order:

1. New graph candidates from highly ranked parents.
2. New keyword candidates with the strongest visible post evidence.
3. Remaining queued candidates, oldest first.
4. Retryable technical failures.

This is scheduling, not final judgement.

## 10. Changes by File

| File | Planned change |
| --- | --- |
| `config.py` | Add configurable keyword count, per-query collection settings, queue worker settings, and graph expansion final-score threshold. Avoid fixed global candidate caps. |
| `models.py` | Add explicit discovery-method and graph-parent fields to candidate evidence, or keep them as flexible evidence payload fields. |
| `storage.py` | Add Mongo repository operations: create run, upsert/enqueue candidate, atomically claim candidate, persist outcome, record event, recover stale claims. Keep existing JSON save. |
| `pipeline.py` | Split into discovery/enqueue and worker/ranking phases. Remove caps as permanent truncation. Persist intermediate outcomes. Trigger graph expansion after a candidate receives its existing final score. |
| `x_post_search.py` | Keep keyword extraction. Make term count and author/page collection configurable. |
| `x_profile_posts.py` | Add reliable extraction hooks for mentioned handles and outbound quote targets from relevant recent posts. |
| `x_connections.py` (new) | Isolate graph parsing/normalization and graph-evidence construction from browser mechanics. |
| `__main__.py` | Add commands such as `run-discovery`, `process-queue`, and `run-company`; preserve current one-command flow for compatibility. |
| `tests/` | Add pure unit tests for queue semantics, evidence merging, connection extraction, and re-evaluation across runs. |

## 11. Recommended Commands

The final command shape can be discussed, but separating discovery from queue
processing makes failures and retries far easier to manage.

```bash
# Create a run, execute keyword/public discovery, and enqueue every handle.
python -m x_influencer_discovery run-discovery --company robotic-marketer

# Process queued records in a safe Playwright-sized batch.
python -m x_influencer_discovery process-queue --company robotic-marketer --max-candidates 200

# Convenience command: run discovery, then process a configured batch.
python -m x_influencer_discovery run-company --company robotic-marketer --max-candidates 200

# Export the latest company ranking to JSON.
python -m x_influencer_discovery export --company robotic-marketer --limit 50
```

`--max-candidates` is an operational run budget. It must not delete or discard
unprocessed candidates; they remain queued.

## 12. Metrics and Run Report

Every run should produce a summary separate from the top-influencer output.

```text
Run identity
  run ID, company, start/end time, term/configuration snapshot

Discovery
  queries completed
  raw discovered handles
  unique handles in this run
  duplicate sightings in this run
  candidate counts by keyword and discovery method

Queue
  queue size at start
  claimed/processed
  queue remaining
  stale claims recovered
  technical failures/retries

Eligibility and ranking
  profiles fetched successfully
  rejected by each existing rejection reason
  ranked candidates
  count above graph-expansion threshold

Graph quality
  graph candidates discovered from mentions
  graph candidates discovered from quotes
  graph candidates that pass the existing final threshold
  conversion rate by parent handle and discovery method
```

The most useful metric is not total discovered handles. It is:

```text
qualified candidates / candidates processed
```

reported separately for keyword, public-list, graph-mention, and graph-quote
sources. This tells us whether a discovery method adds quality rather than only
noise.

## 13. Testing Plan

Browser automation should be kept behind small, testable extractors. Most tests
must run without network access or a real X account.

### Unit tests

1. A handle seen through multiple terms in one run creates one candidate and
   retains all evidence.
2. The same handle for two company IDs creates two independent candidates.
3. A candidate seen in a future run is eligible for fresh processing.
4. Queue claim is atomic: a second worker cannot claim the same record.
5. A stale `processing` claim becomes `queued` again.
6. Mention extraction normalizes valid handles and excludes the parent.
7. Quote extraction builds the expected graph evidence.
8. Graph-discovered candidates pass through the same scoring function as
   keyword-discovered candidates.
9. A graph parent contributes no direct score bonus to its child.

### Integration tests with fixtures

Use saved X-like HTML fixtures to test:

- Keyword result extraction.
- Timeline posts with mentions.
- Timeline posts with quote cards.
- Missing/changed DOM elements without pipeline failure.

### Manual browser validation

Before enabling graph discovery in production, validate selectors against a
small sample of accounts in the authenticated Playwright session. Confirm that
the extracted handle and source post URL correspond to the visible X UI.

## 14. Rollout Phases

### Phase 1: Persist candidates and remove loss-inducing caps

Deliverables:

- Company configuration for one company.
- Mongo collections/indexes and queue repository.
- Keyword/public discovery enqueues every discovered handle.
- Worker processes queue items with the current ranking implementation.
- Run reporting and tests for company/run deduplication.

Success condition:

```text
Every discovered handle is either queued, processed, rejected with a recorded
reason, or marked as a recoverable technical failure. No candidate is silently
dropped because a pool limit was reached.
```

### Phase 2: Mention graph discovery

Deliverables:

- Existing-final-score threshold configuration.
- Mention extraction from relevant recent posts of qualified candidates.
- Graph evidence, queue insertion, events, and graph metrics.

Success condition:

```text
Mention-derived handles can be traced to a parent account and source post, and
are evaluated by exactly the same existing ranking pipeline.
```

### Phase 3: Outbound quote-post discovery

Deliverables:

- Quote target extraction from qualified candidates' relevant recent posts.
- Same evidence/queue/ranking path as mentions.

Success condition:

```text
Quote-derived candidates have measurable qualified-candidate conversion, or
the metrics clearly show that this source should be disabled.
```

### Phase 4: Optimise based on evidence

Review the run reports before adding larger graph surfaces. Possible next
changes include:

- Tune keyword groups and the existing X search query filter.
- Adjust the existing final-score expansion threshold.
- Add sampled following/follower discovery for only the best graph parents.
- Cache fresh profiles as an optimisation while still allowing re-evaluation in
  later runs.

## 15. Risks and Controls

| Risk | Control |
| --- | --- |
| X UI/DOM changes | Keep selectors and parsing isolated; record failures; continue queue processing. |
| Login/session restrictions | Use existing session support, conservative concurrency, randomized pacing, retries, and operational queue recovery. |
| Very large candidate volume | Persist all candidates; process under a budget; never drop remaining work. |
| Graph noise | Start only from candidates above the existing final score threshold; collect mentions/quotes only from relevant posts; rank children normally. |
| One viral keyword post creates poor candidates | Retain existing sustained-relevance safeguards in the final BM25/semantic scoring. |
| Duplicate candidates | In-run set plus unique database index and atomic upserts. |
| Candidate appropriate for another company but not this one | Company-specific candidate identity and company-specific scores/evidence. |
| Browser failure mislabelled as low quality | Use `failed` separately from `rejected`; preserve retry path. |

## 16. Decisions to Confirm Before Implementation

1. **Graph-expansion rule:** start with `latest final score >= 70`, or expand
   only the current final top N?
2. **Processing budget:** how many profiles should one run process before
   leaving the remainder queued? A safe initial value is 100–200.
3. **MongoDB:** confirm that MongoDB will be the persistent queue database for
   the first version, rather than local JSON/SQLite.
4. **Keyword search:** retain the current `min_faves:200` default, or make it
   lower for higher recall and accept a larger queue?

## 17. Final Design Rule

```text
The source that discovers a handle may change.
The company-specific ranking pipeline that judges the handle must not.
```

This design increases discovery recall while keeping the system understandable,
auditable, and aligned with the scores that already exist.
