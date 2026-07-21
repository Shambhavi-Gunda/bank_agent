"""
PDF extractor — pulls transaction rows out of bank statement PDFs.

Strategy (in order of preference):
1. Table extraction via pdfplumber (works for statements with clean grid/ruled
   tables — most banks).
2. Line-by-line regex extraction as a fallback for statements that render as
   plain text without detectable table borders.

Both strategies feed into the same date/amount normalization used by the CSV
extractor so downstream code never has to care which path was used.
"""
import re
from datetime import datetime
from pathlib import Path
from typing import List, Optional

import pdfplumber

from models import Transaction
from extractors.csv_extractor import _parse_date, _parse_amount, _norm

DATE_TOKEN = r"(\d{1,2}[/\-.]\d{1,2}[/\-.]\d{2,4}|\d{1,2}\s+[A-Za-z]{3,9}\s+\d{2,4}|[A-Za-z]{3,9}\s+\d{1,2},?\s+\d{2,4})"
AMOUNT_TOKEN = r"[-(]?\$?₹?\s?[\d,]+\.\d{2}\)?"

# a text line that looks like: DATE  DESCRIPTION...  AMOUNT  [BALANCE]
LINE_PATTERN = re.compile(
    rf"^\s*{DATE_TOKEN}\s+(.*?)\s+({AMOUNT_TOKEN})(?:\s+({AMOUNT_TOKEN}))?\s*$"
)

DATE_CANDIDATES_HEADERS = ["date", "transaction date", "value date", "posting date"]
DESC_HEADERS = ["description", "narration", "particulars", "details"]
DEBIT_HEADERS = ["debit", "withdrawal", "dr"]
CREDIT_HEADERS = ["credit", "deposit", "cr"]
AMOUNT_HEADERS = ["amount"]
BALANCE_HEADERS = ["balance"]


def _try_parse_date(token: str) -> Optional[datetime]:
    try:
        return _parse_date(token)
    except ValueError:
        return None


class PDFExtractor:
    """Extracts normalized Transaction objects from a bank statement PDF."""

    def extract(self, path: str) -> List[Transaction]:
        path_obj = Path(path)
        transactions: List[Transaction] = []

        with pdfplumber.open(path_obj) as pdf:
            for page in pdf.pages:
                transactions.extend(self._extract_tables(page, path_obj.name))

            if not transactions:
                # Fall back to raw text parsing if no tables were detected
                with pdfplumber.open(path_obj) as pdf2:
                    for page in pdf2.pages:
                        transactions.extend(self._extract_text_lines(page, path_obj.name))

        return transactions

    # ---- strategy 1: table extraction -----------------------------------
    def _extract_tables(self, page, source_name: str) -> List[Transaction]:
        results = []
        tables = page.extract_tables()
        for table in tables:
            if not table or len(table) < 2:
                continue
            header = [_norm(str(c or "")) for c in table[0]]

            date_idx = self._find_idx(header, DATE_CANDIDATES_HEADERS)
            desc_idx = self._find_idx(header, DESC_HEADERS)
            debit_idx = self._find_idx(header, DEBIT_HEADERS)
            credit_idx = self._find_idx(header, CREDIT_HEADERS)
            amount_idx = self._find_idx(header, AMOUNT_HEADERS)
            balance_idx = self._find_idx(header, BALANCE_HEADERS)

            if date_idx is None or desc_idx is None:
                continue
            if amount_idx is None and (debit_idx is None or credit_idx is None):
                continue

            for row in table[1:]:
                if row is None or len(row) <= max(date_idx, desc_idx):
                    continue
                date_val = _try_parse_date(str(row[date_idx] or ""))
                if date_val is None:
                    continue
                description = str(row[desc_idx] or "").strip().replace("\n", " ")
                if not description:
                    continue

                if amount_idx is not None:
                    amount = _parse_amount(row[amount_idx])
                else:
                    debit = _parse_amount(row[debit_idx]) if debit_idx < len(row) else 0.0
                    credit = _parse_amount(row[credit_idx]) if credit_idx < len(row) else 0.0
                    amount = credit - abs(debit)

                balance = None
                if balance_idx is not None and balance_idx < len(row):
                    balance = _parse_amount(row[balance_idx])

                results.append(
                    Transaction(
                        date=date_val.date(),
                        description=description,
                        amount=amount,
                        balance=balance,
                        raw_type="credit" if amount >= 0 else "debit",
                        source_file=source_name,
                    )
                )
        return results

    @staticmethod
    def _find_idx(header, candidates) -> Optional[int]:
        for cand in candidates:
            for i, col in enumerate(header):
                if cand in col:
                    return i
        return None

    # ---- strategy 2: plain-text line matching ----------------------------
    def _extract_text_lines(self, page, source_name: str) -> List[Transaction]:
        results = []
        text = page.extract_text() or ""
        for line in text.split("\n"):
            match = LINE_PATTERN.match(line.strip())
            if not match:
                continue
            date_str, description, amount_str, balance_str = match.groups()
            date_val = _try_parse_date(date_str)
            if date_val is None:
                continue
            amount = _parse_amount(amount_str)
            balance = _parse_amount(balance_str) if balance_str else None

            results.append(
                Transaction(
                    date=date_val.date(),
                    description=description.strip(),
                    amount=amount,
                    balance=balance,
                    raw_type="credit" if amount >= 0 else "debit",
                    source_file=source_name,
                )
            )
        return results
