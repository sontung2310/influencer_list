# Research: Durable X Influencer Discovery Queue

## Decisions

### Queue: LocalStack SQS FIFO

Use a FIFO queue per company. FIFO supports a producer-provided deduplication
ID, but that window is only five minutes. Use a transient run ID plus normalized
URL for the ID so duplicate sends within a run collapse while a fresh run can
requeue the same URL immediately. This complements the in-memory URL set and
Mongo's unique profile URL index.
Use a durable LocalStack volume with `PERSISTENCE=1`; a message becomes visible
again after its visibility timeout when processing stops before acknowledgement.
Configure one delivery before DLQ routing. A technical failure is released
immediately rather than retaining the crash-recovery visibility lease.

### Queue body: normalized profile URL only

The queue body remains minimal because the URL is sufficient to fetch current
profile data, recent posts, and relationships. Delivery metadata stays in SQS;
parent relationship and discovery evidence are neither required nor persisted.

### FIFO failure isolation and local X-session safety

Use one deterministic profile FIFO group,
`profile-<SHA-256(normalized-profile-url)>`, per URL and retain a global
non-blocking local lock for the full discovery/consumer process. A company-wide
group turns one unacknowledged retry into a head-of-line block for every later
profile. Per-profile groups let healthy profiles progress while SQS retries or
dead-letters only the failed URL.

The global local lock is required because grouping no longer prevents a second
CLI process from receiving another group and making concurrent X browser
requests. The queue body and names remain unchanged; consumers accept legacy
company-slug messages until they drain. Reducing visibility merely shortens the
stall and increases retry churn, while a separate delayed-retry queue would add
another transient-work contract.

### Fast-fail X retrieval budget

Use two local X attempts in a single SQS delivery: retry once after five
seconds, then release the failed message immediately for SQS redrive. Configure
one maximum SQS receive, so the message reaches the DLQ without another X
fetch. This intentionally prioritises throughput and isolation over recovery
from a later transient X/session change; the DLQ remains available for manual
review or redrive.

### Three-consecutive-failure X-access circuit breaker and local report

Three consecutive first-delivery X profile/timeline failures in one received
batch are a strong operational signal of an X access or markup outage, but not
proof of a specific IP ban. Keep the normal fast-fail/DLQ decision for those
three URLs. Before stopping, send a fresh URL-only message for every later
untouched received URL and only then acknowledge its old delivery. This avoids
the one-delivery policy redriving untouched work directly to the DLQ. If the
handoff cannot complete, keep processing the received batch instead of
stopping. Save a local JSON report listing successful, failed, and deferred
URLs. A successful X fetch resets the streak; classifier, embedding, Mongo,
queue, malformed-body, and later redrive outcomes do not trigger this stop.
No paused queue, background worker, or persistent application state is added:
a later `--resume` processes only queue work the operator explicitly starts.
A fresh command checks the company queue before discovery and refuses a
non-empty queue, making the `--resume` choice enforceable without a pause file.

### Candidate relevance: lexical overlap plus local embeddings

Do not use BM25. Standard BM25's IDF changes with the document corpus, making
one person's score depend on other candidates in a run. Exact whole-word/phrase
matching against an operator-supplied related-term list is stable and free of
model cost. MiniLM compares the supplied company summary to one candidate
document built from bio and recent posts.

### Browser concurrency: one

Use one Playwright worker for all X actions, including public-article fetches
when the shared browser is used. This protects the authenticated X session.
Name classification runs after sequential fetches, retaining batch efficiency
without concurrent browser activity.

### One permanent candidate collection

Use exactly one MongoDB collection for the company. Persist only latest
candidate state and score. Do not create job queue, relationship, event,
eligibility, or score-history collections.

### Eligible-candidate freshness gate

Use the existing eligible candidate document's `updated_at` value as a
24-hour freshness gate immediately before a discovery source submits a URL to
the queue. This prevents repeated browser and ranking work for an unchanged
leaderboard entry without adding a second collection, queue payload field,
history record, or operator flag. A missing record, absent/invalid timestamp,
or timestamp older than 24 hours is submitted and processed normally.
Ineligible accounts remain absent from MongoDB and are therefore always
evaluated when rediscovered. The user accepts that an X change can remain
invisible until the interval ends and does not want a company-brief,
scoring-setting, or manual bypass. A message that was already queued before a
record becomes fresh, including a redelivery, is intentionally processed rather
than checked again by the consumer.

## Rejected Alternatives

| Alternative | Why rejected |
| --- | --- |
| MongoDB as work queue | Requires job state in Mongo and conflicts with the one-collection decision. |
| Standard BM25 | Candidate-set-dependent IDF makes scores unstable across runs. |
| LLM term extraction | Adds cost and non-determinism despite an explicit curated term list. |
| Multiple Playwright workers | Increases X session blocking risk. |
| Persisting snowball parents/cursors | Adds data the operator explicitly does not want. |
| Persisting rejected profiles only to avoid rediscovery | Violates the minimal eligible-leaderboard boundary and can hide newly eligible accounts. |
