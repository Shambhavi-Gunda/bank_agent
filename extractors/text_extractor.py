"""
Text extractor — turns a free-form paragraph description of transactions
(typed by the user, or pasted from a .txt file) into structured Transaction
objects, using the LLM to do the extraction.

This is inherently less reliable than the CSV/PDF extractors, which parse
exact structured data. Prose input relies on the model correctly reading
amounts, dates, and directions (income vs expense) out of natural language,
so always spot-check the categorized CSV output. If a transaction has no
explicit date, extraction falls back to today's date.
"""
import json
import re
from datetime import date, datetime
from typing import List

from models import Transaction
from llm_client import get_client, MODEL

EXTRACTION_SYSTEM_PROMPT = """You extract structured bank transactions from a free-form \
paragraph written by a user describing their income and spending.

For each distinct transaction you find, output an object with:
- "date": ISO date YYYY-MM-DD. If no date/month is mentioned for a transaction, use today's date: {today}.
- "description": short description of the transaction (merchant/source/purpose).
- "amount": a number. POSITIVE for money received (salary, refund, deposit, etc), \
NEGATIVE for money spent (purchases, bills, rent, withdrawals, etc).

Respond ONLY with a JSON array of these objects, no markdown fences, no prose, no explanation. \
If you find no transactions, respond with an empty array []."""


class TextExtractor:
    def __init__(self, model: str = MODEL):
        self.model = model
        self._client = get_client()

    def extract(self, text: str, source_name: str = "pasted text") -> List[Transaction]:
        if self._client is None:
            raise RuntimeError(
                "GROQ_API_KEY is not set (or 'groq' isn't installed) — free-text "
                "extraction requires the LLM. Get a free key at "
                "https://console.groq.com/keys"
            )

        today = date.today().isoformat()
        response = self._client.chat.completions.create(
            model=self.model,
            max_tokens=3000,
            messages=[
                {"role": "system", "content": EXTRACTION_SYSTEM_PROMPT.format(today=today)},
                {"role": "user", "content": text},
            ],
        )
        raw = response.choices[0].message.content or "[]"
        raw = re.sub(r"^```(json)?|```$", "", raw.strip(), flags=re.MULTILINE).strip()

        try:
            items = json.loads(raw)
        except json.JSONDecodeError:
            raise ValueError(
                "Could not parse transactions from that text — try rephrasing with "
                "clearer amounts and dates (e.g. 'On June 5th I spent 500 on groceries')."
            )

        transactions = []
        for item in items:
            try:
                tx_date = datetime.strptime(item["date"], "%Y-%m-%d").date()
            except (KeyError, ValueError):
                tx_date = date.today()
            description = str(item.get("description", "")).strip()
            if not description:
                continue
            try:
                amount = float(item.get("amount", 0))
            except (TypeError, ValueError):
                continue
            transactions.append(
                Transaction(
                    date=tx_date,
                    description=description,
                    amount=amount,
                    raw_type="credit" if amount >= 0 else "debit",
                    source_file=source_name,
                )
            )
        return transactions
