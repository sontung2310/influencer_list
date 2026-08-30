# X Influencer Discovery: LocalStack SQS and One-Collection Plan

## Goal

For one company, continually discover potential X influencers, evaluate each candidate independently, and maintain a leaderboard.

```text
MongoDB = permanent company leaderboard data
LocalStack SQS = temporary work queue of X profile URLs
```

Each company has one MongoDB collection, for example:

```text
Database: influencer_discovery
Collection: marketing_eye_candidates
```

The collection stores profile data and latest final score only. It does not store discovery evidence, parent accounts, eligibility outcomes, or score history.

## Design Principles

### Fresh eligible evaluation, no duplicate record

Before a discovery source submits a known X profile, it checks its current
eligible MongoDB document. If `updated_at` is within the 24-hour freshness
interval, it does not submit the URL; otherwise fresh profile data, five recent
posts, and final score replace the previous values in the same MongoDB document.
Ineligible profiles are not stored and are evaluated whenever rediscovered. A
message already in the queue is processed normally, even if its document became
fresh after it was sent.

Within one run, the producer keeps a normalized-URL set and SQS FIFO uses the
run-scoped URL-derived deduplication ID. This prevents repeated queueing when
multiple keywords, public sources, or snowball paths discover the same person.

### Broad discovery, one judgement process

X keyword searches, public articles, mentions, quote targets, and Following
pages are discovery sources only. They all produce the same X profile URL
message and enter the same SQS queue. No source has a separate ranker or
automatic score bonus.

### Operational budgets are not candidate caps

Browser scroll limits, one-worker execution, SQS receive size, and classifier
batch size are safety controls. They may slow work, but they must never delete
URLs already sent to SQS.

## Current Codebase and Cap Changes

The existing project already provides most of the required building blocks:

| Component | Existing location | Use in the new workflow |
| --- | --- | --- |
| X Latest search | x_post_search.py | Discover authors from each configured keyword. |
| Public discovery | discovery.py | Search public articles, filter links, and extract X handles. |
| Profile fetch | browser.py, extractors.py | Fetch and parse public X profile data. |
| Recent-post fetch | x_profile_posts.py | Fetch five authored, non-pinned recent posts and visible engagement. |
| Local embeddings | embeddings.py | Calculate company-summary-to-candidate semantic similarity. |
| Name classifier | local_classifier.py, llm.py | Classify a fetched batch as individual or organisation. |
| Follower/activity/engagement scoring | scoring.py, x_profile_posts.py | Reuse existing deterministic influencer signals. |
| Mongo configuration and JSON output | storage.py | Replace whole-run insertion with candidate upserts; retain JSON export. |

Remove permanent candidate truncation:

```text
public_candidate_cap
total_candidate_cap
detailed_ranking_pool
```

Retain and make explicit browser safety settings:

```text
x_max_scrolls_per_query
x_authors_per_query
SQS_RECEIVE_BATCH_SIZE
PLAYWRIGHT_CONCURRENCY=1
```

If a search reaches a scroll limit, log that exploration was incomplete. Do not
treat that limit as a reason to discard URLs already extracted.


## Inputs

```json
{
  "company_name": "Marketing Eye",
  "company_domain": "marketingeye.com.au",
  "company_summary": "User-supplied summarized company bio.",
  "related_terms": [
    "B2B marketing",
    "marketing strategy",
    "fractional CMO",
    "lead generation",
    "AI marketing"
  ],
  "minimum_followers": 10000,
  "minimum_relevance_score": 0.20,
  "good_hybrid_relevance_threshold": 0.45,
  "snowball_enabled": false
}
```


| Input | Purpose |
| --- | --- |
| --related-terms | Explicit keyword list for X discovery and lexical overlap. |
| --company-summary | User-supplied company bio for semantic similarity. |

No LLM or extra NLP model is used to extract terms from the company summary.

## Workflow

```mermaid
flowchart TD
    I[Company summary + related terms] --> X[X Latest keyword searches]
    I --> PS[Public-search queries]
    PS --> AF[Batch article URL filtering]
    AF --> PA[Fetch qualified public articles]
    X --> U[Normalize X profile URL]
    PA --> U
    U --> Q[LocalStack SQS FIFO queue: profile URL]
    Q --> W[One Playwright worker: receive URL batch]
    W --> F[Fetch each profile and five recent posts sequentially]
    F --> N[Batch name classification]
    N --> E[Eligibility checks]
    E --> R[Independent relevance and final score]
    R --> M[(MongoDB company collection: profile + final score)]
    M --> L[Leaderboard]
    R --> G{Snowball enabled and score good enough?}
    G -- Yes --> SE[Explore mentions, quote targets, and Following URLs]
    SE --> U
```

The queue buffers discovery while one Playwright worker performs X actions one at a time. URLs already sent to SQS survive if the Python process stops.

## Discovery

### X keywords

Run the configured related terms, for example 20 terms, through X Latest search. Convert each discovered handle into a normalized URL such as:

```text
https://x.com/chiefmartec
```

Send the URL to SQS rather than immediately fetching or ranking it.

### Public search

Public search remains a complementary source for specialists that X Latest does not currently surface.

```text
public search queries
  -> collect and deduplicate article URLs
  -> existing batched LLM article-link filter
  -> fetch qualified articles with the one Playwright worker
  -> extract X profile URLs
  -> send URLs to the same SQS queue
```

The article LLM is used only to filter public article links, never to rank influencers.


Public search is processed as a complete lane rather than one article at a time:

```text
run all public-search queries
  -> collect title, snippet, URL, and matched related term
  -> deduplicate by canonical article URL
  -> assign stable IDs to unique articles
  -> call the existing ArticleLinkFilter in batches of 50 URLs/titles
  -> fetch retained articles with the one Playwright worker
  -> extract visible X handles/profile URLs
  -> send each URL to SQS
```

A URL found by several public queries is filtered and fetched once. It can still
contribute only one profile URL message because the URL is normalized before
queueing. If article filtering fails, mark the public lane degraded and continue
X keyword discovery; do not stop the whole pipeline.


### Optional snowball

Snowball is disabled by default:

```text
--enable-snowball
```

When enabled, a candidate expands only when their independently calculated
hybrid topic relevance reaches `good_hybrid_relevance_threshold` (0.45).
Final score does not control snowball expansion.

The worker extracts profile URLs from:

1. Accounts mentioned in relevant recent posts.
2. Outbound quote-post targets in relevant recent posts.
3. Accounts on the candidate's Following page.

Every discovered URL enters the same SQS queue. Parent-account information is not retained.

Following lists can be large. Under the one-collection constraint, Following crawling is best-effort in each run. Every extracted URL is queued, but exact crawl-resume progress is intentionally not stored.

## LocalStack SQS FIFO Queue

Use one FIFO queue per company, for example:

```text
marketing-eye-profile-urls.fifo
```

Run LocalStack with PERSISTENCE=1 and a durable LocalStack volume so queued messages survive LocalStack restarts.

### Message design

The body contains only the normalized X profile URL:

```json
{
  "profile_url": "https://x.com/chiefmartec"
}
```

When sending:

```text
MessageGroupId         = <company-slug>
MessageDeduplicationId = SHA-256(transient run ID + ":" + normalized profile URL)
```

The URL is enough to fetch handle, bio, image URL, followers, following, and five recent posts. Snowball uses the same message shape.
The transient run ID is producer-local, stays out of the message body and
MongoDB, and changes between runs so FIFO's five-minute deduplication window
does not suppress a requested queue delivery; the producer decides whether a
newly discovered eligible profile needs a refresh before it sends the URL.
Existing in-flight messages remain compatible: the URL-only body and company
message group are unchanged, and consumers never validate a deduplication ID.
Only newly sent messages use the transient-run hash.
The company group preserves the sole sequential X-browser worker guarantee.
SQS can still return up to ten messages from that group in a receive batch;
the worker processes browser work one URL at a time before batching only model
work.

### Deduplication

FIFO deduplication prevents duplicate delivery of the same URL within a run's
five-minute deduplication interval. It reduces duplicate messages when several
keywords discover the same URL close together.

It does not provide permanent deduplication. URLs can be sent again in future
runs, which is intentional: the producer submits an eligible record again after
its 24-hour freshness interval.

The producer also keeps an in-memory set of normalized URLs for the current run. MongoDB has a unique profile_url index, so duplicate deliveries update one leaderboard record rather than creating duplicates.

### Consumer, batching, and retries

```text
receive up to 10 SQS URLs
  -> fetch each queued profile one at a time with Playwright
  -> collect successful profiles in memory
  -> run name classification for the batch
  -> apply eligibility and independent scoring
  -> upsert eligible candidate into MongoDB
  -> delete successfully handled SQS messages
```

Initial settings:

```text
Playwright workers:       1
SQS receive batch:        up to 10
Visibility timeout:       15 minutes
Maximum receive attempts: 3
Dead-letter queue:        enabled
```

Do not delete a message before processing succeeds. If the worker stops first, SQS exposes it again after the visibility timeout. Repeated technical failures go to the dead-letter queue.

## One MongoDB Collection

For Marketing Eye:

```text
influencer_discovery.marketing_eye_candidates
```

One document represents one X profile:

```json
{
  "profile_url": "https://x.com/chiefmartec",
  "handle": "chiefmartec",
  "profile": {
    "name": "Scott Brinker",
    "bio": "Analyst and advisor...",
    "profile_img_url": "https://...",
    "followers": 43092,
    "following": 8892,
    "recent_posts": [
      { "text": "...", "created_at": "..." }
    ]
  },
  "latest_final_score": 82,
  "updated_at": "2026-08-21T..."
}
```

Indexes:

```javascript
db.marketing_eye_candidates.createIndex(
  { profile_url: 1 },
  { unique: true }
)

db.marketing_eye_candidates.createIndex(
  { latest_final_score: -1 }
)
```

A later run updates the same profile document with fresh profile data and a new
final score only after its 24-hour freshness interval. Sorting
latest_final_score descending produces the leaderboard.

## Batched Name Classification

SQS carries URL work items, while classification remains batched:

```text
receive 10 URLs
  -> fetch profiles sequentially
  -> collect valid profiles
  -> LocalProfileClassifier.classify_profiles(all valid profiles)
  -> apply labels to those profiles
```

This reuses the current local classifier's efficient batch inference. The model stays loaded for the worker lifetime.

## Eligibility

Apply these checks after profile/post retrieval and batched classification:

1. Profile fetch succeeds.
2. The account is not the requesting company.
3. Name classification does not label it as a company or organisation.
4. Follower count is available and at least 10,000.
5. At least one current-year post is observed.
6. Independent hybrid topic relevance is at or above minimum_relevance_score.

Ineligible messages are deleted after handling and are not added to the leaderboard collection.


The checks have distinct purposes:

| Check | Reason |
| --- | --- |
| Profile is available | A missing page or failed browser extraction is a technical failure, not influencer evidence. |
| Not the requesting company | The company should not rank itself as an influencer candidate. |
| Individual account | Remove brands, publications, products, communities, and organisations. |
| At least 10,000 followers | Apply the chosen minimum reach requirement before ranking. |
| Current-year post | Avoid inactive accounts even if their historic profile is strong. |
| Minimum hybrid relevance | Remove people whose profile and recent content do not match the company. |

A technical fetch failure is retried through SQS. An account that simply fails
the business eligibility rules is acknowledged and deleted from SQS without
being written to the leaderboard collection.


## Independent Topic Relevance

BM25 is removed. Topic relevance is calculated independently for each candidate; it never depends on other candidates or the current SQS batch.

### Lexical overlap

Use the supplied --related-terms list directly. Do not extract phrases from the company summary.

For each candidate, compare every term against:

```text
candidate bio
post 1
post 2
post 3
post 4
post 5
```

Use normalized whole-word/whole-phrase matching. Keep stop words in the exact
phrase shape, but exclude them from word weights and partial-match detection.
Count each remaining normalized word in the number of distinct configured
related terms that contain it, then assign a soft-saturating word weight:

```text
word_weight = 2 * distinct_term_count / (distinct_term_count + 1)
phrase_weight = average word weight in the phrase
```

For each bio or post, count a full term match as `1.0` and a partial
multi-word match as `0.5`. A partial match must include a distinctive word
that appears in only one configured term, so a shared generic word such as
`marketing` does not create partial credit for every phrase. Count each term
at most once per surface. Normalize each surface with a fixed five-point
evidence budget:

```text
surface_score    = min(1, matched term weight / 5)
bio_coverage     = surface score for the bio
post_coverage    = average surface score across available posts (up to five)
post_consistency = matching posts / available posts (up to five)

lexical_overlap =
  45% * bio_coverage
+ 40% * post_coverage
+ 15% * post_consistency
```

A term counts at most once per bio/post, so repetition does not inflate relevance.

### Semantic similarity

Use the existing local MiniLM embedding model:

```text
embedding(company_summary)
  compared with
embedding(candidate bio + five recent posts)
```

This does not use an LLM or add API cost.

### Hybrid relevance

```text
hybrid_topic_relevance =
  60% * lexical_overlap
+ 40% * normalized semantic similarity
```

The hybrid value is independently calculated, stable between 0 and 1, and can be used directly by the minimum-relevance eligibility rule.

## Final Score

Every eligible candidate receives an independent final score using:

```text
topic relevance:    30 points
followers:          30 points
frequently appeared: 5 points
engagement:         20 points
recent activity:    15 points
```

Frequently appeared replaces the current authority label. It is calculated in memory from how often a candidate appears during the current discovery run; it is not stored as evidence.

person_confidence is removed.

After scoring, upsert the profile and latest final score into the single MongoDB collection.

## Existing Code to Reuse and Required Changes

| Area | Reuse | Change |
| --- | --- | --- |
| X Latest discovery | x_post_search.py extraction | Send normalized profile URLs to SQS. |
| Public discovery | DDGS, article parsing, batched article filter | Send extracted X URLs to SQS; remove global candidate truncation. |
| Profile/posts | PlaywrightFetcher, XRecentPostFetcher | One worker; process SQS URLs sequentially. |
| Name classification | Local/optional OpenAI classifier | Classify valid profiles once per SQS batch. |
| Eligibility | Current profile, requester, company-label, follower, activity checks | Add 10,000 follower and independent relevance thresholds. |
| Lexical relevance | Existing exact term_matches_text | Add weighted keyword overlap; remove BM25. |
| Semantic relevance | LocalEmbeddingMatcher | Use company summary as its query. |
| Final score | Follower/activity/engagement logic | Use frequently appeared; remove person confidence. |
| Persistence | Mongo configuration and JSON export | Upsert one company collection; remove Mongo queue/job/event collections. |
| Queue | None | Add LocalStack SQS FIFO producer, consumer, DLQ, and deduplication ID. |
| Snowball | None | Add mention, quote-target, and Following URL extraction behind --enable-snowball. |

## Settings

Remove permanent candidate-pool caps:

```text
public_candidate_cap
total_candidate_cap
detailed_ranking_pool
```

Keep only browser safety budgets such as scroll limits. Reaching one means discovery was incomplete for that run; it must not remove URLs already sent to SQS.

Add settings:

```text
COMPANY_SUMMARY=
SQS_ENDPOINT_URL=http://localhost:4566
SQS_QUEUE_NAME=marketing-eye-profile-urls.fifo
SQS_VISIBILITY_TIMEOUT_SECONDS=900
SQS_RECEIVE_BATCH_SIZE=10
MINIMUM_FOLLOWERS=10000
MINIMUM_RELEVANCE_SCORE=0.20
ENABLE_SNOWBALL=false
GOOD_HYBRID_RELEVANCE_THRESHOLD=0.45
PLAYWRIGHT_CONCURRENCY=1
```

## Implementation Order

1. Add --company-summary and retain --related-terms.
2. Replace BM25 with deterministic lexical overlap.
3. Use company summary for local semantic similarity.
4. Remove person confidence and replace authority with frequently appeared.
5. Add one MongoDB candidate collection and its indexes.
6. Add LocalStack SQS FIFO setup, producer, consumer, retries, and dead-letter queue.
7. Process SQS batches with one sequential Playwright worker and batched classification.
8. Add --enable-snowball for mentions, quote targets, and Following URLs.

## Constraints

- FIFO SQS deduplication is temporary. MongoDB's unique profile URL index remains necessary.
- One Playwright worker is safest for the X session but slower.
- No discovery evidence or eligibility history is retained after processing.
- Following-list crawl progress is not exactly resumable without additional stored state.
- Rediscovered eligible URLs are evaluated again only after the 24-hour
  freshness interval; ineligible URLs are not stored and are evaluated whenever
  rediscovered.


## Run Reporting and Operational Checks

Every run should log an operational summary even though the permanent candidate
collection does not retain discovery evidence or rejection history.

```text
X keyword terms completed
public-search URLs collected and retained
URLs sent to SQS
duplicate URLs skipped in the current producer run
SQS messages received, deleted, retried, and sent to DLQ
profiles fetched successfully
profiles passing eligibility
profiles written/updated in MongoDB
snowball URLs generated when enabled
queue depth at the end of the run
```

These are logs or run output only. They do not change the simple candidate
document schema.

## Testing Plan

Most testing should avoid a live X session.

### Unit tests

1. Normalizing several forms of one X URL produces one canonical URL.
2. The same canonical URL produces the same FIFO deduplication hash within one
   transient run and a different hash after `begin_run()`.
3. Lexical overlap gives stable 0-to-1 values for bio and five-post inputs.
4. Multi-word related terms receive the intended phrase weight.
5. The company summary is passed only to semantic similarity.
6. A candidate below 10,000 followers is not written to MongoDB.
7. A company-labelled account is not written to MongoDB.
8. A successful Mongo upsert updates, rather than duplicates, an existing URL.
9. A recently updated eligible candidate is not submitted by a discovery
   source; a stale candidate is submitted and refreshed.
10. SQS messages are deleted only after successful processing.
11. A failed message becomes eligible for retry and eventually reaches the DLQ.

### Fixture-based browser tests

Use saved X-like HTML fixtures for:

- search results that expose profile URLs;
- profiles with follower counts and bios;
- recent authored posts;
- mention extraction;
- quote-card target extraction;
- Following-page handle extraction;
- missing DOM fields or changed X markup.

A parser failure must not crash the consumer loop.

## Rollout Plan

### Phase 1: Independent ranking without SQS

Implement company-summary semantic similarity, keyword lexical overlap, revised
eligibility, and revised final score against the current synchronous pipeline.
Verify that the new relevance scores look sensible on saved output.

### Phase 2: One MongoDB collection and SQS consumer

Create the company candidate collection/indexes. Add LocalStack SQS FIFO,
visibility timeout, DLQ, producer, consumer, and one-worker operation. Verify
that a stopped consumer leaves URLs available for later retry.

### Phase 3: Move all discovery sources to SQS

Route X keyword and public-article URLs through the queue. Remove only global
candidate truncation; retain browser safety limits and batching.

### Phase 4: Snowball

Add the feature flag, mention extraction, quote-target extraction, and Following
page extraction. Keep it off by default until the base queue and relevance
pipeline are stable.
