# Research: Platform-Aware Influencer Discovery

## Decisions

### Shared candidate collection

Use one MongoDB collection, `influencer_candidates`, for all companies and
platforms. Store one candidate relationship per
`company_id + platform + account_id`. This keeps company-specific relevance,
eligibility, freshness, and scores independent while allowing one account to
be evaluated for many companies.

Use the platform-native account ID when available. If discovery cannot obtain
it, use a canonical profile URL as the temporary `account_id` fallback. Keep
the current handle and profile URL for display and retrieval. Do not persist a
separate derived `account_key` or `last_evaluated_at`; `updated_at` represents
the last successful complete refresh and evaluation write.

### Platform-flexible profile shape

Keep normalized fields shared across platforms in `profile`, and put optional
platform-specific fields in `platform_data`. The common pipeline consumes the
normalized account reference and evaluation contract; platform adapters map
TikTok, Instagram, and future platform fields into that contract. X is the only
adapter implemented in this feature.

### Queue partitioning

Use one shared SQS FIFO queue and DLQ per platform, not one queue per company
and not one global queue for every platform. X work uses one queue for all
companies. Instagram and TikTok will use separate queues when their adapters
are added. Queue messages carry `company_id`, `platform`, and an account
reference because the same account can be evaluated for multiple companies.

### FIFO group and deduplication strategy

Use independent FIFO groups derived from the platform account identity or the
complete job identity. Never put all messages in one FIFO group. The
deduplication ID includes the transient run ID plus `company_id`, `platform`,
and account identity, so duplicate discovery for one company is collapsed while
the same account for another company remains an independent job.

The queue's group isolation prevents SQS head-of-line blocking. The consumer
must also avoid application-level blocking: each account attempt has a
configurable timeout, failed work is released immediately for retry or DLQ
handling, and the worker continues with other available groups. One sequential
X browser worker remains in place for session safety; a slow account can delay
only its bounded current attempt, not repeated retries or unrelated queue work.

### Failure and circuit-breaker behavior

Keep the existing fast-fail and DLQ behavior for individual failures. A
platform-access circuit breaker remains for a configured consecutive failure
streak, because several failures in one batch can indicate a shared access or
markup outage. The circuit breaker must safely requeue untouched received work
before stopping and must not trigger on one isolated failed account.

### Migration

Provide a non-destructive migration from company-specific collections and
queues. Source records remain available until target counts, uniqueness, and
sampled contents are validated. The migration is repeatable and uses the
company context from the source collection or queue to construct the target
job identity. Existing queue messages are converted to the platform-aware
contract without persisting queue delivery metadata in MongoDB.

## Rejected Alternatives

| Alternative | Why rejected |
| --- | --- |
| One MongoDB collection per company | Prevents simple cross-company operation and requires dynamic collection naming. |
| One global queue for all platforms | A failure or rate-limit event on one platform can interfere with unrelated platform work. |
| One FIFO message group for a shared queue | Creates head-of-line blocking when one account retries. |
| One document per platform account with a growing company array | Makes company-specific updates, freshness, deletion, and leaderboard queries harder. |
| Handle as permanent account identity | Handles can change and the same handle can exist on different platforms. |
| Persisted `account_key` plus native ID | The derived key duplicates fields already represented by platform and account ID. |
| Multiple X browser workers | Increases authenticated-session and rate-limit risk; bounded attempts preserve progress with one worker. |
| Waiting for an in-process retry before continuing | Creates application-level blocking even when SQS groups are independent. |
| TikTok and Instagram adapters in this feature | Expands scope before the X queue and storage migration is proven. |
