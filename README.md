# Platform-Aware Influencer Discovery

This pipeline discovers influencer accounts, evaluates them for a company,
and stores the current results in one shared MongoDB collection. X is currently
implemented; Instagram and TikTok have reserved contracts for future adapters.

```text
X/public discovery
        │ company_id + platform + account
        ▼
shared platform FIFO queue ──► sequential X worker ──► influencer_candidates
        │                              │
        └── independent account groups └── retry / DLQ
```

## Setup

Requirements: Python 3.11+, Docker, MongoDB, and LocalStack.

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
cp .env.example .env
```

Start MongoDB and LocalStack SQS:

```bash
docker run --name influencer-localstack -p 4566:4566 \
  -e SERVICES=sqs -e PERSISTENCE=1 \
  localstack/localstack:3

docker run --rm --name influencer-mongo -p 27017:27017 \
  -v influencer-mongo:/data/db mongo:7
```

Set at least these values in `.env`:

```dotenv
MONGODB_URL=mongodb://localhost:27017/influencer_discovery
# Dashboard destination MongoDB used by `export`.
DATABASE_HOST=<dashboard-mongo-host>
DATABASE_NAME=<dashboard-database>
DATABASE_USERNAME=<dashboard-mongo-user>
DATABASE_PASSWORD=<dashboard-mongo-password>
SQS_ENDPOINT_URL=http://localhost:4566
SQS_QUEUE_NAME=x-profile-jobs.fifo
PLATFORM=x
COMPANY_SUMMARY="A concise description of the company and its work"
X_BROWSER_SESSION=
ACCOUNT_ATTEMPT_TIMEOUT_SECONDS=30
SQS_VISIBILITY_TIMEOUT_SECONDS=180
SQS_MAX_RECEIVE_COUNT=1
LEADERBOARD_MAX_AGE_DAYS=30
```

The remaining defaults are available in [.env.example](.env.example).

## Database design

All companies and platforms use:

```text
influencer_discovery.influencer_candidates
```

One document represents one `company_id + platform + account.account_id`
relationship. The same account can therefore appear once for Company A and
once for Company B.

```json
{
  "company_id": "company_marketing_eye",
  "platform": "x",
  "account": {
    "account_id": "123456789",
    "handle": "chiefmartec",
    "profile_url": "https://x.com/chiefmartec"
  },
  "profile": {
    "display_name": "Scott Brinker",
    "bio": "Analyst and advisor",
    "avatar_url": "https://...",
    "followers": 43092,
    "following": 8892
  },
  "platform_data": {
    "recent_posts": []
  },
  "evaluation": {
    "status": "eligible",
    "latest_final_score": 82,
    "score_breakdown": {}
  },
  "updated_at": "2026-08-21T00:00:00Z",
  "schema_version": 1
}
```

Common fields belong in `profile`. Platform-specific fields belong in
`platform_data`. `account_key` and `last_evaluated_at` are not stored.

## Queue design

There is one shared FIFO queue per platform:

```text
x-profile-jobs.fifo
x-profile-jobs-dlq.fifo
```

Each message contains:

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

Messages use independent FIFO groups per platform account. If B fails or times
out, B is released immediately and C/D can continue. The same account for a
different company is a separate job. A technical failure is tried within the
bounded account attempt, then released immediately; with
`SQS_MAX_RECEIVE_COUNT=1`, it follows the DLQ path. The X worker remains
sequential and protected by the local worker lock.

## Start the pipeline

Run a new discovery job:

```bash
python -m x_influencer_discovery run \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --field "Marketing" \
  --related-terms "marketing strategy,marketing automation,digital marketing" \
  --limit 10 \
  --output data/influencers/marketing_x_influencers.json
```

`--company-id` is the stable database and queue identity. `--company-name` is
display text. `--query`/`--n` remain aliases for `--field`/`--limit`.

The normal run refuses to consume an already-populated platform queue. This
prevents a new discovery run from mixing with unfinished work.

## Resume unfinished work

Use the same company and platform arguments with `--resume` after an
interruption:

```bash
python -m x_influencer_discovery run \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --field "Marketing" \
  --related-terms "marketing strategy,marketing automation" \
  --limit 10 \
  --resume \
  --output data/influencers/marketing_x_influencers.json
```

`Ctrl-C` and `SIGTERM` leave unacknowledged messages available for retry and
release the worker lock. Do not run multiple X workers at the same time.

## Snowball from eligible candidates

Expand one hop from company candidates whose latest score is greater than 60.
The command reads each seed's X Following page, places the followed accounts in
the same structured queue envelope as `run`, and then uses the same fetch,
classification, scoring, and persistence pipeline:

```bash
python -m x_influencer_discovery snowball \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --related-terms "marketing strategy,marketing automation" \
  --limit 10 \
  --output data/influencers/marketing_snowball_x_influencers.json
```

Progress is saved beside the output as
`marketing_snowball_x_influencers.snowball-progress.json`. If X returns a
Following rate-limit or access shell, the command stops without retrying,
leaves queued children available, and resumes the active seed with:

```bash
python -m x_influencer_discovery snowball \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --company-domain marketingeye.com.au \
  --company-summary "Marketing strategy and marketing automation consultancy" \
  --related-terms "marketing strategy,marketing automation" \
  --limit 10 \
  --resume \
  --output data/influencers/marketing_snowball_x_influencers.json
```

The checkpoint prevents already submitted Following accounts from being
submitted again. A dedicated snowball is one-hop only; newly fetched children
are not expanded recursively.

## Export current results

Export the fresh company leaderboard without running discovery and replace the
matching company's Twitter Influencers list in the dashboard database. The
source query filters out records whose `updated_at` is more than 30 days old
before applying the score ordering and limit:

```bash
python -m x_influencer_discovery export \
  --company-id marketingeye.com.au \
  --company-domain marketingeye.com.au \
  --platform x \
  --limit 10 \
  --output data/influencers/marketing_x_influencers.json
```

`--company-id` selects the source leaderboard in
`influencer_discovery.influencer_candidates`. `--company-domain` selects the
destination dashboard document through its `company_domain_id`; a company
name is not needed for export.

The destination credentials are read from `DATABASE_HOST`, `DATABASE_NAME`,
`DATABASE_USERNAME`, and `DATABASE_PASSWORD` in `.env`. The command replaces
`dashboard_companydashboard.influencers.0.data.influencers`; it does not append
to the old list. Use `--dry-run` to validate the mapped rows without updating
MongoDB. Stale source records remain available for later refresh but are not
exported. Test against a dev company before publishing.

## Migration

Migration preserves the old collections and queues. Run a dry run first, then
validate counts, samples, collisions, and queue handoffs before retiring the
old sources:

```bash
python -m x_influencer_discovery migrate \
  --company-id company_marketing_eye \
  --company-name "Marketing Eye" \
  --dry-run
```

Unfinished queue messages must be sent to the new platform queue before the old
messages are acknowledged.

## Verify

```bash
python -m pytest -q
RUN_LOCALSTACK_TESTS=1 python -m pytest -q -m localstack
```

The first command runs the offline suite. The second requires LocalStack and
checks FIFO delivery, visibility release, and DLQ behavior.