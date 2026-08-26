# Data Model: Platform-Aware Influencer Discovery

## Permanent MongoDB Data

All companies and platforms use one collection:

```text
influencer_discovery.influencer_candidates
```

One document represents one company-platform-account relationship. The same
platform account may therefore appear in multiple documents when it is relevant
to multiple companies.

```json
{
  "company_id": "company_marketing_eye",
  "company_name": "Marketing Eye",
  "platform": "x",
  "account": {
    "account_id": "123456789",
    "handle": "chiefmartec",
    "profile_url": "https://x.com/chiefmartec"
  },
  "profile": {
    "display_name": "Scott Brinker",
    "bio": "Analyst and advisor...",
    "avatar_url": "https://...",
    "followers": 43092,
    "following": 8892
  },
  "platform_data": {
    "verified": true,
    "recent_posts": [
      {"text": "...", "posted_at": "2026-08-20T00:00:00Z"}
    ]
  },
  "evaluation": {
    "status": "eligible",
    "latest_final_score": 82,
    "score_breakdown": {
      "topic_relevance": 30,
      "frequently_appeared": 10,
      "followers": 20,
      "recent_activity": 10,
      "engagement": 12
    }
  },
  "updated_at": "2026-08-21T00:00:00Z",
  "schema_version": 1
}
```

If a platform-native account ID is unavailable, `account.account_id` uses a
canonical URL fallback such as
`url:https://www.tiktok.com/@examplecreator`. A handle is retained as the
current public name, not as permanent identity. `account_key` and
`last_evaluated_at` are not persisted fields.

Common fields remain queryable under `profile`. Platform-specific fields belong
under `platform_data`; missing platform fields are omitted or set to `null`,
and are never represented as zero unless the platform reports zero.

## Indexes

```javascript
db.influencer_candidates.createIndex(
  {
    company_id: 1,
    platform: 1,
    "account.account_id": 1
  },
  { unique: true }
)

db.influencer_candidates.createIndex(
  {
    company_id: 1,
    platform: 1,
    "evaluation.latest_final_score": -1
  }
)

db.influencer_candidates.createIndex(
  {
    company_id: 1,
    platform: 1,
    updated_at: -1
  }
)
```

The first index prevents duplicates for one company-platform-account while
allowing the same account to exist for another company. The second index
supports company/platform leaderboards. The third supports the producer's
freshness lookup.

## Transient Queue Work

The platform queue message contains only the context required to evaluate one
relationship:

```json
{
  "company_id": "company_marketing_eye",
  "platform": "x",
  "account": {
    "account_id": "123456789",
    "handle": "chiefmartec",
    "profile_url": "https://x.com/chiefmartec"
  }
}
```

The queue stores delivery state, visibility, receive count, and DLQ state. It
does not store full profile payloads, scores, source evidence, retry state, or
parent relationships.

The job identity is:

```text
company_id + platform + account.account_id
```

The FIFO group may use the account identity to serialize work for one account.
The deduplication ID includes a transient run ID plus the complete job identity.

## In-Memory Run State

- Job identities submitted during the current run, to avoid duplicate sends.
- Per-job appearance counts for `frequently_appeared` scoring.
- Fetched profiles, recent content, and classifier results for the current batch.
- Job identities whose business outcome or persistence has completed, so a
  duplicate delivery can be acknowledged without another fetch.
- Timeout, retry, and circuit-breaker counters for the current consumer run.

This state is discarded after the run. Queue delivery state remains in SQS and
candidate state remains in MongoDB.

## Migration Data

The migration reads each existing company collection and adds:

```text
company_id        source configuration or deterministic migration mapping
platform          x for existing X collections
account.account_id canonical URL fallback from the normalized profile URL
account.handle    current stored handle
updated_at        source document update time
```

Existing profile fields map into `profile`; recent posts and X-specific fields
map into `platform_data`; the old score maps into `evaluation`. Migration uses
upsert on the target compound identity and is safe to rerun. Source collections
and queues remain untouched until validation completes.

## Local Operational Report

Each run writes a local JSON report containing company and platform context,
source discovery counts, freshness skips, business rejections, eligible and
low-relevance scores, timeout outcomes, retry/DLQ outcomes, queue depth, and
circuit-breaker deferrals. Operational evidence remains outside the permanent
candidate collection.
