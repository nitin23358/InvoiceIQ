"""Deterministic, layout-aware invoice field extractor.

Works on visual rows (with column breaks) produced by ``text.py`` for both native
PDF text and OCR output. Every value it returns is copied from the document and
carries the row it came from as evidence - nothing is inferred or invented.
"""
from __future__ import annotations

import re
from decimal import Decimal

from ..config import get_settings
from ..money import q2
from .parsing import (
    CURRENCY_PATTERNS,
    GSTIN_RE,
    IFSC_RE,
    money_tokens,
    norm_company,
    ocr_fix_digits,
    ocr_fix_labels,
    parse_date,
)
from .schema import ExtractionResult, FieldValue, LineItem
from .text import DocumentText, Row

# ----------------------------------------------------------------------------- label patterns
INV_NO = re.compile(
    r"(?:(?:tax\s+|commercial\s+)?invoice|inv|bill)\s*(?:no\.?|number|num\.?|#|id)\s*[:#.\-]?\s*"
    r"|invoice\s*:\s*(?=[A-Z0-9-]*\d)",
    re.I,
)
CREDIT_NO = re.compile(r"credit\s*(?:note|memo)\s*(?:no\.?|number|#)\s*[:#.\-]?\s*", re.I)
ID_TOKEN = re.compile(r"[A-Z0-9][A-Z0-9\-/_.]*[A-Z0-9]|[0-9]+", re.I)
INV_DATE = re.compile(
    r"(?:invoice|inv\.?|bill|issue|document|credit\s+note)\s*date|date\s+of\s+(?:issue|invoice)|dated|^date\b|\bdate\s*:", re.I
)
DUE_DATE = re.compile(r"due\s*date|payment\s*due|due\s*on|pay\s*by|due\s*:", re.I)
PO_LABEL = re.compile(
    r"(?:purchase\s*order|p\.\s?o\.|\bpo\b)\s*(?:no\.?|number|num|#|ref(?:erence)?)?\s*[:#.\-]?\s*"
    r"|(?:your|customer|buyer)\s*(?:order|ref(?:erence)?|po)\s*(?:no\.?|#)?\s*[:#.\-]?\s*"
    r"|order\s*ref(?:erence)?\s*[:#.\-]?\s*",
    re.I,
)
PO_ANYWHERE = re.compile(r"\bPO[-/ ]?\d{2,4}[-/]?\d{2,6}\b|\b45\d{8}\b", re.I)

TOTAL_LABELS = [
    (5, re.compile(r"grand\s*total|total\s*amount\s*(?:due|payable)|amount\s*payable|total\s*payable|net\s*payable", re.I)),
    (4, re.compile(r"(?:balance|amount|total)\s*due|invoice\s*(?:total|amount)|total\s*\(?(?:inr|usd|eur|gbp)\)?|total\s*incl", re.I)),
    (2, re.compile(r"^\s*total\b(?!\s*(?:tax|gst|qty|quantity|items?|discount|before|excl|taxable|vat))", re.I)),
]
SUBTOTAL = re.compile(
    r"sub\s*-?\s*total|taxable\s*(?:value|amount)|total\s*before\s*tax|amount\s*before\s*tax|total\s*excl|net\s*amount|total\s*taxable", re.I
)
TAX_TOTAL = re.compile(r"total\s*(?:tax|gst|vat)|(?:tax|gst)\s*total|tax\s*amount", re.I)
TAX_PART = re.compile(r"\b(?:igst|cgst|sgst|utgst)\b", re.I)
TAX_GENERIC = re.compile(r"^\s*(?:add\s*:?\s*)?(?:gst|vat|sales\s*tax|tax)\b(?!\s*(?:invoice|id|reg|registration|no|number|in\b))", re.I)
DISCOUNT = re.compile(r"\b(?:discount|less\s*:?\s*discount|rebate)\b", re.I)
SHIPPING = re.compile(r"\b(?:shipping|freight|delivery\s*charges?|packing\s*(?:and|&)\s*forwarding|courier)\b", re.I)
BANK_AC = re.compile(r"(?:a/?c|account)\s*(?:no\.?|number|#)?\s*[:\-.]?\s*([0-9][0-9 \-]{6,22}[0-9])", re.I)
IBAN = re.compile(r"\b([A-Z]{2}\d{2}(?: ?[A-Z0-9]{4}){3,7}(?: ?[A-Z0-9]{1,3})?)\b")
TERMS = re.compile(r"(?:payment\s*terms?|terms)\s*[:\-]?\s*(.{3,60})|\b(net\s*\d{1,3}(?:\s*days)?)\b", re.I)
VENDOR_LABEL = re.compile(r"^(?:from|vendor|supplier|seller|sold\s*by|billed\s*by|payee)\s*[:\-]\s*(.+)$", re.I)
BILL_TO = re.compile(r"\b(?:bill(?:ed)?\s*to|ship\s*to|buyer|customer|sold\s*to|invoice\s*to)\b", re.I)
COMPANY_HINT = re.compile(
    r"\b(pvt|private|ltd|limited|llp|inc|co\.|corp|company|services|solutions|industries|logistics|supplies|traders|enterprises|systems|technologies|media|tools|electricals|packaging|chemicals|equipment|components)\b",
    re.I,
)
NOISE_ROW = re.compile(r"^(?:tax\s+)?invoice$|^credit\s*note$|^original|^duplicate|^page\s*\d|@|www\.|https?://|^phone|^tel|^email|^gstin|^pan", re.I)

TABLE_HEAD_WORDS = re.compile(
    r"\b(description|particulars|item|product|service|details|qty|quantity|hsn|sac|rate|unit\s*price|price|amount|total|uom|units?)\b", re.I
)
QTY_HEAD = re.compile(r"\b(qty|quantity|units?|hrs|hours)\b", re.I)
END_TABLE = re.compile(r"sub\s*-?\s*total|taxable\s*value|total\s*before|grand\s*total|amount\s*in\s*words|^\s*total\b", re.I)
SKIP_ROW = re.compile(r"continued|page\s*\d+\s*(of\s*\d+)?|carried\s*forward|brought\s*forward", re.I)
ITEM_CODE = re.compile(r"^[A-Z]{2,6}-?\d{2,6}[A-Z0-9\-]*$")


def _after(text: str, m: re.Match) -> str:
    return text[m.end():].strip(" :#-\t")


def _fv(value, row: Row | None, score: float, raw: str | None = None, note: str | None = None) -> FieldValue:
    if row is not None and row.source == "ocr" and row.conf is not None:
        score = min(score, 0.55 + 0.45 * row.conf)  # OCR evidence caps confidence
    return FieldValue(
        value=value, raw=raw, score=round(score, 3), evidence=row.evidence() if row else None, method="heuristic", note=note
    )


class HeuristicExtractor:
    def __init__(self, doc: DocumentText):
        self.doc = doc
        self.rows = doc.rows
        for r in self.rows:
            if r.source == "ocr":
                r.text = ocr_fix_labels(ocr_fix_digits(r.text))
                r.cells = [ocr_fix_labels(ocr_fix_digits(c)) for c in r.cells]
        s = get_settings()
        self.buyer_norm = norm_company(s.company_name)
        self.buyer_tax = s.company_tax_id.upper()
        self.res = ExtractionResult(method="heuristic")
        self._item_rows: set[int] = set()

    # ------------------------------------------------------------------ helpers
    def _candidates(self, idx: int, m: re.Match) -> list[tuple[str, Row]]:
        """Candidate value texts for a label match, in priority order:
        rest of the label's cell, the next cell on the same row, and the vertically
        aligned cell on the next row (label-above-value layouts)."""
        row = self.rows[idx]
        out: list[tuple[str, Row]] = []
        # locate the cell containing the label
        offset, ci = 0, 0
        for ci, cell in enumerate(row.cells):
            end = offset + len(cell)
            if offset <= m.start() < end + 3:
                break
            offset = end + 3  # cells are joined by 3 spaces
        cell = row.cells[ci] if row.cells else row.text
        rest = cell[max(0, m.end() - offset):].strip(" :#-\t")
        if rest:
            out.append((rest, row))
        if ci + 1 < len(row.cells):
            out.append((row.cells[ci + 1], row))
        if idx + 1 < len(self.rows) and self.rows[idx + 1].page == row.page:
            nxt = self.rows[idx + 1]
            if row.spans and nxt.spans and ci < len(row.spans):
                lx0, lx1 = row.spans[ci]
                best, best_d = None, 1.0
                for j, (x0, x1) in enumerate(nxt.spans):
                    overlap = min(lx1, x1) - max(lx0, x0)
                    dist = 0 if overlap > 0 else min(abs(x0 - lx0), abs(x1 - lx1))
                    if dist < best_d:
                        best, best_d = j, dist
                if best is not None and best_d < 0.06:
                    out.append((nxt.cells[best], nxt))
            elif nxt.cells:
                out.append((nxt.cells[0], nxt))
        return out

    def _value_after_label(self, idx: int, m: re.Match, token_re=ID_TOKEN) -> tuple[str | None, Row]:
        for text, src in self._candidates(idx, m):
            tm = token_re.search(text)
            if tm and re.search(r"\d", tm.group(0)) and not re.match(r"(?:date|due|dated)\b", text, re.I):
                return tm.group(0), src
        return None, self.rows[idx]

    # ------------------------------------------------------------------ fields
    def invoice_number(self):
        for i, row in enumerate(self.rows):
            for cell_text in [row.text]:
                for pat in (INV_NO, CREDIT_NO):
                    for m in pat.finditer(cell_text):
                        # Skip "Invoice Date" style matches
                        if re.match(r"\s*date", cell_text[m.end():], re.I):
                            continue
                        val, src = self._value_after_label(i, m)
                        if val and not re.fullmatch(r"\d{1,2}[-/.]\d{1,2}[-/.]\d{2,4}", val):
                            self.res.fields["invoice_number"] = _fv(val.strip(".-/"), src, 0.92, raw=src.text)
                            return

    def dates(self):
        for name, pat in (("due_date", DUE_DATE), ("invoice_date", INV_DATE)):
            for i, row in enumerate(self.rows):
                m = pat.search(row.text)
                if not m:
                    continue
                if name == "invoice_date" and DUE_DATE.search(row.text[max(0, m.start() - 12):m.end()]):
                    continue
                d, amb, matched, src = None, False, None, row
                for text, cand_row in self._candidates(i, m):
                    cut = DUE_DATE.search(text) if name == "invoice_date" else None
                    if cut:
                        text = text[: cut.start()]
                    d, amb, matched = parse_date(text)
                    if matched:
                        src = cand_row
                        break
                if matched:
                    if name == "invoice_date" and "invoice_date" in self.res.fields:
                        continue
                    if d is None:
                        self.res.fields[name] = FieldValue(
                            value=None, raw=matched, score=0.0, evidence=src.evidence(), note=f"Unparseable/invalid date '{matched}'"
                        )
                    else:
                        note = "Ambiguous day/month order; day-first assumed" if amb else None
                        self.res.fields[name] = _fv(d.isoformat(), src, 0.75 if amb else 0.92, raw=matched, note=note)
                    break

    def po_number(self):
        for i, row in enumerate(self.rows):
            for m in PO_LABEL.finditer(row.text):
                # avoid "P.O. Box"
                if re.match(r"\s*box", row.text[m.end():], re.I):
                    continue
                # the "label" is actually the start of a PO-style value (e.g. "PO-2026-0119")
                whole = PO_ANYWHERE.match(row.text, m.start())
                if whole:
                    self.res.fields["po_number"] = _fv(whole.group(0), row, 0.9, raw=row.text)
                    return
                val, src = self._value_after_label(i, m)
                if val and len(val) >= 4:
                    self.res.fields["po_number"] = _fv(val.strip(".-/"), src, 0.9, raw=src.text)
                    return
        for row in self.rows:
            m = PO_ANYWHERE.search(row.text)
            if m:
                self.res.fields["po_number"] = _fv(m.group(0), row, 0.7, raw=row.text, note="PO-like reference found without label")
                return

    def amounts(self):
        best_total: tuple[int, int, Decimal, Row] | None = None
        cgst_sgst: list[tuple[Decimal, Row]] = []
        for i, row in enumerate(self.rows):
            if id(row) in self._item_rows:
                continue  # line-item rows are never header/footer amount rows
            text = row.text
            # The label must be in the first cell(s); value is the last money token in the row.
            label_zone = " ".join(row.cells[:-1]) if len(row.cells) > 1 else text
            toks = money_tokens(row.cells[-1] if len(row.cells) > 1 else text)
            if not toks:
                continue
            val = toks[-1][0]
            if SUBTOTAL.search(label_zone):
                self.res.fields.setdefault("subtotal", _fv(str(q2(val)), row, 0.9, raw=text))
                continue
            if TAX_TOTAL.search(label_zone):
                self.res.fields["tax_amount"] = _fv(str(q2(abs(val))), row, 0.9, raw=text)
                continue
            if DISCOUNT.search(label_zone):
                self.res.fields.setdefault("discount", _fv(str(q2(abs(val))), row, 0.85, raw=text))
                continue
            if SHIPPING.search(label_zone):
                self.res.fields.setdefault("shipping", _fv(str(q2(val)), row, 0.85, raw=text))
                continue
            if TAX_PART.search(label_zone):
                cgst_sgst.append((abs(val), row))
                self._tax_component(label_zone, val)
                continue
            matched_total = False
            for prio, pat in TOTAL_LABELS:
                if pat.search(label_zone):
                    if best_total is None or prio > best_total[0] or (prio == best_total[0] and i > best_total[1]):
                        best_total = (prio, i, val, row)
                    matched_total = True
                    break
            if matched_total:
                continue
            if TAX_GENERIC.search(label_zone) and "tax_amount" not in self.res.fields:
                cgst_sgst.append((abs(val), row))
                self._tax_component(label_zone, val)
        if "tax_amount" not in self.res.fields and cgst_sgst:
            total_tax = sum((v for v, _ in cgst_sgst), Decimal(0))
            note = "Sum of tax components: " + ", ".join(r.text for _, r in cgst_sgst) if len(cgst_sgst) > 1 else None
            self.res.fields["tax_amount"] = _fv(str(q2(total_tax)), cgst_sgst[0][1], 0.85, raw=cgst_sgst[0][1].text, note=note)
        if best_total:
            prio, _, val, row = best_total
            self.res.fields["total_amount"] = _fv(str(q2(val)), row, 0.95 if prio >= 4 else 0.85, raw=row.text)

    def _tax_component(self, label: str, amount: Decimal):
        m = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", label)
        if m:
            self.res.meta.setdefault("tax_components", []).append(
                {"label": label.strip()[:40], "rate": m.group(1), "amount": str(q2(abs(amount)))}
            )

    def currency(self):
        counts: dict[str, int] = {}
        first_row: dict[str, Row] = {}
        for row in self.rows:
            for code, pat in CURRENCY_PATTERNS:
                n = len(pat.findall(row.text))
                if n:
                    counts[code] = counts.get(code, 0) + n
                    first_row.setdefault(code, row)
        if counts:
            code = max(counts, key=counts.get)
            score = 0.92 if len(counts) == 1 else 0.65
            note = None if len(counts) == 1 else f"Multiple currencies mentioned: {sorted(counts)}"
            self.res.fields["currency"] = _fv(code, first_row[code], score, raw=first_row[code].text, note=note)

    def vendor(self):
        rows_p1 = [r for r in self.rows if r.page == 1]
        # Tax IDs: first GSTIN that is not ours
        for row in self.rows:
            for g in GSTIN_RE.findall(row.text.upper()):
                if g != self.buyer_tax:
                    self.res.fields["vendor_tax_id"] = _fv(g, row, 0.95, raw=row.text)
                    break
            if "vendor_tax_id" in self.res.fields:
                break
        # Explicit label
        for row in rows_p1:
            m = VENDOR_LABEL.match(row.cells[0] if row.cells else row.text)
            if m and norm_company(m.group(1)) and norm_company(m.group(1)) != self.buyer_norm:
                self.res.fields["vendor_name"] = _fv(m.group(1).strip(), row, 0.9, raw=row.text)
                return
        # Letterhead: the first company-like cell near the top, outside the Bill-To block.
        fallback: tuple[str, Row, int] | None = None
        for row in rows_p1[:18]:
            if BILL_TO.search(row.cells[0] if row.cells else row.text):
                break  # everything after "Bill To" describes the buyer
            for ci, raw_cell in enumerate(row.cells or [row.text]):
                cell = raw_cell.strip()
                if NOISE_ROW.search(cell) or len(cell) < 4 or sum(c.isdigit() for c in cell) > len(cell) * 0.3:
                    continue
                if norm_company(cell) == self.buyer_norm or not re.search(r"[A-Za-z]{3}", cell):
                    continue
                if INV_NO.search(cell) or INV_DATE.search(cell) or DUE_DATE.search(cell) or PO_LABEL.match(cell):
                    continue
                if re.search(r"\b(invoice|date|number|due|total|amount|billed)\b", cell, re.I):
                    continue
                if COMPANY_HINT.search(cell):
                    self._set_vendor(cell, row, ci, 0.85)
                    return
                if fallback is None:
                    fallback = (cell, row, ci)
        if fallback:
            self._set_vendor(fallback[0], fallback[1], fallback[2], 0.6)

    def _set_vendor(self, name: str, row: Row, ci: int, score: float):
        self.res.fields["vendor_name"] = _fv(name, row, score, raw=row.text)
        idx = self.rows.index(row)
        addr = []
        for nxt in self.rows[idx + 1: idx + 3]:
            cells = nxt.cells or [nxt.text]
            # take the cell in the same column as the vendor name
            c0 = cells[min(ci, len(cells) - 1)] if len(cells) > 1 and ci > 0 else cells[0]
            if nxt.page != 1 or BILL_TO.search(c0) or INV_NO.search(c0) or GSTIN_RE.search(c0.upper()):
                break
            addr.append(c0)
        if addr:
            self.res.fields["vendor_address"] = _fv(", ".join(addr), self.rows[idx + 1], 0.6, raw=" | ".join(addr))

    def buyer(self):
        for i, row in enumerate(self.rows):
            if BILL_TO.search(row.text):
                for nxt in self.rows[i: i + 3]:
                    for cell in nxt.cells:
                        if norm_company(cell) == self.buyer_norm or self.buyer_norm in norm_company(cell):
                            self.res.fields["buyer_name"] = _fv(cell, nxt, 0.9, raw=nxt.text)
                            return

    def bank(self):
        for row in self.rows:
            for m in [*BANK_AC.finditer(row.text), *IBAN.finditer(row.text)]:
                if re.search(r"(?:customer|client|your)\s*$", row.text[:m.start()], re.I):
                    continue  # our customer number at the vendor, not a bank account
                acct = re.sub(r"[ \-]", "", m.group(1)).upper()
                if 8 <= len(acct) <= 34:
                    if "bank_account" not in self.res.fields:
                        self.res.fields["bank_account"] = _fv(acct, row, 0.9, raw=row.text)
                    found = self.res.meta.setdefault("bank_accounts", [])
                    if acct not in found:
                        found.append(acct)
            m2 = IFSC_RE.search(row.text.upper())
            if m2 and "bank_ifsc" not in self.res.fields:
                self.res.fields["bank_ifsc"] = _fv(m2.group(0), row, 0.9, raw=row.text)

    def terms(self):
        for row in self.rows:
            m = TERMS.search(row.text)
            if m:
                val = (m.group(1) or m.group(2) or "").split("   ")[0].strip()
                if val:
                    self.res.fields["payment_terms"] = _fv(val, row, 0.8, raw=row.text)
                    return

    # ------------------------------------------------------------------ line items
    def line_items(self):
        header: list[str] | None = None
        ended = False
        items: list[LineItem] = []
        for row in self.rows:
            if ended:
                break
            heads = TABLE_HEAD_WORDS.findall(row.text)
            if len(set(h.lower() for h in heads)) >= 3 and not money_tokens(row.text.replace("#", "")):
                header = [c.lower() for c in row.cells]
                continue
            if header is None:
                continue
            if END_TABLE.search(row.cells[0] if row.cells else row.text) or (
                len(row.cells) <= 2 and (SUBTOTAL.search(row.text) or TAX_PART.search(row.text))
            ):
                ended = True
                break
            if SKIP_ROW.search(row.text):
                continue
            item = self._parse_item_row(row, header)
            if item:
                items.append(item)
                self._item_rows.add(id(row))
            elif items and not money_tokens(row.text) and len(row.text) < 120:
                # wrapped description continuation
                items[-1].description = f"{items[-1].description} {row.text.strip()}".strip()
        self.res.lines = items

    def _parse_item_row(self, row: Row, header: list[str]) -> LineItem | None:
        cells = row.cells
        text = row.text
        tax_rate = None
        pm = re.search(r"(\d{1,2}(?:\.\d+)?)\s*%", text)
        if pm:
            tax_rate = pm.group(1)
        # Map by header when the column counts agree
        if len(cells) == len(header) and len(header) >= 3:
            rec: dict[str, str] = {}
            for h, c in zip(header, cells):
                if re.search(r"desc|particular|item\b|product|service|details", h) and "code" not in h:
                    rec["description"] = c
                elif re.search(r"code|sku|part", h):
                    rec["item_code"] = c
                elif re.search(r"rate|price", h) and "tax" not in h and "%" not in h:
                    rec["unit_price"] = c
                elif QTY_HEAD.search(h):
                    rec["quantity"] = c
                elif re.search(r"amount|total|value", h) and "tax" not in h:
                    rec["amount"] = c
                elif re.search(r"tax|gst|vat", h):
                    m = re.search(r"\d+(?:\.\d+)?", c)
                    if m and "%" in (c + h):
                        rec["tax_rate"] = m.group(0)
            if rec.get("description") and rec.get("amount"):
                amt = money_tokens(rec["amount"])
                qty = money_tokens(rec.get("quantity", ""))
                price = money_tokens(rec.get("unit_price", ""))
                if amt:
                    code = rec.get("item_code")
                    desc = rec["description"]
                    if not code:
                        parts = desc.split(" ", 1)
                        if len(parts) == 2 and ITEM_CODE.match(parts[0]):
                            code, desc = parts
                    return LineItem(
                        description=desc,
                        item_code=code,
                        quantity=str(qty[0][0]) if qty else None,
                        # no unit-price column: derive amount / quantity (deterministic, not invented)
                        unit_price=str(q2(price[0][0])) if price else (
                            str(q2(amt[-1][0] / qty[0][0])) if qty and qty[0][0] else None),
                        tax_rate=rec.get("tax_rate") or tax_rate,
                        amount=str(q2(amt[-1][0])),
                        evidence=row.evidence(),
                    )
        # Fallback: description text + numeric tail
        nums = money_tokens(text)
        if not nums:
            return None
        desc_cells = [c for c in cells if not re.fullmatch(r"[\d,.\s%()@-]+", c) and re.search(r"[A-Za-z]{2}", c)]
        if not desc_cells:
            return None
        code = None
        desc = " ".join(desc_cells)
        if ITEM_CODE.match(desc_cells[0]) and len(desc_cells) > 1:
            code, desc = desc_cells[0], " ".join(desc_cells[1:])
        elif " " in desc and ITEM_CODE.match(desc.split(" ", 1)[0]):
            code, desc = desc.split(" ", 1)
        # numbers that are not part of the description text
        tail = [v for v, tok in money_tokens(" ".join(c for c in cells if c not in desc_cells))]
        if not tail:
            return None
        amount = tail[-1]
        qty = price = None
        cands = tail[:-1]
        tol = Decimal("0.05") + amount * Decimal("0.0005")
        # Tables list quantity before unit price; find the left-to-right pair whose product is the amount.
        for a in range(len(cands)):
            for b in range(a + 1, len(cands)):
                if abs(cands[a] * cands[b] - amount) <= tol:
                    qty, price = cands[a], cands[b]
                    break
            if qty is not None:
                break
        if qty is None and len(cands) == 1 and cands[0] == amount:
            qty, price = Decimal(1), amount
        if qty is not None and qty != qty.to_integral_value() and price == price.to_integral_value():
            qty, price = price, qty
        return LineItem(
            description=desc.strip(),
            item_code=code,
            quantity=str(qty) if qty is not None else None,
            unit_price=str(q2(price)) if price is not None else None,
            tax_rate=tax_rate,
            amount=str(q2(amount)),
            evidence=row.evidence(),
        )

    # ------------------------------------------------------------------ run
    def run(self) -> ExtractionResult:
        self.vendor()
        self.buyer()
        self.invoice_number()
        self.dates()
        self.po_number()
        self.currency()
        self.line_items()
        self.amounts()
        self.bank()
        self.terms()
        # Subtotal fallback: sum of line items (explicitly marked as derived)
        if "subtotal" not in self.res.fields and self.res.lines and all(li.amount for li in self.res.lines):
            s = sum(Decimal(li.amount) for li in self.res.lines)
            self.res.fields["subtotal"] = FieldValue(
                value=str(q2(s)), score=0.6, method="derived", note="Derived as sum of extracted line items"
            )
        return self.res


def extract_heuristic(doc: DocumentText) -> ExtractionResult:
    return HeuristicExtractor(doc).run()
