"""
Summarizer — turns a categorized transaction list into structured stats and an
optional natural-language narrative (via a free Groq-hosted LLM) describing
spending patterns, notable trends, and anomalies.
"""
from collections import defaultdict
from typing import List, Dict, Any

from models import Transaction
from llm_client import get_client, MODEL


class Summarizer:
    def __init__(self, use_llm_narrative: bool = True, model: str = MODEL):
        self.use_llm_narrative = use_llm_narrative
        self.model = model
        self._client = get_client() if use_llm_narrative else None

    def build_stats(self, transactions: List[Transaction]) -> Dict[str, Any]:
        total_income = sum(t.amount for t in transactions if t.is_income)
        total_expense = sum(-t.amount for t in transactions if t.is_expense)
        net = total_income - total_expense

        by_category: Dict[str, float] = defaultdict(float)
        by_month: Dict[str, Dict[str, float]] = defaultdict(lambda: {"income": 0.0, "expense": 0.0})
        merchant_totals: Dict[str, float] = defaultdict(float)

        for t in transactions:
            if t.is_expense:
                by_category[t.category] += -t.amount
                merchant_totals[t.description] += -t.amount
            month_key = t.date.strftime("%Y-%m")
            if t.is_income:
                by_month[month_key]["income"] += t.amount
            else:
                by_month[month_key]["expense"] += -t.amount

        top_categories = sorted(by_category.items(), key=lambda kv: kv[1], reverse=True)
        top_merchants = sorted(merchant_totals.items(), key=lambda kv: kv[1], reverse=True)[:10]

        dates = [t.date for t in transactions]
        period = {
            "start": min(dates).isoformat() if dates else None,
            "end": max(dates).isoformat() if dates else None,
        }

        return {
            "period": period,
            "transaction_count": len(transactions),
            "total_income": round(total_income, 2),
            "total_expense": round(total_expense, 2),
            "net_savings": round(net, 2),
            "savings_rate_pct": round((net / total_income * 100), 1) if total_income else None,
            "by_category": {k: round(v, 2) for k, v in top_categories},
            "by_month": {
                k: {"income": round(v["income"], 2), "expense": round(v["expense"], 2)}
                for k, v in sorted(by_month.items())
            },
            "top_merchants": [{"merchant": m, "total": round(v, 2)} for m, v in top_merchants],
        }

    def narrative(self, stats: Dict[str, Any]) -> str:
        """Generate a short human-readable narrative summary. Falls back to a
        template-based summary if no free API key / groq client is available."""
        if self._client is not None:
            try:
                prompt = (
                    "Here is a JSON summary of a bank statement's transactions:\n\n"
                    f"{stats}\n\n"
                    "Write a concise, friendly 4-6 sentence financial summary for the "
                    "account holder. Mention total income, total expenses, net "
                    "savings/deficit, the top 2-3 spending categories, and one "
                    "practical, non-judgmental observation or suggestion. Do not "
                    "use markdown headers."
                )
                response = self._client.chat.completions.create(
                    model=self.model,
                    max_tokens=400,
                    messages=[{"role": "user", "content": prompt}],
                )
                return (response.choices[0].message.content or "").strip()
            except Exception:
                pass  # fall through to template

        return self._template_narrative(stats)

    @staticmethod
    def _template_narrative(stats: Dict[str, Any]) -> str:
        top_cats = list(stats["by_category"].items())[:3]
        cat_str = ", ".join(f"{c} (₹{v:,.0f})" for c, v in top_cats) if top_cats else "N/A"
        savings_line = (
            f"You saved ₹{stats['net_savings']:,.0f} ({stats['savings_rate_pct']}% of income)."
            if stats["net_savings"] >= 0
            else f"You spent ₹{-stats['net_savings']:,.0f} more than you earned this period."
        )
        return (
            f"Between {stats['period']['start']} and {stats['period']['end']}, you had "
            f"{stats['transaction_count']} transactions totaling ₹{stats['total_income']:,.0f} in income "
            f"and ₹{stats['total_expense']:,.0f} in expenses. {savings_line} "
            f"Your top spending categories were: {cat_str}."
        )
