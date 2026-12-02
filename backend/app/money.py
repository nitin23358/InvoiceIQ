"""Fixed-point money helpers. Binary floats are never used for financial values."""
from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

ZERO = Decimal("0.00")
CENT = Decimal("0.01")


def D(value) -> Decimal:
    """Convert to Decimal without going through float."""
    if value is None:
        return ZERO
    if isinstance(value, Decimal):
        return value
    if isinstance(value, float):
        # Floats should not reach here; convert via repr to avoid binary artefacts.
        return Decimal(repr(value))
    return Decimal(str(value))


def q2(value) -> Decimal:
    return D(value).quantize(CENT, rounding=ROUND_HALF_UP)


def q3(value) -> Decimal:
    return D(value).quantize(Decimal("0.001"), rounding=ROUND_HALF_UP)


_NUM_CHARS = re.compile(r"[^0-9,.\-()]")


def parse_amount(text: str | None) -> Decimal | None:
    """Parse amounts like '1,23,456.78', '12,345.00', '(1,200.00)', 'INR 4,500', '1.234,56'.

    Returns None when the text does not contain a parseable number.
    """
    if text is None:
        return None
    s = str(text).strip()
    if not s:
        return None
    negative = s.startswith("(") and s.endswith(")") or s.startswith("-")
    s = _NUM_CHARS.sub("", s).strip("()-")
    if not s or not re.search(r"\d", s):
        return None
    if "," in s and "." in s:
        if s.rfind(",") > s.rfind("."):  # European style 1.234,56
            s = s.replace(".", "").replace(",", ".")
        else:
            s = s.replace(",", "")
    elif "," in s:
        last = s.split(",")[-1]
        if len(last) == 2 and s.count(",") == 1 and len(s.split(",")[0]) > 3:
            s = s.replace(",", ".")  # 1234,56
        elif len(last) == 2 and s.count(",") == 1:
            s = s.replace(",", ".")
        else:
            s = s.replace(",", "")
    if s.count(".") > 1:
        parts = s.split(".")
        s = "".join(parts[:-1]) + "." + parts[-1]
    try:
        val = Decimal(s)
    except InvalidOperation:
        return None
    return -val if negative else val


def fmt_money(value, currency: str | None = "INR") -> str:
    if value is None:
        return "—"
    v = q2(value)
    cur = currency or ""
    if cur == "INR":
        # Indian digit grouping: 12,34,567.89
        sign = "-" if v < 0 else ""
        v = abs(v)
        whole, frac = f"{v:.2f}".split(".")
        if len(whole) > 3:
            head, tail = whole[:-3], whole[-3:]
            groups = []
            while len(head) > 2:
                groups.insert(0, head[-2:])
                head = head[:-2]
            if head:
                groups.insert(0, head)
            whole = ",".join(groups + [tail])
        return f"INR {sign}{whole}.{frac}"
    return f"{cur} {v:,.2f}".strip()


def to_str(value) -> str | None:
    return None if value is None else str(q2(value))
