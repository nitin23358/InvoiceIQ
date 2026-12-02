"""Low-level parsers for dates, amounts, identifiers and normalisation."""
from __future__ import annotations

import re
from datetime import date
from decimal import Decimal

from ..money import parse_amount

MONTHS = {
    m: i + 1
    for i, ms in enumerate(
        [
            ("jan", "january"),
            ("feb", "february"),
            ("mar", "march"),
            ("apr", "april"),
            ("may",),
            ("jun", "june"),
            ("jul", "july"),
            ("aug", "august"),
            ("sep", "sept", "september"),
            ("oct", "october"),
            ("nov", "november"),
            ("dec", "december"),
        ]
    )
    for m in ms
}

_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|jun(?:e)?|jul(?:y)?|aug(?:ust)?|sep(?:t(?:ember)?)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)"

DATE_PATTERNS = [
    ("ymd", re.compile(r"\b(\d{4})[-/.](\d{1,2})[-/.](\d{1,2})\b")),
    ("dmy", re.compile(r"\b(\d{1,2})[-/.](\d{1,2})[-/.](\d{4})\b")),
    ("d_mon_y", re.compile(rf"\b(\d{{1,2}})(?:st|nd|rd|th)?[\s\-/.,]+{_MON}[\s\-/.,]+(\d{{4}})\b", re.I)),
    ("mon_d_y", re.compile(rf"\b{_MON}[\s\-/.]+(\d{{1,2}})(?:st|nd|rd|th)?,?[\s\-/.]+(\d{{4}})\b", re.I)),
]


def parse_date(text: str | None) -> tuple[date | None, bool, str | None]:
    """Return (date, ambiguous, matched_text). Day-first is assumed for dd/mm/yyyy
    (Indian convention) unless the values make that impossible."""
    if not text:
        return None, False, None
    for kind, pat in DATE_PATTERNS:
        m = pat.search(text)
        if not m:
            continue
        try:
            if kind == "ymd":
                y, mo, d = int(m.group(1)), int(m.group(2)), int(m.group(3))
                return date(y, mo, d), False, m.group(0)
            if kind == "dmy":
                a, b, y = int(m.group(1)), int(m.group(2)), int(m.group(3))
                if a > 12 or b <= 12 and a <= 12:
                    ambiguous = a <= 12 and b <= 12 and a != b
                    return date(y, b, a), ambiguous, m.group(0)
                return date(y, a, b), False, m.group(0)  # mm/dd/yyyy (b>12)
            if kind == "d_mon_y":
                return date(int(m.group(3)), MONTHS[m.group(2).lower()[:3]], int(m.group(1))), False, m.group(0)
            if kind == "mon_d_y":
                return date(int(m.group(3)), MONTHS[m.group(1).lower()[:3]], int(m.group(2))), False, m.group(0)
        except (ValueError, KeyError):
            # matched shape but impossible value (e.g. 31/02/2026) -> invalid date
            return None, False, m.group(0)
    return None, False, None


_PCT = re.compile(r"\(?@?\s*\d+(?:\.\d+)?\s*%\)?")
# 1st form: mixed separators - OCR reading a comma as a dot ("3.042.00") or European style ("1.234,56")
_MONEY = re.compile(r"\(?-?\d{1,3}(?:[.,]\d{2,3})+[.,]\d{2}(?!\d)\)?|\(?-?\d{1,3}(?:,\d{2,3})+(?:\.\d{1,2})?\)?|\(?-?\d+(?:\.\d{1,2})?\)?")


def ocr_fix_digits(s: str) -> str:
    """Fix common OCR confusions inside numeric tokens (O->0, l/I->1, S->5)."""

    def fix(m):
        return m.group(0).translate(str.maketrans({"O": "0", "o": "0", "l": "1", "I": "1", "S": "5"}))

    return re.sub(r"(?<=[\d,.])[OolIS](?=[\d,.])|(?<=\d)[Oo]\b", fix, s)


_LABEL_FIXES = [(re.compile(p), r) for p, r in [(r"\bBi(?:l1|1l|11)\b", "Bill"), (r"\b[1l|]nvoice\b", "Invoice"), (r"\b[1l|]nv\b", "Inv"),
                                                (r"\bP\.\s?0\.", "P.O."), (r"\bP0(?=[\s:#.-])", "PO")]]


def ocr_fix_labels(s: str) -> str:
    """Repair look-alike characters in the few words the parser uses as labels (OCR rows only)."""
    for pat, repl in _LABEL_FIXES:
        s = pat.sub(repl, s)
    return s


def money_tokens(text: str) -> list[tuple[Decimal, str]]:
    """All monetary-looking numbers in text, excluding percentages."""
    cleaned = _PCT.sub(" ", text)
    out = []
    for m in _MONEY.finditer(cleaned):
        tok = m.group(0)
        val = parse_amount(tok)
        if val is not None:
            out.append((val, tok))
    return out


def norm_token(s: str | None) -> str:
    """Normalise identifiers: upper-case alphanumerics only."""
    if not s:
        return ""
    return re.sub(r"[^A-Z0-9]", "", s.upper())


_OCR_CONFUSABLE = str.maketrans({"O": "0", "Q": "0", "D": "0", "I": "1", "L": "1", "Z": "2", "S": "5", "B": "8", "G": "6"})


def norm_invoice_number(s: str | None) -> str:
    """Business normalisation of invoice numbers: strip punctuation/case and drop
    leading 'INV'/'NO' noise. Two invoices with equal output are the same number."""
    t = norm_token(s)
    t = re.sub(r"^(INVOICE|INV|NO|BILL)(?=\d|[A-Z]{1,4}\d)", "", t)
    return t


def confusable_key(s: str | None) -> str:
    """Key that also collapses OCR-confusable characters (used for near-duplicates)."""
    return norm_invoice_number(s).translate(_OCR_CONFUSABLE).lstrip("0")


def norm_company(s: str | None) -> str:
    if not s:
        return ""
    t = s.lower().replace("&", " and ")
    t = re.sub(r"[^a-z0-9 ]", " ", t)
    t = re.sub(
        r"\b(private|pvt|limited|ltd|llp|inc|incorporated|co|company|corp|corporation|the|india|m s|ms)\b", " ", t
    )
    return re.sub(r"\s+", " ", t).strip()


GSTIN_RE = re.compile(r"\b\d{2}[A-Z]{5}\d{4}[A-Z][1-9A-Z]Z[0-9A-Z]\b")
IFSC_RE = re.compile(r"\b[A-Z]{4}0[A-Z0-9]{6}\b")
CURRENCY_PATTERNS = [
    ("INR", re.compile(r"\bINR\b|₹|\bRs\.?(?=\s|\d)|\brupees\b", re.I)),
    ("USD", re.compile(r"\bUSD\b|US\$|\$")),
    ("EUR", re.compile(r"\bEUR\b|€")),
    ("GBP", re.compile(r"\bGBP\b|£")),
]
