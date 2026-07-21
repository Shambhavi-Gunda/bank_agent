"""
Categorizer — assigns a category to each transaction.

Two-tier approach:
1. Fast, free, deterministic keyword/regex rules cover the majority of common
   merchants and transaction types (salary, rent, groceries, fuel, etc).
2. Anything the rules can't confidently classify is batched up and sent to a
   free Groq-hosted LLM in a single structured-output call, so the LLM is only
   used where it adds real value (novel/ambiguous merchant names) instead of
   on every row.

This keeps the pipeline fast and cheap (free) while still handling the long tail.
"""
import json
import re
from typing import List, Dict

from models import Transaction
from llm_client import get_client, MODEL

CATEGORIES = [
    "Income/Salary", "Transfers", "Rent/Mortgage", "Utilities", "Groceries",
    "Dining/Food Delivery", "Shopping", "Transport/Fuel", "Travel",
    "Entertainment/Subscriptions", "Health/Medical", "Insurance",
    "Loan/EMI/Credit Card Payment", "Investments", "Fees/Charges",
    "Education", "Cash Withdrawal", "Uncategorized",
]

# (regex pattern, category, subcategory)
RULES = [
    (r"\bsalary\b|\bpayroll\b|\bstipend\b", "Income/Salary", None),
    (r"\bneft\b.*\bcr\b|\bimps\b.*\bcr\b|\brefund\b", "Transfers", "Incoming transfer"),
    (r"\brent\b|\blandlord\b", "Rent/Mortgage", None),
    (r"\bemi\b|\bloan\b|\bcredit card payment\b|\bcc payment\b", "Loan/EMI/Credit Card Payment", None),
    (r"\belectricity\b|\bwater bill\b|\bgas bill\b|\bbroadband\b|\bpower\b", "Utilities", None),
    (r"\bswiggy\b|\bzomato\b|\bdoordash\b|\buber eats\b|\brestaurant\b|\bcafe\b", "Dining/Food Delivery", None),
    (r"\bbigbasket\b|\bgrocery\b|\bsupermarket\b|\bwalmart\b|\bcostco\b|\bkroger\b|\breliance fresh\b", "Groceries", None),
    (r"\bamazon\b|\bflipkart\b|\bmyntra\b|\bshopping\b|\bmall\b", "Shopping", None),
    (r"\buber\b|\bola\b|\blyft\b|\bfuel\b|\bpetrol\b|\bdiesel\b|\bparking\b", "Transport/Fuel", None),
    (r"\bairbnb\b|\bhotel\b|\bflight\b|\bairlines?\b|\birctc\b|\bmakemytrip\b", "Travel", None),
    (r"\bnetflix\b|\bspotify\b|\bprime video\b|\byoutube\b|\bhotstar\b|\bsubscription\b", "Entertainment/Subscriptions", None),
    (r"\bhospital\b|\bpharmacy\b|\bclinic\b|\bmedical\b|\bapollo\b|\bdoctor\b", "Health/Medical", None),
    (r"\binsurance\b|\blic\b|\bpremium\b", "Insurance", None),
    (r"\bmutual fund\b|\bsip\b|\bzerodha\b|\bstocks?\b|\bbroker\b|\bgroww\b", "Investments", None),
    (r"\bfee\b|\bcharges?\b|\bpenalty\b|\bgst\b(?!.*refund)", "Fees/Charges", None),
    (r"\btuition\b|\bschool\b|\bcollege\b|\buniversity\b|\bcourse\b", "Education", None),
    (r"\batm\b|\bcash withdrawal\b|\bcash wdl\b", "Cash Withdrawal", None),
]

COMPILED_RULES = [(re.compile(p, re.IGNORECASE), cat, sub) for p, cat, sub in RULES]


class Categorizer:
    def __init__(self, use_llm_fallback: bool = True, model: str = MODEL):
        self.use_llm_fallback = use_llm_fallback
        self.model = model
        self._client = get_client() if use_llm_fallback else None

    def categorize(self, transactions: List[Transaction]) -> List[Transaction]:
        unresolved = []
        for tx in transactions:
            matched = self._apply_rules(tx)
            if not matched:
                unresolved.append(tx)

        if unresolved and self._client is not None:
            self._categorize_with_llm(unresolved)
        elif unresolved:
            for tx in unresolved:
                tx.category = "Income/Salary" if tx.amount > 0 else "Uncategorized"
                tx.confidence = 0.3

        return transactions

    def _apply_rules(self, tx: Transaction) -> bool:
        for pattern, category, subcategory in COMPILED_RULES:
            if pattern.search(tx.description):
                tx.category = category
                tx.subcategory = subcategory
                tx.confidence = 0.95
                return True
        return False

    def _categorize_with_llm(self, transactions: List[Transaction], batch_size: int = 40):
        """Ask the LLM to categorize the remaining ambiguous transactions in
        batches, requesting strict JSON output so results can be parsed
        reliably and mapped back by index."""
        for start in range(0, len(transactions), batch_size):
            batch = transactions[start:start + batch_size]
            items = [
                {"i": i, "description": tx.description, "amount": tx.amount}
                for i, tx in enumerate(batch)
            ]
            system_prompt = (
                "You are a bank transaction categorizer. For each transaction, "
                f"assign exactly one category from this fixed list: {CATEGORIES}. "
                "Respond ONLY with a JSON array (no markdown, no prose) of objects "
                'shaped like {"i": <int>, "category": "<category>", "confidence": <0-1 float>}. '
                "The array must have exactly one entry per input item, in any order."
            )
            try:
                response = self._client.chat.completions.create(
                    model=self.model,
                    max_tokens=2000,
                    messages=[
                        {"role": "system", "content": system_prompt},
                        {"role": "user", "content": json.dumps(items)},
                    ],
                )
                text = response.choices[0].message.content or ""
                text = re.sub(r"^```(json)?|```$", "", text.strip(), flags=re.MULTILINE).strip()
                results: List[Dict] = json.loads(text)
                for result in results:
                    idx = result.get("i")
                    if idx is None or idx >= len(batch):
                        continue
                    category = result.get("category", "Uncategorized")
                    if category not in CATEGORIES:
                        category = "Uncategorized"
                    batch[idx].category = category
                    batch[idx].confidence = float(result.get("confidence", 0.6))
            except Exception:
                # If the LLM call fails for any reason, degrade gracefully
                # instead of crashing the whole pipeline.
                for tx in batch:
                    if tx.category == "Uncategorized":
                        tx.confidence = 0.0
