# Implementation Decision Log

This document separates history from active exceptions so the current Spec Kit
artifacts remain the source of truth:

- Current governing artifacts: `specs/001-durable-influencer-queue/spec.md`,
  `plan.md`, and `tasks.md`.
- **There are no active behavioural deviations from that current plan.**
- The first two sections below explain changes from the earlier, pre-Spec-Kit
  plan at `ba63121`; they are not changes from the current plan.

## Historic design changes now incorporated in the Spec Kit plan

| Date | Earlier design | Governing design now implemented | Reason and impact |
| --- | --- | --- | --- |
| 2026-08-23 | MongoDB would hold queue claims, retry state, run records, event history, discovery evidence, and score history. | LocalStack SQS FIFO with a DLQ owns transient URL work and retries. MongoDB holds one company-scoped current-state leaderboard document per profile. | Queue visibility/redrive is SQS’s responsibility; re-evaluation replaces the current candidate document. Historical queue/audit records are intentionally out of scope. |
| 2026-08-23 | Following/follower-list crawling was deferred to a later optimisation phase. | Opt-in, best-effort Following extraction is included in snowball discovery; follower crawling, cursors, and relationship lineage storage remain out of scope. | It permits bounded expansion without affecting candidate score or persistence scope. |

## Earlier plan amendment now reflected in the current plan

| Date | Amendment | Current boundary | Reason and impact |
| --- | --- | --- | --- |
| 2026-08-23 | A single long-lived Playwright context was amended to permit context recreation between actions. | Exactly one sequential authenticated X worker; no concurrent X actions. | Recreating a failed context avoids browser-state leaks blocking later durable messages while preserving serialized X work. |

## Supplemental implementation decisions consistent with the current plan

| Date | Decision | Reason and impact |
| --- | --- | --- |
| 2026-08-23 | FIFO deduplication ID is `SHA-256(transient run ID + ":" + normalized profile URL)`. | It provides in-run URL deduplication without suppressing a later queue delivery in SQS’s five-minute deduplication window; the producer applies the eligible-candidate freshness policy before a new send. |
| 2026-08-25 | The 24-hour eligible-candidate freshness check runs before each discovery source submits a new URL, rather than in the consumer. | A fresh eligible URL does not enter FIFO, avoiding even queue work. Messages that were already queued or redelivered are intentionally processed without a second lookup; the user accepted this small boundary case to keep the design simple. |
| 2026-08-23 | Empty receives use bounded long polling, default two seconds (maximum 20). | This reduces false empty drains while retaining a predictable consumer stop condition. |
| 2026-08-23 | `.dockerignore` excludes local environments, data, credentials, model files, and build artifacts. | It prevents local runtime material becoming part of a future project image; application behavior is unchanged. |
| 2026-08-24 | A transient blank X profile/timeline surface had one short fresh-browser retry and one 180-second session cooldown retry before normal SQS retries. | Each X profile/timeline delivery now has at most two attempts with one five-second delay; a technical outcome is immediately released for DLQ redrive. | Live runs showed that repeated blank X failures almost never recovered but made the single worker wait for minutes. This explicitly favours fast queue progress and DLQ review over later automatic recovery. |
| 2026-08-24 | Profile metadata is fetched anonymously, while recent-post activity continues through the one authenticated sequential session. | Ver1 used the public profile surface. Live comparison showed that X returns a useful 404 anonymously for a removed account but masks that same account as an empty HTTP-200 authenticated shell. This keeps the plan's one-at-a-time X work and retry/DLQ rules, while restoring ver1-quality profile data and accurate diagnostics. |
| 2026-08-24 | A verified public-profile 404 is made visible for its next SQS retry immediately rather than retaining the normal 900-second browser-work lease. | It remains unacknowledged and follows the configured fast-fail policy: immediate release then DLQ redrive after its single permitted delivery. Releasing this terminal technical outcome avoids a needless browser wait; per-profile FIFO groups ensure it cannot block other URLs. |
| 2026-08-24 | A company-wide FIFO message group serialized every company URL. | Each new URL uses the deterministic group `profile-<SHA-256(normalized-profile-url)>`; consumers also accept pre-change company-group messages until they drain. A global local X-worker lock now supplies sequential browser safety. | Live X failures made company-wide head-of-line blocking operationally costly: one invisible retry could prevent unrelated profiles from being delivered for the full 900-second lease. The constitution, plan, queue contract, tests, and LocalStack verification were amended together; queue names and URL-only bodies are unchanged. |
| 2026-08-24 | An empty receive ended the CLI run even if SQS still reported invisible retry work; an incomplete classifier response retried every fetched profile in its receive batch. | The run continues bounded idle polling while main-queue depth remains non-zero, and an incomplete classifier response retries only its unresolved profiles. | This makes a completed run mean the main queue is drained and prevents one absent classifier label from repeatedly refetching otherwise valid profiles. The browser remains sequential and the classifier remains a non-browser batch operation. |
| 2026-08-24 | Technical queue work had three SQS deliveries and a 900-second visibility lease. | The fast-fail policy uses one SQS delivery and 180-second crash visibility; a failed delivery is released immediately so SQS redrives it to the DLQ without another X fetch. | The operator explicitly chose maximum two X attempts in one delivery because repeated live X failures were slow and rarely recovered. This applies to all technical failures; the DLQ is now the recovery path. |
| 2026-08-24 | An ordinary run continued draining the queue after every technical failure was released for DLQ redrive. | Three consecutive first-delivery X profile/timeline failures now stop the run after the three normal fast-fail/DLQ outcomes. Later untouched received URLs are sent back to the main queue before their original deliveries are acknowledged; every run writes a local URL/error report. | The operator wants to stop additional X traffic sooner without allowing the one-delivery DLQ policy to discard messages 4–10. A successful X fetch resets the streak; a failed queue handoff continues the batch safely instead of stopping. |
| 2026-08-25 | Every later discovery run fetched and reranked an existing eligible candidate. | Before X retrieval, a URL whose eligible current-state document was updated within the configurable 24-hour interval is acknowledged without browser, classification, relevance, ranking, persistence, or snowball work. New, stale, and all ineligible URLs use the normal path. | The operator accepts up to 24 hours of stale leaderboard data to avoid repeated X and model work. No rejected-profile cache, score/company-brief bypass, or handle-rename migration is added. |
| 2026-08-25 | The first local report listed successful and failed X URLs. | The local report now gives the requested handle-only operational funnel: source overlap, fresh skips, rejection reasons, low/eligible scores, and retry reasons. | This replaces URL-centric fetch telemetry with the information an operator uses to understand a run, while still keeping the report outside MongoDB and free of profile/post payloads. |

## Alignment clean-up (not a plan deviation)

| Date | Clean-up | Why it matters |
| --- | --- | --- |
| 2026-08-23 | Removed the unreachable synchronous capped/BM25 compatibility pipeline and its tests. | The durable lexical-plus-semantic queue pipeline is now the only runtime path, matching the current plan rather than preserving an obsolete alternative. |
