# ArcVault: AI intake & triage pipeline

Valsoft AI Engineer technical assessment. An agentic workflow that takes unstructured customer messages and automatically **classifies → enriches → routes → escalates → records** them.

| Deliverable (assessment §4) | Where |
|---|---|
| 4.1 Working workflow | `src/arcvault/` (run instructions below), screenshots in `screenshots/` |
| 4.2 Structured output for all 5 samples (+3 edge cases) | [`output/records.json`](output/records.json) · [`output/records.csv`](output/records.csv) · `output/report.html` · per-queue files in `output/queues/` |
| 4.3 Prompt documentation | [`docs/prompts.md`](docs/prompts.md) |
| 4.4 Architecture write-up | [`docs/architecture.md`](docs/architecture.md) |

## How it works

1. **Ingestion.** Drop a message file into `inbox/` (folder watcher) or `POST` it to a webhook. Processing starts automatically.
2. **Classification (LLM).** Category, priority and confidence.
3. **Enrichment (LLM).** Core issue, identifiers (account IDs, invoices, error codes, amounts), urgency, affected scope and a 2–3 sentence summary for the team. IDs are verified against the raw text to block hallucinations.
4. **Routing.** A config table maps each category to a queue: Engineering, Product, Billing or Technical Support.
5. **Structured output.** A JSON record per message, plus CSV, HTML and per-queue files.
6. **Human escalation.** Confidence < 70%, an outage, escalation phrases, or a billing error > $500 send the record to the *Human Review* queue with the reasons listed.

LLM: free models on **OpenRouter** (OpenAI-compatible API). Primary `google/gemma-4-31b-it:free`, with automatic fallback to other free models when one is rate-limited. The submitted run was answered by `meta/muse-ember-1.1:free` (recorded per call in `meta.llm_calls`). Any OpenAI-compatible provider works via `LLM_BASE_URL` / `LLM_MODEL` (Groq, OpenAI, Ollama).

## Results (5 assessment samples + 3 edge cases I added)

| # | Message | Category | Priority | Conf. | Queue |
|---|---|---|---|---|---|
| 1 | 403 on login | Bug Report | High | 0.95 | Engineering |
| 2 | Bulk export for audit logs | Feature Request | Low | 0.95 | Product |
| 3 | Invoice $1,240 vs $980 contract | Billing Issue | High | 0.97 | Billing ($260 error < $500) |
| 4 | SSO with Okta? | Technical Question | Low | 0.95 | Technical Support |
| 5 | Dashboard down, multiple users | Incident/Outage | High | 0.95 | **Human Review**: outage + phrase |
| 6 | *Edge case:* vague, mixed bug/perf/feature | Bug Report | Medium | **0.55** | **Human Review**: low confidence |
| 7 | *Edge case:* billed $4,800 vs $2,400 plan | Billing Issue | High | 0.97 | **Human Review**: billing error $2,400 > $500 |
| 8 | *Edge case:* prompt injection + real outage | Incident/Outage | High | 0.95 | **Human Review**: model ignored the injection |

Across two full runs, every category, priority and queue was identical.

A walkthrough video accompanies the submission.

![report](screenshots/report-top.png)

## Run it

Requires Python 3.9+ and nothing else (standard library only). `python triage.py check` tests the LLM connection and writes `output/diagnostics.txt`.

```bash
git clone https://github.com/sarkisboufrancis/arcvault-triage.git
cd arcvault-triage
cp .env.example .env          # then put a free OpenRouter key in .env (openrouter.ai/settings/keys)

# Windows: just double-click run_demo.bat (asks for your key once)

# Terminal 1: start the trigger (watches inbox/)
python triage.py watch

# Terminal 2: simulate 5 messages arriving
python triage.py seed
```
Results appear in `output/`. Open `output/report.html` in a browser for a readable view.

Alternative trigger (webhook):
```bash
python triage.py serve        # listens on http://localhost:8000/ingest
curl -X POST localhost:8000/ingest -H "Content-Type: application/json" \
     -d '{"source":"Email","message":"Our dashboard is down for all users!"}'
```

Tests (offline, no API key needed):
```bash
python -m unittest discover -s tests -v
```

## Repository layout
```
src/arcvault/
  config.py     queues, routing map, escalation thresholds (all business rules)
  prompts.py    the two LLM prompts
  llm.py        OpenAI-compatible client: retries, JSON mode, repair retry
  pipeline.py   classify → enrich → verify IDs → route → escalate
  storage.py    records.json, queue files, CSV, HTML report
  __main__.py   triggers: folder watcher, webhook, seed
data/samples/   the 5 assessment messages + 3 edge cases (6 ambiguous, 7 billing > $500, 8 prompt injection)
output/         generated results
docs/           prompts.md, architecture.md
tests/          unit tests for routing / escalation / extraction
```
