# FinSight — AI-Powered Bank Statement Analysis Agent

**An agentic AI system that ingests raw bank statements (PDF, CSV, or even
plain-English text) and turns them into categorized transactions, spending
analytics, and a conversational financial assistant — running on a free,
zero-cost LLM backend.**

---

## 1. The Problem

Personal and small-business finance data is trapped in unstructured or
semi-structured formats — PDF statements with inconsistent table layouts,
CSV exports where every bank uses different column names, and manual notes
that never get organized. Turning that into "how much did I spend on X last
month" requires either manually building spreadsheet pivot tables, or a
finance app that only supports specific banks and locks your data in.

**FinSight** solves this generically: point it at *any* bank's PDF/CSV, or
just describe your spending in plain English, and it extracts, categorizes,
and lets you ask follow-up questions about it — all running locally except
for LLM calls.

---

## 2. What Makes It "Agentic"

This isn't a fixed `parse → categorize → summarize` script. The core design
decision is exposing each capability as a **tool** that the LLM decides how
and when to invoke, via Groq's OpenAI-compatible function-calling API:

| Tool | Purpose |
|---|---|
| `load_statement(file_path)` | Parse a PDF/CSV/TXT file into categorized transactions |
| `load_statement_text(text)` | Extract transactions directly from a free-form paragraph |
| `get_summary_stats()` | Aggregate totals, category/month breakdowns, top merchants |
| `query_transactions(...)` | Filter individual transactions by category, month, keyword, amount |
| `compute_total(...)` | Sum amounts with filters — the model's preferred way to answer "how much on X" |

The agent runs a **tool-use loop** (`agent.py::chat()`): it sends the
conversation + tool schema to the model, executes whatever tools the model
calls, feeds the results back, and repeats until the model has enough
information to answer in natural language. This means a single agent
handles both:

- **Structured pipeline runs**: "analyze this statement" → loads, categorizes, summarizes end-to-end
- **Open-ended Q&A**: "did I spend more on groceries or dining in March?" → the model chains `compute_total` calls itself, with no new code required

For scripted/batch use (e.g. a nightly job with no human in the loop),
`agent.run_pipeline(file_path)` bypasses the chat loop entirely and runs
deterministically with a single categorization LLM call — faster and
cheaper than a full conversational round-trip.

---

## 3. Architecture

```
                         ┌──────────────────────┐
   PDF / CSV / TXT  ──▶  │   Extraction Layer     │
   or pasted prose       │  (extractors/*.py)      │
                         └───────────┬────────────┘
                                     │  List[Transaction]
                                     ▼
                         ┌──────────────────────┐
                         │   Categorizer          │
                         │  regex rules (~majority)│
                         │  + LLM fallback (tail)   │
                         └───────────┬────────────┘
                                     │  categorized transactions
                                     ▼
                         ┌──────────────────────┐
                         │   Summarizer            │
                         │  stats + LLM narrative   │
                         └───────────┬────────────┘
                                     │
                    ┌────────────────┴─────────────────┐
                    ▼                                    ▼
         run_pipeline() — CLI report            chat() — agentic tool-use loop
         (deterministic, 1 LLM call)            (LLM decides which tools to call)
```

```
bank_agent/
├── models.py                  # Transaction dataclass (single source of truth)
├── llm_client.py               # Shared Groq client + model config (one place to change models)
├── extractors/
│   ├── csv_extractor.py       # Auto-detects columns across arbitrary bank CSV schemas
│   ├── pdf_extractor.py       # pdfplumber table extraction + regex text-line fallback
│   └── text_extractor.py      # LLM-based extraction from free-form prose
├── categorizer.py             # Two-tier: regex rules + batched LLM fallback
├── summarizer.py               # Aggregate stats + LLM-generated narrative
├── agent.py                   # Tool-use orchestration loop (the agentic core)
├── main.py                    # CLI entry point
├── api.py                     # FastAPI web backend (wraps the agent for the browser)
├── static/
│   ├── index.html             # Ledger-styled single-page frontend
│   ├── style.css               # Design system (columnar ledger / passbook aesthetic)
│   └── app.js                  # Upload, results rendering, chat wiring
├── render.yaml                 # Render deployment config
└── requirements.txt
```

~1,100 lines of Python, no agent framework dependency (no LangChain/
LlamaIndex) — the tool-use loop is implemented directly against the LLM
provider's API, which keeps the control flow transparent and easy to reason
about or port to another provider.

---

## 4. Key Technical Decisions

### 4.1 Two-tier categorization (cost + latency optimization)
Rather than sending every transaction to an LLM, `categorizer.py` first runs
~17 compiled regex rules covering common merchant/keyword patterns (salary,
rent, groceries, food delivery, utilities, etc.). This resolves the large
majority of transactions instantly, for free, with zero network calls. Only
the unresolved long tail is batched into a **single structured JSON
request** to the LLM — batching (up to 40 transactions per call, chunked for
larger statements) rather than one call per transaction is what keeps this
economical at scale.

### 4.2 Schema-agnostic ingestion
Bank CSV/PDF exports have no standard schema. `csv_extractor.py` and
`pdf_extractor.py` don't hard-code column names — they detect date,
description, debit/credit, amount, and balance columns from a candidate list
of common header variants (`_find_column`), and fall back to a chain of
date-format parsers. `pdf_extractor.py` layers two strategies: pdfplumber's
table detection for statements with ruled tables, falling back to a
regex-based line matcher (`DATE_TOKEN` / `AMOUNT_TOKEN` patterns) for
statements that render as plain text with no detectable grid.

### 4.3 Graceful degradation without an API key
Every LLM-touching component (`Categorizer`, `Summarizer`) checks for a live
client at construction time and falls back to deterministic behavior if none
is available — rule-based categorization only, and a template-based
narrative summary (`_template_narrative`) instead of an LLM-generated one.
The PDF/CSV pipeline is fully functional with zero API dependency; only
free-text extraction and conversational chat require the LLM.

### 4.4 Stateful conversational context
A subtlety in agent design: when the deterministic pipeline
(`run_pipeline`) loads data *outside* the chat loop, the model has no memory
that data exists. `agent.py::_seed_loaded_context()` injects a system-level
note into the conversation history after every pipeline run, so a later
`chat()` call knows the data is already loaded and shouldn't ask the user to
re-upload it — a common failure mode in agent systems built by composing
independent pipeline stages with a chat layer bolted on.

### 4.5 Forgiving tool-argument matching
LLM-generated tool arguments don't always exactly match internal category
labels (e.g. the model requests `category="Food Delivery"` when the internal
label is `Dining/Food Delivery`). `query_transactions` and `compute_total`
use bidirectional substring matching rather than exact equality, and the
system prompt is seeded with the canonical category list — reducing silent
zero-result failures from near-miss argument values.

### 4.6 Free, swappable LLM backend
The system runs entirely on Groq's free-tier API (OpenAI-compatible,
`openai/gpt-oss-120b`), centralized in `llm_client.py` so the model/provider
is a one-line change. Because the wire format is OpenAI-compatible, swapping
in any other OpenAI-compatible endpoint (self-hosted vLLM, OpenRouter, etc.)
requires no changes outside that file.

---

## 5. Tech Stack

| Layer | Choice | Why |
|---|---|---|
| LLM | Groq (`openai/gpt-oss-120b`), OpenAI-compatible | Free tier, fast LPU inference, no lock-in |
| PDF parsing | `pdfplumber` | Reliable table + text extraction without OCR dependency |
| CSV/tabular | `pandas` | Robust parsing, type coercion, flexible column access |
| Tool-use protocol | Native OpenAI function-calling schema | No agent framework overhead; transparent control flow |
| Language | Python 3.9+ | Fast iteration, rich data/ML ecosystem |

---

## 6. Setup & Usage

### Option A — CLI (local terminal use)

```bash
git clone <your-repo-url>
cd bank_agent
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
export GROQ_API_KEY=your_key    # free at https://console.groq.com/keys
```

```bash
python main.py statement.pdf
python main.py --text "On June 1 I got my salary of 50000. I spent 2000 on groceries."
python main.py statement.pdf --chat
```

### Option B — Web app (FastAPI backend + browser frontend)

The same agent is exposed as a web API (`api.py`) with a full browser
frontend (`static/`) — a ledger-styled single-page app for uploading a
statement or describing it in words, viewing the categorized breakdown, and
chatting with the agent about it.

Run locally:
```bash
pip install -r requirements.txt
export GROQ_API_KEY=your_key
uvicorn api:app --reload
# open http://127.0.0.1:8000
```

**API surface:**

| Endpoint | Method | Purpose |
|---|---|---|
| `/api/analyze` | POST (multipart: `file` *or* `text`) | Runs the full pipeline, returns `{session_id, stats, transactions}` |
| `/api/chat` | POST (JSON: `{session_id, message}`) | One turn of the agent's tool-use loop, returns `{reply}` |
| `/api/health` | GET | Liveness check |
| `/` | GET | Serves the frontend |

Session state (the loaded `BankStatementAgent` instance, including its
categorized transactions and chat history) lives in an in-memory dict keyed
by a UUID handed to the frontend on `/api/analyze` and echoed back on every
`/api/chat` call — see §7 for why this matters for deployment.

### Deploying to Render

1. Push this repo to GitHub (see §10 below if you haven't already).
2. In the Render dashboard: **New → Web Service**, connect the repo.
   Render will detect `render.yaml` and pre-fill the build/start commands —
   or set them manually:
   - **Build command**: `pip install -r requirements.txt`
   - **Start command**: `uvicorn api:app --host 0.0.0.0 --port $PORT --workers 1`
3. Under **Environment**, add `GROQ_API_KEY` with your free Groq key
   (`render.yaml` marks it `sync: false` deliberately — real keys should
   never be committed to the repo; set it in the dashboard instead).
4. Deploy. Render assigns a public URL (`https://<service-name>.onrender.com`)
   serving both the API and the frontend.

**Why `--workers 1` matters:** session state is a plain in-memory Python
dict, not backed by a shared store like Redis. With more than one worker
process, a `/api/chat` request could land on a different worker than the one
holding that session's agent, and get a 404 "Session not found." One worker
keeps this simple for a demo deployment; see §7 for how to fix it properly
for production. Render's free tier also spins the service down after
inactivity — the first request after idle will be slow (cold start) and any
in-memory sessions from before the spin-down are lost.

Programmatic use (either mode):
```python
from agent import BankStatementAgent

agent = BankStatementAgent()
stats = agent.run_pipeline("statement.pdf")
print(stats["narrative"], stats["by_category"])
print(agent.chat("Did I spend more on shopping or dining?"))
```

---

## 7. Current Limitations (honest, for the pitch)

- **PDF sign inference is heuristic** in the text-fallback path (no table
  detected): debit/credit is inferred from a leading `-`/parentheses, which
  fails on statements that print all amounts unsigned with a separate
  indicator column. Table-based extraction (the common case) doesn't have
  this limitation.
- **Free-text extraction reliability** depends entirely on the LLM correctly
  parsing amounts/dates out of prose — meaningfully less reliable than
  structured CSV/PDF parsing, and always requires the LLM (no offline
  fallback).
- **In-memory session state** (web mode) is a single-process dict — see §6
  for why `--workers 1` is required as deployed, and what a real fix (Redis
  or a DB-backed session store) would look like for multi-worker/production
  scale.
- **Groq free-tier rate limits** (~1,000 req/day, several thousand
  tokens/min depending on model) are fine for personal use but would need a
  paid tier or self-hosted model for production/multi-user scale.
- **No auth/multi-tenancy** — this is a single-user local tool, not a
  deployed service, as-is.

---

## 8. Roadmap Ideas

- Swap the CLI for a lightweight web UI (FastAPI + simple frontend) with
  drag-and-drop upload
- Add a persistence layer (SQLite) for multi-statement history and
  month-over-month trend queries
- Add anomaly/fraud-flagging as a tool (e.g. flag transactions that deviate
  from a merchant's historical pattern)
- Multi-currency support beyond the current ₹ default
- Export categorized data to common budgeting tools (YNAB, Mint-style CSV)
- Self-hosted model option (e.g. local Ollama) for zero external dependency

---

## 9. License / Attribution

Built as a demonstration of agentic tool-use design patterns for financial
document processing. Uses Groq's free API tier for inference — see
[Groq's terms](https://groq.com/terms-of-use) for usage limits and policies.

---

## 10. Getting this onto GitHub

```bash
cd bank_agent
git init
git add .
git commit -m "Initial commit: FinSight agentic bank statement analyzer"
git remote add origin https://github.com/<your-username>/<your-repo>
git branch -M main
git push -u origin main
```

The included `.gitignore` excludes `venv/`, `__pycache__/`, any `.env`
files, and generated `*_categorized.csv` output — so no secrets or personal
financial data end up in the repo. Set `GROQ_API_KEY` as an actual
environment variable (locally) or a Render dashboard secret (deployed),
never hard-coded in a committed file.