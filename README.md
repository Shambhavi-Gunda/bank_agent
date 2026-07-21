# AI-Powered Bank Statement Analysis Agent

Parses PDF/CSV bank statements, categorizes transactions, and generates
financial summaries — with an agentic layer that lets an LLM decide which
tools to call, and answer free-form questions about your finances.

Uses **Groq's free API** (no credit card required) — fast, OpenAI-compatible,
and runs open-weight models like GPT-OSS-120B at no cost within the free tier.

## Architecture

```
bank_agent/
├── models.py                  # Transaction dataclass
├── llm_client.py               # Shared Groq client + model config
├── extractors/
│   ├── csv_extractor.py       # Auto-detects columns in any bank CSV export
│   └── pdf_extractor.py       # pdfplumber table extraction + regex text fallback
├── categorizer.py             # Rule-based keyword rules + LLM fallback for the long tail
├── summarizer.py              # Stats (totals, by category/month, top merchants) + narrative
├── agent.py                   # Agentic orchestrator (LLM tool-use loop via Groq)
├── main.py                    # CLI entry point
└── requirements.txt
```

### Why "agentic"

Rather than hard-coding `parse → categorize → summarize` as the only path,
`agent.py` exposes each stage as a **tool** to the LLM:

- `load_statement(file_path)`
- `get_summary_stats()`
- `query_transactions(category, month, keyword, min_amount, max_amount)`
- `compute_total(category, month, transaction_type)`

The model decides which tools to call and in what order based on what you ask
("analyze this statement" vs. "how much did I spend on food delivery in
March vs April" vs. "show me transactions over ₹5000"). This means the same
agent handles both full-pipeline analysis and open-ended follow-up Q&A
without new code paths.

For batch/scripted use where you don't need conversational Q&A, call
`agent.run_pipeline(file_path)` directly — it runs the same steps
deterministically with a single categorization LLM call, no chat loop.

### Two-tier categorization

Most transactions are matched instantly by regex rules in `categorizer.py`
(salary, rent, groceries, dining, utilities, etc. — extend `RULES` for your
own bank's merchant naming). Only the unmatched long tail is sent to the LLM
in one batched, structured-JSON call — keeping the pipeline fast and cheap
while still handling unfamiliar merchant names.

## Setup

### 1. Get a free Groq API key
Go to **https://console.groq.com/keys**, sign up (no credit card needed),
and create an API key.

### 2. Create a virtual environment and install dependencies
```bash
cd bank_agent
python3 -m venv venv
source venv/bin/activate        # Windows: venv\Scripts\activate
pip install -r requirements.txt
```

### 3. Set your API key
```bash
export GROQ_API_KEY=your_key_here          # Windows PowerShell: $env:GROQ_API_KEY="your_key_here"
```

## Usage

```bash
# Full pipeline: parse, categorize, summarize, save categorized CSV
python main.py statement.pdf
python main.py statement.csv

# Then chat about it
python main.py statement.pdf --chat
```

Example chat session:

```
You: how much did I spend on food delivery last month?
Agent: You spent ₹1,050 on Dining/Food Delivery (2 transactions: Swiggy ₹450, Zomato ₹600).

You: what were my biggest expenses?
Agent: Your largest expense was Rent (₹25,000), followed by an ATM withdrawal (₹5,000)
and groceries at BigBasket (₹3,200).
```

### Programmatic use

```python
from agent import BankStatementAgent

agent = BankStatementAgent()
stats = agent.run_pipeline("statement.pdf")
print(stats["narrative"])
print(stats["by_category"])

# Follow-up Q&A on the same loaded data
print(agent.chat("Did I spend more on shopping or dining?"))
```

## Notes / things to know

- **Groq free tier limits**: rate limits vary by model (roughly 1,000
  requests/day and 6,000–12,000 tokens/minute on the models used here as of
  mid-2026). Fine for personal use / testing; check
  https://console.groq.com/docs/rate-limits for current numbers.
- **Model names change**: Groq periodically deprecates/renames models. If
  `llm_client.py`'s `MODEL` stops working, check
  https://console.groq.com/docs/models and update it there (one place, used
  everywhere).
- **CSV/PDF layouts vary a lot by bank.** The extractors auto-detect common
  header names (`date`, `description`, `debit`/`credit`, `balance`, etc.) and
  several date formats. For a specific bank's format, check
  `extractors/csv_extractor.py`'s `*_CANDIDATES` lists and
  `extractors/pdf_extractor.py`'s header lists, and add any missing variants.
- **PDF text-fallback sign detection is heuristic.** When a PDF has no
  detectable table, the debit/credit sign is inferred from a leading `-` or
  parentheses in the amount. Statements that print all amounts as unsigned
  positive numbers in a single column will need a bank-specific adjustment.
- **No LLM calls run without `GROQ_API_KEY`.** The pipeline still works —
  rules cover common merchants, and uncategorized items simply stay
  `Uncategorized` with a template-based summary — but you won't get long-tail
  categorization or the chat feature.
- **Currency symbol** in `summarizer.py`'s template narrative defaults to ₹;
  change it if your statements are in a different currency.
- **Security**: statement data contains sensitive PII/financial data — this
  code processes files locally except for the categorization/summary/chat
  calls, which send transaction descriptions and amounts (not account
  numbers) to the Groq API. Review your own privacy comfort level before
  sending real financial data to any third-party API, even a free one.
