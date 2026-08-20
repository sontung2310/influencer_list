# Influencer Discovery Improvement Plan

## Objective

Given a company and a field/topic, return people on X that the company should
follow. A recommended person must be:

- relevant to the company's field;
- an individual, not a company, agency, or generic keyword account;
- active on X during the current calendar year;
- credible through followers and engagement; and
- accompanied by evidence explaining why they were recommended.

Example input:

```json
{
  "company_name": "Marketing Eye",
  "company_domain": "marketingeye.com.au",
  "field": "Marketing",
  "limit": 10
}
```

`field` is the relevance input. English/global is the default. Company name and
domain identify the requester and can be used to exclude the requesting company
itself. They do not otherwise alter topic
relevance. All types of individual people are eligible, including creators,
consultants, executives, founders, academics, and journalists.

## Why the Current Workflow Produces Weak Results

The current pipeline is profile-first:

```text
X People Search + public list pages
→ handles
→ first 80 profiles
→ profile filters
→ ranking
```

This has four material problems:

1. X People Search matches profile text, so broad fields such as `Marketing`
   return many companies, agencies, and keyword-stuffed accounts.
2. Public pages are reduced to unordered handles. Their list rank, display
   name, bio, and source quality are discarded.
3. A fixed profile-fetch pool can exclude strong candidates before they are
   evaluated.
4. The pipeline records final results but cannot fully explain why a known
   person was not selected.

## Target Workflow

```text
Company + field
→ build topic brief and search queries
→ discover candidates from six X post queries and six DDGS public queries
→ retain source evidence for every candidate
→ stop gathering at 360 deduplicated candidates
→ fetch X profile and recent posts
→ apply eligibility rules
→ inexpensive soft-rank of eligible people
→ detailed BM25 + semantic rank of the top 50
→ return ranked recommendations + result evidence
```

### 1. Build a Topic Brief

Create a small structured brief from the input:

```json
{
  "field": "Marketing",
  "core_terms": ["marketing"],
  "related_terms": ["brand strategy", "content marketing", "growth marketing"],
  "language": "en"
}
```

Initially, accept user-supplied related terms. Later, add an optional reviewable
query-expansion step. Store the exact brief in every run so results can be
reproduced and evaluated.

### 2. Make X Post Discovery the Primary X Source

Do not use X People Search as the default candidate source. Its broad profile
matching produces too many organisations and keyword-stuffed accounts. Search
the X **Latest posts** surface with authenticated Playwright instead.

For each topic query, search X posts rather than profiles. Collect post authors,
deduplicate them, and retain the matching post evidence.

Example query family for a Marketing run:

```text
"marketing" -is:retweet lang:en
"brand strategy" -is:retweet lang:en
"content marketing" -is:retweet lang:en
"growth marketing" -is:retweet lang:en
```

Use the field plus all five related terms. Each query may contribute at most 20
unique authors and includes `min_faves:200`. Scroll until 20 unique authors have been collected or 8 scrolls
have completed, whichever happens first. Both values must be configurable:

```text
X_TOPIC_QUERY_COUNT=6
X_AUTHORS_PER_QUERY=20
X_MAX_SCROLLS_PER_QUERY=8
```

Do not use `min_faves:200`. Engagement is a ranking signal, not a discovery
gate. The Playwright implementation remains the only supported X integration;
the plan does not require or provide an X API path.

Each candidate should retain:

- handle and display name, if available;
- matching post URLs, timestamps, text snippets, and public metrics;
- number of distinct matching posts;
- which query or queries found them; and
- whether the evidence is current-year content.

Implement authenticated Playwright automation of X's **Latest** post-search
interface behind a dedicated adapter because the UI can change.

### 3. Keep Public Curated Lists as a Second Discovery Source

Public lists such as Feedspot are valuable candidate sources, but are not final
truth. They should contribute candidate evidence, not simply raw handles.

Use the same four underlying topic terms as X, translated into a public-search
template:

```text
top 40 {topic_term} influencers on X
```

Each DDGS query may contribute at most 40 unique handles. Collect article links
for all six terms first, then retrieve those articles and extract handles. After
cross-source deduplication, the entire run is capped at 360 candidates:

```text
PUBLIC_QUERY_COUNT=6
PUBLIC_CANDIDATES_PER_QUERY=40
TOTAL_DEDUPLICATED_CANDIDATE_CAP=360
```

Extract structured evidence per list item:

```json
{
  "handle": "annhandley",
  "source_url": "https://x.feedspot.com/marketing_twitter_influencers/",
  "source_domain": "x.feedspot.com",
  "source_type": "ranked_public_list",
  "source_rank": 12,
  "source_name": "Ann Handley",
  "source_bio": "Author. Marketer..."
}
```

For unranked articles, use the order of appearance as a weak rank. Preserve
source title, date when available, and the text surrounding the profile link.

## Candidate Evidence Model

Replace the current `Candidate(handle, discovery_sources)` model with evidence
records. A candidate may have many pieces of evidence.

```json
{
  "handle": "example",
  "evidence": [
    {
      "type": "x_post",
      "query": "content marketing",
      "post_url": "...",
      "posted_at": "2026-08-19T...Z",
      "likes": 240,
      "reposts": 31
    },
    {
      "type": "ranked_public_list",
      "source_domain": "x.feedspot.com",
      "source_rank": 12
    }
  ]
}
```

This model makes every recommendation and exclusion traceable.

## Candidate Pool Limits

Candidate gathering has eight balanced query lanes:

| Search surface | Queries | Maximum candidates/query | Maximum before cross-source deduplication |
|---|---:|---:|---:|
| X Latest post search | 6 | 20 authors | 120 |
| DDGS public search | 6 | 40 handles | 240 |

The run stops at 360 deduplicated handles. A handle found by several queries or
sources remains one candidate with several evidence records. Handle order is
only a stable tie-breaker; it is never a quality signal.

## Eligibility Rules

Eligibility should be clear, narrow, and recorded per candidate.

Hard exclusions:

1. Profile cannot be fetched or validated.
2. Account is confidently classified as a company/organisation.
3. Follower count is unavailable.
4. No observable X post in the current calendar year.

Run account classification in batches. For the bundled classifier,
`residential` means person and `non_residential` means company. Company accounts
are not eligible. Unknown classifications must be recorded rather than silently
converted into confident company labels.

Do **not** automatically exclude a person for:

- low engagement in the small sampled timeline;
- a stale average across their last few posts;
- a follow-back ratio; or
- a weak profile bio.

Those are ranking signals or confidence penalties, not proof that the person is
unsuitable.

Validate profile and current-year activity for the complete deduplicated pool
before Pass 1. Do not infer inactivity from a candidate merely being outside
the final top-50 detailed-ranking shortlist.

## Ranking Model

Rank only eligible people. Use a 100-point score that matches the goal of
finding valuable accounts for a company to follow.

| Component | Points | Evidence |
|---|---:|---|
| Field relevance | 35 | Topic posts, profile bio, and semantic similarity |
| Current activity | 15 | Number and freshness of current-year topic posts |
| Engagement quality | 20 | Engagement per follower and absolute engagement on topic posts |
| Audience reach | 15 | Log-scaled follower count |
| Independent source support | 10 | Multiple credible sources / strong list rank |
| Person-confidence adjustment | 5 | Confidence of the account-type decision |

Key principles:

- Topic posts should weigh more than merely mentioning the field in a bio.
- Engagement rate should matter more than raw engagement alone, so a smaller
  specialist can compete with a large celebrity.
- Follower count should be log-scaled to prevent very large accounts from
  automatically winning.
- Public-list placement is supporting evidence, not a replacement for current
  X activity.

The output must show every score component and its evidence.

### Two-Pass Ranking

After eligibility validation, use two ranking passes.

Pass 1 is inexpensive and ranks the full eligible pool using:

```text
follower reach
engagement quality
independent source support
public-list rank
number of matching topic posts
```

Keep 25 public-supported candidates and 25 X-discovered candidates from Pass 1.
If one side has fewer than 25 eligible candidates, fill the remaining positions
from the other side. Fetch each shortlisted profile's five most recent authored,
non-pinned posts before Pass 2.

Pass 2 applies the full weighted ranking model to those 50. Field relevance is
a hybrid of BM25 lexical relevance and semantic similarity across recent posts
and the profile bio. Recent topic posts have more weight than profile bio text.
Run embedding inference in batches of exactly 32 by default:

```text
DETAILED_RANKING_POOL=50
EMBEDDING_BATCH_SIZE=32
```

Return the requested top N after Pass 2 with result-level score and source evidence.

## Output Storage

Persist only the public result document. Do not include a run-level `audit` object.

```text
result
├── query, platform, generated_at
└── results: top N with profile, recent posts, evidence, and score breakdown
```

## Delivery Phases

### Phase 1 — Candidate Evidence

- Preserve public-source rank, list metadata, and appearance order.
- Add six X lanes capped at 20 and six public lanes capped at 40, with a 360-total limit.
- Keep the existing profile and recent-post fetchers.
- Add tests covering Feedspot-style ranked list extraction and source quotas.

Success criteria:

- No X query contributes more than 20 authors, no public query contributes more
  than 40 handles, and no run exceeds 360
  deduplicated handles.

### Phase 2 — Playwright X Post-Based Candidate Discovery

- Add an authenticated Playwright `x_post_search` adapter for X Latest search.
- Use `min_faves:200` and stop each query at 20 unique authors or 8 scrolls.
- Aggregate topic-post evidence by author.
- Add post-based relevance and engagement signals to the ranking model.

Success criteria:

- Most first-batch candidates come from people who have authored relevant
  current-year posts.
- Company accounts are materially reduced before profile validation.

### Phase 3 — Two-Pass Ranking and Evaluation

- Implement the inexpensive full-pool rank and detailed top-50 rank.
- Add BM25 plus batched semantic relevance with embedding batch size 32.
- Compare runs against a curated evaluation set of company/topic requests.
- Track precision at N, number of eligible people, source diversity, and
  runtime/cost.

Success criteria:

- A request for 10 normally yields at least 10 qualified results when the
  available candidate pool supports it.
- Results are explainable and consistently stronger than People Search alone.

## Recommended First Implementation

Start with Phase 1 and one part of Phase 2:

1. Implement structured ranked-list extraction for public sources.
2. Implement six X and six DDGS query lanes with a 360-candidate global cap.
3. Add X Latest post-search author discovery using the existing authenticated
   Playwright session.
4. Implement a 25-public/25-X shortlist and fetch five recent non-pinned posts.
5. Implement BM25 + semantic detailed ranking without a run-level audit object.

This delivers a large, balanced candidate pool and an explainable final ranking
without introducing an X API dependency or requester-company website analysis.
