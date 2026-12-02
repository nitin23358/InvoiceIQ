"""Vendor resolution, multi-level PO matching and invoice-line to PO-line matching."""
from __future__ import annotations

import re
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal

from rapidfuzz import fuzz
from sqlalchemy import select
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..extraction.parsing import norm_company, norm_token
from ..models import Invoice, POLine, PurchaseOrder, Vendor, VendorAlias
from ..money import D, q2


# ----------------------------------------------------------------------------- vendor
@dataclass
class VendorMatch:
    vendor: Vendor | None
    method: str  # TAX_ID | NAME_EXACT | ALIAS | FUZZY | TEXT_SCAN | NONE
    score: float
    detail: str
    tax_id_conflict: bool = False
    name_conflict: bool = False


def resolve_vendor(db: Session, name: str | None, tax_id: str | None, doc_text: str = "") -> VendorMatch:
    vendors = db.scalars(select(Vendor).options(selectinload(Vendor.aliases))).all()
    buyer = norm_company(get_settings().company_name)
    by_tax = {v.tax_id.upper(): v for v in vendors if v.tax_id}
    name_n = norm_company(name)

    if tax_id and tax_id.upper() in by_tax:
        v = by_tax[tax_id.upper()]
        known = [norm_company(v.name), *(a.normalized for a in v.aliases)]
        # A correct tax ID next to a completely different company name is an impersonation signal.
        conflict = bool(name_n) and name_n != buyer and max(fuzz.token_set_ratio(name_n, k) for k in known if k) < 50
        return VendorMatch(v, "TAX_ID", 100.0, f"Tax ID {tax_id} matches vendor master record {v.vendor_code}", name_conflict=conflict)

    names: list[tuple[str, Vendor, str]] = []
    for v in vendors:
        names.append((norm_company(v.name), v, "NAME_EXACT"))
        for a in v.aliases:
            names.append((a.normalized, v, "ALIAS"))

    conflict = bool(tax_id)  # a tax id was printed but no vendor has it
    if name_n and name_n != buyer:
        for n, v, method in names:
            if n and n == name_n:
                return VendorMatch(v, method, 98.0, f"Name '{name}' matches {v.name}" + (" (alias)" if method == "ALIAS" else ""),
                                   tax_id_conflict=conflict and bool(v.tax_id))
        # token_sort (not token_set): "Technova Imports and Exports" must not match the alias "Technova"
        best = max(((fuzz.token_sort_ratio(name_n, n), v) for n, v, _ in names if n), key=lambda t: t[0], default=(0, None))
        if best[1] is not None and best[0] >= 90:
            v = best[1]
            return VendorMatch(v, "FUZZY", float(best[0]), f"Name '{name}' is similar ({best[0]:.0f}%) to {v.name}",
                               tax_id_conflict=conflict and bool(v.tax_id))
    # Last resort: scan the document header text for a known vendor name/alias.
    head = norm_company(doc_text[:1500])
    for n, v, _ in sorted(names, key=lambda t: -len(t[0])):
        if n and len(n) >= 6 and re.search(rf"\b{re.escape(n)}\b", head):
            return VendorMatch(v, "TEXT_SCAN", 80.0, f"Vendor name '{v.name}' found in document text",
                               tax_id_conflict=conflict and bool(v.tax_id))
    return VendorMatch(None, "NONE", 0.0, f"No vendor master record matches name '{name}' / tax ID '{tax_id}'")


# ----------------------------------------------------------------------------- line matching
@dataclass
class LineMatch:
    invoice_line_idx: int
    po_line: POLine | None
    score: float
    reason: str


def _line_similarity(inv_desc: str, inv_code: str | None, pl: POLine) -> tuple[float, str]:
    if inv_code and pl.item_code and norm_token(inv_code) == norm_token(pl.item_code):
        return 100.0, f"item code {pl.item_code}"
    s = fuzz.token_set_ratio(inv_desc.lower(), pl.description.lower())
    return float(s), f"description {s:.0f}% similar"


def match_lines(inv_lines: list, po: PurchaseOrder) -> list[LineMatch]:
    """Greedy best-first assignment of invoice lines to PO lines."""
    pairs = []
    for i, il in enumerate(inv_lines):
        for pl in po.lines:
            s, why = _line_similarity(il.description or "", il.item_code, pl)
            pairs.append((s, i, pl, why))
    pairs.sort(key=lambda t: -t[0])
    used_inv, used_po = set(), set()
    out: dict[int, LineMatch] = {}
    for s, i, pl, why in pairs:
        if s < 70 or i in used_inv or pl.id in used_po:
            continue
        out[i] = LineMatch(i, pl, s, why)
        used_inv.add(i)
        used_po.add(pl.id)
    return [out.get(i, LineMatch(i, None, 0.0, "no similar PO line")) for i in range(len(inv_lines))]


def is_bundled(inv_lines: list, po: PurchaseOrder, matches: list[LineMatch]) -> bool:
    """One invoice line that matches no individual line of a multi-line PO. A line that does match a PO
    line is always price- and quantity-checked, however many lines the PO has."""
    return len(inv_lines) == 1 and len(po.lines) > 1 and matches[0].po_line is None


# ----------------------------------------------------------------------------- PO matching
@dataclass
class Candidate:
    po: PurchaseOrder
    score: float
    reasons: list[str] = field(default_factory=list)


@dataclass
class POMatch:
    po: PurchaseOrder | None
    method: str  # EXPLICIT | NORMALIZED | INFERRED | MANUAL | NONE
    reference: str | None
    candidates: list[Candidate] = field(default_factory=list)
    ambiguous: bool = False
    detail: str = ""


def _digits(s: str) -> str:
    return re.sub(r"\D", "", s or "")


def score_candidate(po: PurchaseOrder, inv: Invoice, cfg: dict) -> Candidate:
    reasons: list[str] = []
    score = 0.0
    if inv.currency and po.currency == inv.currency:
        score += 10
        reasons.append(f"+10 currency {po.currency} matches")
    # line similarity (0-40)
    if inv.lines and po.lines:
        sims = [max(_line_similarity(il.description or "", il.item_code, pl)[0] for pl in po.lines) for il in inv.lines]
        line_score = sum(sims) / len(sims) * 0.40
        score += line_score
        reasons.append(f"+{line_score:.0f} line items {sum(sims) / len(sims):.0f}% similar to PO lines")
    # amount fit (0-25)
    total = inv.total_amount
    remaining = po.remaining_amount
    if total is not None:
        if total <= remaining:
            score += 15
            reasons.append(f"+15 invoice total {q2(total)} fits remaining balance {q2(remaining)}")
            if remaining > 0 and abs(remaining - total) / remaining < Decimal("0.02"):
                score += 10
                reasons.append("+10 invoice total equals the remaining balance")
        else:
            reasons.append(f"+0 invoice total {q2(total)} exceeds remaining balance {q2(remaining)}")
    # unit price closeness (0-15): graded, full points at an exact price, zero at >=5% difference
    priced = [il for il in inv.lines if il.unit_price is not None]
    if priced and po.lines:
        closeness = []
        for il in priced:
            best = max((max(0.0, 1 - float(abs(il.unit_price - pl.unit_price) / pl.unit_price) / 0.05)
                        for pl in po.lines if pl.unit_price), default=0.0)
            closeness.append(best)
        pts = 15 * sum(closeness) / len(closeness)
        score += pts
        reasons.append(f"+{pts:.0f} unit prices {sum(closeness) / len(closeness) * 100:.0f}% close to PO prices")
    # date validity (0-10)
    if inv.invoice_date:
        if po.issue_date <= inv.invoice_date and (po.expiry_date is None or inv.invoice_date <= po.expiry_date):
            score += 10
            reasons.append("+10 invoice date within PO validity")
        else:
            reasons.append("+0 invoice date outside PO validity")
    return Candidate(po, round(score, 1), reasons)


def resolve_po(db: Session, inv: Invoice, cfg: dict) -> POMatch:
    ref = inv.po_number_raw
    pos = db.scalars(select(PurchaseOrder).options(selectinload(PurchaseOrder.lines))).all()
    if ref:
        exact = [p for p in pos if p.po_number == ref.strip()]
        chosen = next((c for c in reversed(inv.corrections or [])
                       if c.get("field") == "po_number_raw" and not c.get("superseded")), None)
        if exact and chosen and chosen["to"] == ref:
            return POMatch(exact[0], "MANUAL", ref, detail=f"{ref} was selected by {chosen['by']} (\"{chosen['reason']}\"), "
                           f"not read from the invoice")
        if exact:
            return POMatch(exact[0], "EXPLICIT", ref, detail=f"Invoice quotes {ref}, found in PO register")
        n = norm_token(ref)
        normed = [p for p in pos if p.po_number_norm == n]
        if not normed and len(_digits(ref)) >= 6:
            normed = [p for p in pos if _digits(p.po_number).endswith(_digits(ref)) or _digits(ref).endswith(_digits(p.po_number))]
        if len(normed) == 1:
            return POMatch(normed[0], "NORMALIZED", ref,
                           detail=f"Invoice quotes '{ref}', matched to {normed[0].po_number} after normalising format")
    # Level 3: candidate search among the vendor's open POs in the same currency.
    pool = [p for p in pos if p.status == "OPEN" and (inv.vendor_id is None or p.vendor_id == inv.vendor_id)]
    if inv.vendor_id is None:
        return POMatch(None, "NONE", ref, detail="Vendor unknown - PO candidates not searched")
    cands = sorted((score_candidate(p, inv, cfg) for p in pool), key=lambda c: -c.score)
    th = cfg["thresholds"]
    viable = [c for c in cands if c.score >= th["candidate_min_score"]]
    why = f"Quoted PO '{ref}' not found in PO register. " if ref else "Invoice has no PO reference. "
    if not viable:
        return POMatch(None, "NONE", ref, cands[:5], detail=why + "No open PO of this vendor is a plausible match.")
    ambiguous = len(viable) > 1 and viable[0].score - viable[1].score < th["candidate_ambiguity_margin"]
    top = viable[0]
    if ambiguous:
        return POMatch(None, "INFERRED", ref, cands[:5], ambiguous=True,
                       detail=why + f"{len(viable)} open POs are plausible ({', '.join(c.po.po_number for c in viable[:3])}); "
                       f"top scores {viable[0].score:.0f} vs {viable[1].score:.0f} are too close to choose safely.")
    return POMatch(top.po, "INFERRED", ref, cands[:5],
                   detail=why + f"Best candidate {top.po.po_number} (score {top.score:.0f}) selected as a suggestion.")


def lines_for_po(po: PurchaseOrder) -> dict[int, POLine]:
    return {pl.id: pl for pl in po.lines}


def days_between(a: date | None, b: date | None) -> int | None:
    if a is None or b is None:
        return None
    return abs((a - b).days)


__all__ = ["resolve_vendor", "resolve_po", "match_lines", "is_bundled", "score_candidate", "D"]
