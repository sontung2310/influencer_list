# Data Model: Durable X Influencer Discovery Queue

## Permanent MongoDB Data

One company maps to one collection, for example
`influencer_discovery.marketing_eye_candidates`.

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
    "recent_posts": [{"text": "...", "created_at": "2026-08-20T00:00:00Z"}]
  },
  "latest_final_score": 82,
  "updated_at": "2026-08-21T00:00:00Z"
}
```

```javascript
db.marketing_eye_candidates.createIndex({ profile_url: 1 }, { unique: true })
db.marketing_eye_candidates.createIndex({ latest_final_score: -1 })
```

An eligible refresh replaces profile fields, score, and update time by upsert.
Before new queue submission, the producer looks up this document by normalized
`profile_url`. If `updated_at` is no more than the configured 24-hour refresh
interval old, it does not submit the URL. Missing, invalid, or older timestamps
are stale and are submitted for normal evaluation. Queue consumers do not
repeat the lookup, so a URL already in the queue is fetched normally. An
ineligible first evaluation does not create a record. A later ineligible refresh
removes any existing record so the leaderboard remains current. No additional
MongoDB collections or rejection-cache records are part of this design.

## Transient Queue Work

SQS is the only location for delivery state. The body is defined in
[queue-message.md](contracts/queue-message.md). Visibility, receive count, and
DLQ status are service metadata, not candidate fields.

## In-Memory Run State

- Normalized URLs produced during the run, to avoid repeated sends.
- Per-handle appearance count for `frequently appeared`.
- A transient run identifier combined with each normalized URL for FIFO
  deduplication; it is not part of the message body or candidate schema.
- URLs whose eligible persistence or business-ineligible deletion has completed,
  so later duplicate deliveries can be acknowledged without another fetch.
- A received batch's fetched profiles, posts, and classifier results.

This state is discarded at stop; the candidate schema does not expand to retain
it.

## Local Operational Report

Each run writes one JSON report in `logs/`. It contains the run status and a
handle-only operational funnel: unique X-post/public-search discovery counts
(including source overlap), fresh eligible skips, business rejections and
reasons, low-relevance/eligible evaluation scores, and technical retry reasons.
Every handle-level item includes its canonical `handle_url`
(`https://x.com/<handle>`) for direct operator inspection.
It is an operator file rather than Mongo candidate data: it contains no profile
payload, post text, source evidence, or queue receipt metadata. A controlled
X-access stop records its untouched received handles as
`deferred_for_manual_resume` retry outcomes.
Timestamps use the `Australia/Sydney` timezone (GMT+10 AEST or GMT+11 AEDT).
