"""
CSV extractor — turns an arbitrary bank-exported CSV into a list of Transaction
objects. Bank CSV exports vary a lot (different column names, some have a single
signed "amount" column, some split "debit"/"credit" into two columns, some put
the newest transaction first, etc). This module auto-detects the layout instead
of assuming a fixed schema.
"""
import re
from datetime import datetime
from pathlib import Path
from typing import List

import pandas as pd

from models import Transaction

DATE_CANDIDATES = ["date", "transaction date", "posting date", "posted date", "value date"]
DESC_CANDIDATES = ["description", "narration", "particulars", "details", "memo", "transaction details"]
AMOUNT_CANDIDATES = ["amount", "transaction amount"]
DEBIT_CANDIDATES = ["debit", "withdrawal", "withdrawal amt", "debit amount", "dr"]
CREDIT_CANDIDATES = ["credit", "deposit", "deposit amt", "credit amount", "cr"]
BALANCE_CANDIDATES = ["balance", "running balance", "closing balance"]

DATE_FORMATS = [
    "%Y-%m-%d", "%d-%m-%Y", "%d/%m/%Y", "%m/%d/%Y", "%d %b %Y",
    "%d-%b-%Y", "%b %d, %Y", "%d.%m.%Y", "%Y/%m/%d",
]


def _norm(col: str) -> str:
    return re.sub(r"\s+", " ", col.strip().lower())


def _find_column(columns, candidates):
    norm_map = {_norm(c): c for c in columns}
    for cand in candidates:
        if cand in norm_map:
            return norm_map[cand]
    # fallback: substring match
    for norm_col, orig in norm_map.items():
        for cand in candidates:
            if cand in norm_col:
                return orig
    return None


def _parse_date(value) -> datetime:
    if isinstance(value, datetime):
        return value
    s = str(value).strip()
    for fmt in DATE_FORMATS:
        try:
            return datetime.strptime(s, fmt)
        except ValueError:
            continue
    # last resort: let pandas guess
    parsed = pd.to_datetime(s, errors="coerce", dayfirst=True)
    if pd.isna(parsed):
        raise ValueError(f"Could not parse date: {value!r}")
    return parsed.to_pydatetime()


def _parse_amount(value) -> float:
    if pd.isna(value):
        return 0.0
    s = str(value).strip()
    if s in ("", "-", "nan"):
        return 0.0
    negative = False
    if s.startswith("(") and s.endswith(")"):
        negative = True
        s = s[1:-1]
    s = s.replace(",", "").replace("₹", "").replace("$", "").replace("INR", "").strip()
    if s.startswith("-"):
        negative = True
        s = s[1:]
    try:
        num = float(s)
    except ValueError:
        return 0.0
    return -num if negative else num


class CSVExtractor:
    """Extracts normalized Transaction objects from a bank CSV export."""

    def extract(self, path: str) -> List[Transaction]:
        path_obj = Path(path)
        df = pd.read_csv(path_obj)
        df.columns = [str(c) for c in df.columns]

        date_col = _find_column(df.columns, DATE_CANDIDATES)
        desc_col = _find_column(df.columns, DESC_CANDIDATES)
        amount_col = _find_column(df.columns, AMOUNT_CANDIDATES)
        debit_col = _find_column(df.columns, DEBIT_CANDIDATES)
        credit_col = _find_column(df.columns, CREDIT_CANDIDATES)
        balance_col = _find_column(df.columns, BALANCE_CANDIDATES)

        if date_col is None or desc_col is None:
            raise ValueError(
                f"Could not detect date/description columns in {path}. "
                f"Found columns: {list(df.columns)}"
            )
        if amount_col is None and (debit_col is None or credit_col is None):
            raise ValueError(
                f"Could not detect amount columns in {path}. "
                f"Found columns: {list(df.columns)}"
            )

        transactions = []
        for _, row in df.iterrows():
            try:
                tx_date = _parse_date(row[date_col]).date()
            except ValueError:
                continue  # skip malformed rows (e.g. footer/summary rows)

            description = str(row[desc_col]).strip()
            if not description or description.lower() == "nan":
                continue

            if amount_col is not None:
                amount = _parse_amount(row[amount_col])
            else:
                debit = _parse_amount(row.get(debit_col, 0))
                credit = _parse_amount(row.get(credit_col, 0))
                amount = credit - abs(debit)  # debit reduces balance

            balance = _parse_amount(row[balance_col]) if balance_col else None

            transactions.append(
                Transaction(
                    date=tx_date,
                    description=description,
                    amount=amount,
                    balance=balance,
                    raw_type="credit" if amount >= 0 else "debit",
                    source_file=path_obj.name,
                )
            )

        return transactions
