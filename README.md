# X Influencer Discovery Pipeline

Production-oriented, free-first pipeline for finding the best **N influencers in `{query}` field on X**.

Input:

```text
company_name, company_domain, field, related_terms, limit
```

Output: structured JSON compatible with the `free-x-influencer-discovery` skill, except it intentionally omits the `limitations` field.

The pipeline does **not** require X API or `xurl`. It uses the `ddgs` Python client for web search, Playwright for source/X pages, a bundled local account classifier by default, and optional MongoDB persistence.

---

## Environment

Copy the example env file:

```bash
cd influencer_discovery
cp .env.example .env
```

Supported variables:

```bash
MongoDB_URL=          # optional; if set, saves each run to MongoDB
CLASSIFICATION_BACKEND=local  # local (default), openai, or none
LOCAL_CLASSIFIER_MODEL=models/name-classifier
LOCAL_CLASSIFIER_DEVICE=auto
OPENAI_API=           # enables GPT-5 nano public article filtering; also used by OpenAI classification
# X browser session for Playwright Latest-post search and profile timelines.
# Accepts raw auth_token, cookie header, or Playwright storage_state JSON/path.
X_browser_session=
X_session=            # backward-compatible alias
OPENAI_MODEL=gpt-5-nano
HEADLESS=true
DATA_DIR=data/influencers
```

Account-classification options:

- `local` is the default. It loads the copied offline BERT name classifier in `models/name-classifier` and makes no network or API call.
- The local model maps `residential` to `person_name`, `non_residential`/`rental` to `company_name`, and preserves `unknown` as no label so uncertain accounts are not falsely excluded.
- Set `CLASSIFICATION_BACKEND=openai` to use the preserved OpenAI implementation instead. It is used only for person/company labels, in batches of up to 25 profiles.
- Set `CLASSIFICATION_BACKEND=none` to skip account classification.
- Neither classifier is used for query expansion, candidate generation, profile enrichment, niche inference, relevance scoring, or ranking.
- Public HTML parsing and deterministic scoring do most of the work.
- Topic relevance combines keyword/alias matching with the local
  `sentence-transformers/all-MiniLM-L6-v2` embedding model. It does not use OpenAI.
- MongoDB is optional; local JSON is always written.

Fairness/generalization:

- No topic-specific hard-coded influencer handles are used.
- No manual authority seed list is used.
- Authority is estimated from public-source consensus, profile relevance, account fit, follower scale, and visible activity only.

---

## Install

Recommended with a virtual environment:

```bash
cd influencer_discovery
python3 -m venv .venv
source .venv/bin/activate
pip install -r requirements.txt
python -m playwright install chromium
```

If you only want to run tests that do not touch the network:

```bash
python3 -m pytest -q
```

---

## End-to-End Workflow

```text
1. Build the topic brief from field + user-supplied related_terms.
2. Run six X Latest-post terms and eight public-search queries.
   └─ X uses `min_faves:200` and contributes at most 20 authors per term.
   └─ X crawling waits 1–3 seconds between keyword searches and 0.5–1.5 seconds before profile/timeline requests.
   └─ Public search uses all three generic templates for the main field and rotates them across related terms.
   └─ GPT-5 nano filters public article links by URL + title before they are fetched (when OPENAI_API is set).
      The field is mandatory context; related terms refine it rather than qualify unrelated topics by themselves.
   └─ Each unique qualified public article contributes at most 40 handles; articles with no handles are allowed.
   └─ Public handles are deduplicated and pre-ranked before applying a global cap of 240.
   └─ Every matching post/list entry is retained as candidate evidence.
3. Deduplicate at 360 candidates, then fetch and validate every profile.
4. Exclude only failed profiles, companies, missing follower counts, accounts
   without a current-year post, and the requesting company itself.
5. Soft-rank the complete eligible pool and retain 25 public-supported plus 25 X candidates, filling shortages from the other side.
6. Apply BM25 + batched local semantic relevance to each bio plus its latest five unique non-pinned posts.
   A single topical post without relevant bio or public-source support receives only limited relevance credit.
7. Return top N with result evidence; no run-level audit object is written.
```

X People Search is retained as a compatibility module but is no longer used by
the default pipeline.

## Project Structure

```text
influencer_discovery/
├── README.md
├── requirements.txt
├── pyproject.toml
├── .env.example
├── x_influencer_discovery/  # one canonical source tree at the project root
│   ├── __main__.py          # run/eval command handling and python -m entrypoint
│   ├── config.py            # .env and runtime settings
│   ├── browser.py           # Playwright/public profile fetcher with urllib fallback
│   ├── discovery.py         # DDGS lanes and structured ranked-list evidence
│   ├── x_post_search.py     # authenticated X Latest-post author discovery
│   ├── x_people_search.py   # legacy compatibility module (not the default path)
│   ├── extractors.py        # public X profile parsing and handle parsing
│   ├── models.py            # dataclasses for JSON-compatible results
│   ├── scoring.py           # account classification, niche inference, ranking
│   ├── local_classifier.py  # default offline person/company account classifier
│   ├── llm.py               # optional OpenAI person/company account classifier
│   ├── storage.py           # local JSON and optional MongoDB persistence
│   └── evaluation.py        # compare result JSON with skill/reference JSON
└── tests/
    ├── test_parsing_scoring.py
    └── fixtures/
```

---

## Run the Pipeline

Run the Marketing Eye request with one straightforward command. Put all related
terms in one comma-separated `--related-terms` value. The output path is
generated automatically under `data/influencers/`:

```console
.venv/bin/python -m x_influencer_discovery run --company-name "Marketing Eye" --company-domain marketingeye.com.au --field Marketing --related-terms "Marketing Strategy, Digital Marketing Trends, AI in Marketing, Marketing Automation, Social Media Marketing" --limit 10
```

Run these commands from the `influencer_discovery` directory. The supplied
related terms are used directly; the pipeline does not generate them with an
LLM. No package installation or separate CLI command is required.
`python -m src/x_influencer_discovery` is not valid Python module syntax; use
the dotted package name shown above.

Show the available commands:

```console
python -m x_influencer_discovery --help
```

Find the top 20 Marketing influencers:

```console
python -m x_influencer_discovery run --query "Marketing" --n 20 --output data/influencers/marketing_x_influencers.json
```

With a custom env file:

```console
python -m x_influencer_discovery run --query "AI" --n 10 --env-file .env.production
```

---

## Evaluate Against Skill Output

Use the JSON produced by the `free-x-influencer-discovery` skill as reference:

```console
python -m x_influencer_discovery eval --actual data/influencers/ai_x_influencers.json --expected ../data/influencers/ai_x_influencers.json --top-n 10
```

---

## Output JSON Shape

The output intentionally has no `limitations` field. See the README in the generated project for the full shape.

---

## Stability Notes

- Public X HTML can change. The extractor is isolated in `extractors.py` so parser fixes are localized.
- Playwright concurrency is capped to avoid hammering public pages.
- If Playwright cannot start, `browser.py` falls back to simple HTTP fetches for stability.
- Optional MongoDB/classification failures do not fail the run; local JSON remains the source of truth.
- Tests cover parsing, scoring, and evaluation without network calls.
