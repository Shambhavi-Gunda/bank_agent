"""
Core data models used across the bank statement agent.
"""
from dataclasses import dataclass, field, asdict
from datetime import date
from typing import Optional


@dataclass
class Transaction:
    """A single normalized bank transaction."""
    date: date
    description: str
    amount: float                  # positive = money in, negative = money out
    balance: Optional[float] = None
    raw_type: Optional[str] = None  # "debit" / "credit" / "" if unknown
    category: str = "Uncategorized"
    subcategory: Optional[str] = None
    source_file: Optional[str] = None
    confidence: float = 0.0         # confidence of the categorization (0-1)

    def to_dict(self) -> dict:
        d = asdict(self)
        d["date"] = self.date.isoformat()
        return d

    @property
    def is_income(self) -> bool:
        return self.amount > 0

    @property
    def is_expense(self) -> bool:
        return self.amount < 0
