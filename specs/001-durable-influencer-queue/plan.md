# Implementation Plan: Durable X Influencer Discovery Queue

**Branch**: `001-durable-influencer-queue` | **Date**: 2026-08-21 | **Spec**: [spec.md](spec.md)

## Summary

Replace the synchronous capped candidate pool with broad discovery: X Latest
and public article discovery normalize URLs and submit them to a durable
LocalStack SQS FIFO queue. One Playwright worker fetches profiles and five
recent posts sequentially, batch-classifies valid profiles, applies eligibility,
and independently scores people. MongoDB retains one current record per
company/profile URL. Before a discovery source submits a URL, it skips a record
updated within the configured 24-hour freshness interval; otherwise it queues
the URL for normal processing. Any URL already received from the queue is
processed normally.
Optional snowball feeds qualifying relationships back into the same queue.

## Technical Context

**Language/Version**: Python 3.11+

**Primary Dependencies**: Playwright, pymongo, sentence-transformers MiniLM,
existing local name classifier, DDGS; add boto3 for SQS-compatible access

**Storage**: One MongoDB candidate collection per company; LocalStack SQS FIFO
profile queue plus dead-letter queue with a durable LocalStack volume

**Testing**: pytest with fake SQS/Mongo clients, saved X-like HTML fixtures,
and LocalStack integration tests where practical

**Target Platform**: Local macOS development with Docker/LocalStack and an
authenticated Playwright X browser session

**Project Type**: Python CLI pipeline

**Performance Goals**: Accept every URL within configured browser safety
limits; exactly one active X browser worker across all local company runs;
batch one model call per received valid-profile batch; no ordinary-stop loss of
received URLs; let unrelated profiles progress while an individual URL retries

**Constraints**: URL-only queue body; deterministic per-profile FIFO groups;
SQS dedup is temporary; a global local worker lock protects all Playwright X
actions; score is independent of queue batch; one collection per company; no
permanent evidence, jobs, relationships, eligibility, or score history; only
stored eligible candidates participate in the 24-hour freshness gate

**Scale/Scope**: One company initially, roughly 20 terms plus public discovery
and optional snowball; receive up to ten messages, sequential browser work

## Constitution Check

| Gate | Status | Plan response |
| --- | --- | --- |
| Independent relevance | Pass | Replace BM25 with deterministic term overlap plus local semantic similarity per profile. |
| Durable queue work | Pass | Per-profile FIFO URL groups, URL hash dedup, delayed acknowledgement, retry/DLQ, legacy group compatibility, unique Mongo upserts. |
| Safe X session | Pass | A global local lock permits one worker for all X browser actions; batch classifier runs only after sequential fetches. |
| Minimal company data | Pass | One candidate collection and two indexes; no Mongo queue/evidence/event tables. |
| Testable boundaries | Pass | Isolated normalizer, queue, scoring, storage, extraction, fixture, and integration tests. |

**Post-design re-check**: Pass. The contracts and data model preserve the
URL-only message and current-state-only candidate document.

## Project Structure

```text
specs/001-durable-influencer-queue/
├── spec.md
├── plan.md
├── research.md
├── data-model.md
├── quickstart.md
├── contracts/
│   ├── queue-message.md
│   └── cli.md
└── checklists/requirements.md

x_influencer_discovery/
├── __main__.py                 # CLI/configuration entry points
├── config.py                   # queue, thresholds, summary, snowball
├── pipeline.py                 # queue orchestration
├── discovery.py                # retain public-search flow
├── x_post_search.py            # retain X Latest discovery
├── browser.py                  # one-worker browser operations
├── x_profile_posts.py          # posts and relationship helpers
├── extractors.py               # profile/mention/quote/Following parsers
├── queueing.py                 # new SQS producer/consumer abstraction
├── relevance.py                # new independent relevance logic
├── scoring.py                  # revised final score
├── storage.py                  # candidate upserts/leaderboard query
└── local_classifier.py

tests/
├── fixtures/
├── test_queueing.py
├── test_relevance.py
├── test_candidate_storage.py
├── test_snowball_extractors.py
└── existing test_*.py
```

**Structure Decision**: Extend the existing single Python package. Add small
queueing and relevance modules; retain discovery, browser, classifier,
embedding, parser, and score utilities where their contracts remain valid.

## Implementation Phases

### Phase 0 — Configuration and independent relevance

1. Add `--company-summary`, retain `--related-terms`, and add threshold,
   snowball, SQS, visibility, receive-size, and fixed-one-worker settings.
2. Remove `public_candidate_cap`, `total_candidate_cap`, and
   `detailed_ranking_pool`; retain/report browser scroll and author limits.
3. Implement `relevance.py` with `term_matches_text`: phrase weight 3,
   single-term weight 1, one hit per term per bio/post; lexical overlap is
   0.45 bio coverage + 0.40 average post coverage + 0.15 post consistency.
   Hybrid relevance is 0.60 lexical + 0.40 normalized local semantic score.
4. Revise final score to topic relevance, frequently appeared in this run,
   followers, recent activity, and engagement. Remove person confidence and
   source-authority bonus.
5. Unit-test score independence from other candidates and all threshold edges.

### Phase 1 — Leaderboard and durable URL work

1. Add `queueing.py`; normalize valid forms to `https://x.com/<handle>`.
2. Provision a FIFO queue and DLQ per company with durable LocalStack storage,
   180-second crash-recovery visibility, one SQS delivery before redrive, and
   ten-message batches.
3. Send only `{ "profile_url": "https://x.com/<handle>" }`, group each message
   by a deterministic `profile-<SHA-256(normalized-profile-url)>` key,
   deduplicate within a run using a SHA-256 hash of transient run ID plus URL,
   and hold an in-memory URL set. Consumers accept both the new profile group
   and the legacy company-slug group until pre-change messages drain. FIFO may
   return up to ten messages across profile groups in one receive batch.
4. Acquire one global, non-blocking local worker lock before any Playwright X
   action, including X-post discovery, profile retrieval, recent posts, and
   Following pages. A second local process fails safely without performing an
   X action or consuming a message.
5. Upsert `marketing_eye_candidates`-style documents with unique `profile_url`
   and descending `latest_final_score` indexes; store current profile, posts,
   score, and update time only. Provide an exact URL freshness lookup using
   `updated_at`; no additional MongoDB collection or index is required.
6. Test sends, acknowledgement, retry/DLQ, independent progress across profile
   groups, legacy group compatibility, worker-lock contention, and idempotent
   upsert. There is no global profile ordering guarantee.

### Phase 2 — Safe consumer and batched model work

1. Receive up to ten URLs from one or more profile groups and fetch each
   profile and recent posts sequentially through one active authenticated
   Playwright worker. The producer applies the exact normalized-URL, 24-hour
   freshness check before a newly discovered URL is submitted; the consumer
   does not repeat that lookup. The worker may recreate
   a browser context between actions to contain browser-state failures; it
   never performs X actions concurrently.
2. Make technical work fail fast: an X profile or timeline gets at most two
   local attempts (one five-second delay) in its first SQS delivery. On failure,
   immediately release the message for SQS redrive to the DLQ and continue with
   the remaining profiles in the received batch. Other technical failures are
   likewise redriven after their initial delivery. Acknowledge successful
   business rejections without persistence. Retain handled URLs in memory for
   the active run so a later duplicate delivery is acknowledged without another
   fetch. If a receive is empty while main-queue depth is still non-zero,
   continue bounded idle polling rather than report completion; log that
   messages are invisible or pending redrive.
3. Classify valid fetched profiles in one existing local-classifier batch. If a
   classifier response omits one profile, leave only that profile retryable;
   continue eligibility, scoring, persistence, and acknowledgement for profiles
   with a valid classification result.
4. Apply eligibility in order: fetch success; not requester; individual;
   followers present and sufficient; current-year post; hybrid minimum.
5. Score/upsert eligible candidates before deleting their message. Emit run
   counts for sources, queue states, eligibility, writes, snowball, and depth.
6. Treat three consecutive first-delivery X profile/timeline failures in one
   received batch as an X-access circuit-breaker signal. Apply unchanged
   fast-fail/DLQ handling to those three. Before stopping, send a fresh URL-only
   message for each later untouched received URL, then acknowledge its original
   delivery; if that handoff fails, continue the batch rather than risk loss
   under the one-delivery policy. A successful X fetch resets the streak.
   Write the handle-only discovery, freshness, decision, score, and retry
   funnel to the local end-of-run report. Classifier, embedding, Mongo, queue,
   malformed-body, and later redrive failures do not trigger this stop.

### Phase 3 — Route discovery lanes through SQS

1. Run every configured X term with `XPostSearcher` and send each author URL;
   do not construct a global ranking pool.
2. Keep public discovery: deduplicate canonical article URLs, stable IDs,
   batch article filtering (50), one-worker article fetch, URL extraction, and
   common queue submission.
3. A public-lane failure logs degraded state but must not stop X discovery.

### Phase 4 — Opt-in snowball

1. Add fixture-tested extraction from relevant mentions, outbound quote cards,
   and Following pages.
2. Only when snowball is enabled and hybrid relevance meets the 0.45 threshold,
   normalize and submit found URLs via the existing producer. Final score does
   not control snowball expansion.
3. Apply a Following scroll safety budget; report incompleteness and store no
   cursor or parent handle.

### Phase 5 — Queue progress hardening

1. Implement the per-profile FIFO group key and accept legacy company-group
   messages until they drain; the queue body and names remain unchanged.
2. Hold the global local X-worker lock across discovery and consumption, and
   verify that a competing process fails before browser or queue work begins.
3. Keep polling while queue depth is non-zero but all remaining work is
   temporarily invisible; complete only once the main queue is drained, while
   leaving bounded technical retries to SQS/DLQ. The only ordinary exception is
   a reported three-consecutive-failure X-access circuit-breaker stop; later
   received work is explicitly requeued for `--resume` before it stops. A
   normal discovery command refuses a non-empty company queue, so no queued
   work is consumed without the explicit resume flag.
4. Isolate incomplete classifier output to the unresolved URLs and log the
   affected handles, rather than retrying an otherwise valid receive batch.
5. Use the fast-fail retry budget: two local X attempts in one SQS delivery,
   then immediate redrive with one maximum SQS receive. Verify that no profile
   receives a third X fetch and that later profiles in the same batch continue.
6. Save one JSON report under `logs/` on every run end. It contains a
   handle-only funnel: source-unique counts and overlap, fresh skips, business
   rejections, low-relevance/eligible scores, and technical retry reasons.
   Verify a three-consecutive-failure stop fetches only those three URLs,
   safely requeues later received work, and records the later handles as
   deferred-for-manual-resume retries.
7. Emit a concise console run diary: source keyword start/result lines,
   discovery and queue-submission summaries, batch boundaries, and per-handle
   fetch/classification/evaluation/scoring/persistence/rejection/retry states.
   Preserve sequential browser work and batched model calls.

## Rollout and Verification

1. Compare new relevance with saved synchronous outputs.
2. Validate local queue stop/restart, fast-fail DLQ redrive, three-failure
   X-access stop/report and safe requeue, profile-group progress,
   legacy-message compatibility, worker-lock contention, a producer-side
   fresh-candidate skip, stale-candidate refresh, and single-document upsert.
3. Run a small authenticated X test and confirm one browser worker plus batched
   classifier calls; verify one retrying profile does not stall unrelated URLs.
4. Enable X then public discovery; confirm no cap discards sent URLs.
5. Keep snowball off until queue metrics and leaderboard quality are stable.

## Complexity Tracking

No constitution violations. LocalStack SQS and MongoDB serve different required
lifecycles: transient retriable work and permanent current leaderboard data.
