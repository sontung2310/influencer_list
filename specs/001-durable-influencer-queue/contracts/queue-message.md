# Platform Queue Contract

## Queue Names

One FIFO work queue and one DLQ exist per platform:

```text
x-profile-jobs.fifo
x-profile-jobs-dlq.fifo

instagram-profile-jobs.fifo
instagram-profile-jobs-dlq.fifo

tiktok-profile-jobs.fifo
tiktok-profile-jobs-dlq.fifo
```

Only the X queues are provisioned and consumed by this feature. The other
names define the future-compatible contract.

## Send Contract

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

Required fields are `company_id`, `platform`, and `account.profile_url`.
`account.account_id` is required when discovery has it and otherwise contains a
canonical URL fallback. `account.handle` is optional when it cannot be
extracted, but the canonical profile URL is required. The body contains no full
profile payload, score, source evidence, parent account, receipt metadata, or
retry value.

## Identity, FIFO Groups, and Deduplication

```text
job_identity           = company_id + ":" + platform + ":" + account_id
MessageGroupId         = account-<SHA-256(platform + ":" + account_id)>
MessageDeduplicationId = SHA-256(<transient-run-id> ":" <job_identity>)
```

The group key gives independent account groups. A failing B account does not
block C or D when they use different groups. The deduplication ID includes the
company, so the same account discovered for two companies produces two jobs.
The transient run ID is held in memory and never enters permanent candidate
data.

The group key may use the complete job identity instead of only the account
identity if the implementation needs strict per-company ordering. In either
case, one global group is prohibited and no global ordering guarantee exists.

## Freshness and Send Behavior

Before sending a newly discovered account, the producer checks the eligible
candidate relationship for the same company and platform. A candidate updated
within the configured 24-hour interval is skipped. A missing or stale candidate
is sent. A message already in the queue is consumed normally without a second
freshness lookup.

## Receive and Acknowledgement Contract

Receive at most ten messages per call. Fetch each account sequentially through
the active platform worker. An account attempt has a configurable maximum
duration and may not wait for its own retry before other available groups are
processed.

| Outcome | Action |
| --- | --- |
| Eligible and target upsert succeeds | Delete message. |
| Successful fetch but business-ineligible | Delete message; do not write a candidate. |
| Duplicate delivery after a handled outcome in the active run | Delete without refetching. |
| Account attempt fails or reaches timeout | Release immediately for retry or DLQ handling; continue other groups. |
| Classifier, embedding, MongoDB, or parser failure | Release for configured redrive handling; do not mark the account business-ineligible. |
| Platform access circuit breaker reaches its threshold | Handle failed messages normally, requeue untouched received messages, save a report, and stop before another receive batch. |
| Redrive exceeds the configured delivery limit | SQS moves the message to the platform DLQ. |

The initial X implementation retains one sequential browser worker and a local
exclusive worker lock. The timeout prevents repeated retry waits from blocking
the consumer; it cannot make two browser actions execute concurrently.

## Migration Compatibility

Existing company-scoped queue messages use the old URL-only body and company
queue names. Migration MUST either transform them into the new platform-aware
message before acknowledgement or leave the source message available until a
validated handoff exists. A migration failure MUST NOT acknowledge the source
message. The old company queues remain available until target queue depth,
target candidate counts, and sampled payloads are validated.
