"""Deterministic business rules. Each rule returns an Outcome with expected vs actual
values so that every decision is explainable from recorded results only."""
from __future__ import annotations

from dataclasses import dataclass, field
from datetime import date, timedelta
from decimal import Decimal

from sqlalchemy import and_, func, or_, select
from sqlalchemy.orm import Session

from ..extraction.parsing import confusable_key, norm_invoice_number
from ..models import Document, Invoice, PurchaseOrder, Vendor
from ..money import D, fmt_money, q2
from .catalog import ESSENTIAL_CONTROLS, RULES, severity_for
from .matching import LineMatch, POMatch, VendorMatch, is_bundled


@dataclass
class Outcome:
    code: str
    outcome: str  # PASS | FAIL | NA
    message: str
    severity: str = "REVIEW"
    expected: str | None = None
    actual: str | None = None
    discrepancy: str | None = None
    evidence: dict | None = None
    name: str = ""
    stage: str = ""

    @property
    def failed(self) -> bool:
        return self.outcome == "FAIL"


@dataclass
class Ctx:
    db: Session
    inv: Invoice
    cfg: dict
    today: date
    extracted: dict = field(default_factory=dict)
    quality: dict = field(default_factory=dict)
    classification: dict = field(default_factory=dict)
    injection: list = field(default_factory=list)
    vendor_match: VendorMatch | None = None
    po_match: POMatch | None = None
    line_matches: list[LineMatch] = field(default_factory=list)
    bundled: bool = False
    duplicate_of: Invoice | None = None


def mk(ctx: Ctx, code: str, ok: bool | None, message: str, **kw) -> Outcome:
    name, stage, _, _ = RULES[code]
    outcome = "NA" if ok is None else ("PASS" if ok else "FAIL")
    return Outcome(code=code, outcome=outcome, message=message, severity=severity_for(code, ctx.cfg), name=name, stage=stage, **kw)


def fq(d) -> str:
    """Plain (non-scientific) quantity formatting."""
    return format(D(d).normalize(), "f")


def money(ctx: Ctx, v) -> str:
    return fmt_money(v, ctx.inv.currency or "INR")


def _ev(ctx: Ctx, fieldname: str) -> dict | None:
    f = (ctx.extracted.get("fields") or {}).get(fieldname) or {}
    return f.get("evidence")


FINANCIAL_FIELDS = {"total_amount", "currency", "vendor_name_raw", "vendor_tax_id", "bank_account"}


def financial_corrections(inv: Invoice) -> list[dict]:
    """Reviewer changes to payment-critical fields that are still in effect."""
    return [c for c in inv.corrections or [] if c.get("field") in FINANCIAL_FIELDS and not c.get("superseded")]


# ============================================================================ FIELD_VALIDATION
def field_rules(ctx: Ctx) -> list[Outcome]:
    inv, cfg = ctx.inv, ctx.cfg
    tol = D(cfg["tolerances"]["rounding_abs"])
    out: list[Outcome] = []
    dt = ctx.classification.get("type", "invoice")
    if dt == "invoice":
        out.append(mk(ctx, "DOC_TYPE", True, "Document classified as an invoice.", actual="invoice"))
    elif dt == "credit_note":
        o = mk(ctx, "DOC_TYPE", False,
               "This is a credit note, not an invoice. Credit notes reduce amounts owed and must be matched to the "
               "original invoice by a reviewer.", expected="invoice", actual="credit note")
        o.severity = "REVIEW" if cfg["policies"].get("credit_notes_require_review", True) else o.severity
        out.append(o)
    else:
        out.append(mk(ctx, "DOC_TYPE", False,
                      f"The document appears to be a {dt.replace('_', ' ')}, not an invoice, so it cannot be processed for payment.",
                      expected="invoice", actual=dt.replace("_", " "),
                      evidence={"reasons": ctx.classification.get("reasons")}))
    if ctx.injection:
        out.append(mk(ctx, "PROMPT_INJECTION", False,
                      f"The document contains text that tries to instruct an automated system (\"{ctx.injection[0]['match']}\"). "
                      "It was ignored by extraction, but the invoice is held for a human to check.",
                      evidence={"hits": ctx.injection[:3]}))
    else:
        out.append(mk(ctx, "PROMPT_INJECTION", True, "No embedded instructions found."))

    q = ctx.quality.get("score")
    min_q = cfg["thresholds"]["min_extraction_quality"]
    if q is not None:
        critical = ctx.quality.get("critical_issues") or []
        msg = f"Extraction quality score {q}/100 (minimum {min_q})."
        if q < min_q:
            issues = []
            if ctx.quality.get("missing_required"):
                issues.append("missing: " + ", ".join(ctx.quality["missing_required"]))
            if ctx.quality.get("low_confidence_fields"):
                issues.append("low confidence: " + ", ".join(ctx.quality["low_confidence_fields"]))
            if ctx.quality.get("ocr_used"):
                issues.append(f"scanned document, OCR confidence {ctx.quality.get('ocr_confidence')}")
            msg += " Data may be unreliable (" + "; ".join(issues) + ")." if issues else ""
        if critical:
            msg += " Payment-critical data is not certain: " + "; ".join(critical) + "."
        out.append(mk(ctx, "EXTRACTION_QUALITY", q >= min_q and not critical, msg, expected=f">= {min_q}", actual=str(q),
                      evidence={"components": ctx.quality.get("components")}))

    out.append(mk(ctx, "REQ_INVOICE_NUMBER", bool(inv.invoice_number),
                  f"Invoice number: {inv.invoice_number}." if inv.invoice_number else
                  "No invoice number was found on the document. It is needed to prevent duplicate payment.",
                  actual=inv.invoice_number, evidence=_ev(ctx, "invoice_number")))

    date_field = (ctx.extracted.get("fields") or {}).get("invoice_date") or {}
    if inv.invoice_date:
        out.append(mk(ctx, "REQ_INVOICE_DATE", True, f"Invoice date {inv.invoice_date:%d %b %Y}.",
                      actual=inv.invoice_date.isoformat(), evidence=_ev(ctx, "invoice_date")))
        grace = cfg["thresholds"]["future_date_grace_days"]
        max_age = cfg["thresholds"]["max_invoice_age_days"]
        if inv.invoice_date > ctx.today + timedelta(days=grace):
            out.append(mk(ctx, "INVOICE_DATE_RANGE", False, f"Invoice date {inv.invoice_date:%d %b %Y} is in the future.",
                          actual=inv.invoice_date.isoformat(), expected=f"<= {ctx.today.isoformat()}"))
        elif inv.invoice_date < ctx.today - timedelta(days=max_age):
            out.append(mk(ctx, "INVOICE_DATE_RANGE", False,
                          f"Invoice date {inv.invoice_date:%d %b %Y} is more than {max_age} days old.",
                          actual=inv.invoice_date.isoformat()))
        else:
            out.append(mk(ctx, "INVOICE_DATE_RANGE", True, "Invoice date is within the accepted range."))
    else:
        raw = date_field.get("raw")
        msg = (f"The invoice date '{raw}' is not a valid calendar date." if raw else
               "No invoice date was found on the document.")
        out.append(mk(ctx, "REQ_INVOICE_DATE", False, msg, actual=raw, evidence=date_field.get("evidence")))
        out.append(mk(ctx, "INVOICE_DATE_RANGE", None, "Not checked - no valid invoice date."))

    has_total = inv.total_amount is not None
    out.append(mk(ctx, "REQ_TOTAL", has_total and inv.total_amount > 0,
                  "No invoice total could be identified." if not has_total else
                  f"Invoice total {money(ctx, inv.total_amount)}." if inv.total_amount > 0 else
                  f"The invoice total {money(ctx, inv.total_amount)} is not a payable amount.", actual=None if inv.total_amount is None else str(inv.total_amount),
                  evidence=_ev(ctx, "total_amount")))
    cur_f = (ctx.extracted.get("fields") or {}).get("currency") or {}
    if cur_f.get("method") == "vendor_master":
        out.append(mk(ctx, "REQ_CURRENCY", False,
                      f"No currency is stated on the invoice; {inv.currency} assumed from the vendor master.", actual=inv.currency))
    elif inv.currency:
        out.append(mk(ctx, "REQ_CURRENCY", True, f"Currency {inv.currency}.", actual=inv.currency))
    else:
        out.append(mk(ctx, "REQ_CURRENCY", False, "Currency could not be determined.", actual=None))

    changed = financial_corrections(inv)
    if changed:
        who = sorted({c["by"] for c in changed})
        out.append(mk(ctx, "CORRECTION_CONTROL", False,
                      f"{', '.join(who)} changed payment-critical data: "
                      + "; ".join(f"{c['field'].replace('_raw', '').replace('_', ' ')} from {c['from'] or 'blank'} to {c['to'] or 'blank'}"
                                  for c in changed)
                      + ". A different AP manager must approve.", evidence={"corrected_by": who}))
    else:
        out.append(mk(ctx, "CORRECTION_CONTROL", True, "Amount, currency, vendor and bank details are as read from the document."))

    # ---- arithmetic
    arith = ctx.quality.get("arithmetic") or {}
    lm = arith.get("line_math")
    if lm is None:
        out.append(mk(ctx, "ARITH_LINE_MATH", None, "Not checked - lines have no quantity/unit price."))
    elif lm.get("ok"):
        out.append(mk(ctx, "ARITH_LINE_MATH", True, "Quantity x unit price equals the amount on every line."))
    else:
        bad = lm["lines"][0]
        out.append(mk(ctx, "ARITH_LINE_MATH", False,
                      f"Line '{bad['description']}' states {bad['stated']} but quantity x price = {bad['calculated']}.",
                      expected=bad["calculated"], actual=bad["stated"], evidence={"lines": lm["lines"]}))
    ls = arith.get("lines_vs_subtotal")
    if ls is None:
        out.append(mk(ctx, "ARITH_LINES_SUBTOTAL", None, "Not checked - no subtotal or line amounts."))
    else:
        out.append(mk(ctx, "ARITH_LINES_SUBTOTAL", ls["ok"],
                      "Line amounts add up to the subtotal." if ls["ok"] else
                      f"Line amounts add up to {money(ctx, D(ls['actual']))} but the subtotal is {money(ctx, D(ls['expected']))}.",
                      expected=ls["expected"], actual=ls["actual"], discrepancy=ls["difference"]))
    # tax: printed tax components (e.g. "SGST @ 9%") vs taxable value, else line tax rates
    comps = (ctx.extracted.get("meta") or {}).get("tax_components") or []
    rates = [(D(li.amount), D(li.tax_rate)) for li in inv.lines if li.amount is not None and li.tax_rate is not None]
    if comps and inv.subtotal is not None:
        base = inv.subtotal - (inv.discount or Decimal(0))
        bad = []
        for c in comps:
            exp_amt = q2(base * D(c["rate"]) / 100)
            if abs(D(c["amount"]) - exp_amt) > tol:
                bad.append((c, exp_amt))
        if bad:
            c, exp_amt = bad[0]
            diff = q2(D(c["amount"]) - exp_amt)
            out.append(mk(ctx, "ARITH_TAX", False,
                          f"'{c['label']}' is charged as {money(ctx, D(c['amount']))}, but {c['rate']}% of the taxable value "
                          f"{money(ctx, base)} is {money(ctx, exp_amt)} (difference {money(ctx, diff)}).",
                          expected=str(exp_amt), actual=c["amount"], discrepancy=str(diff), evidence={"components": comps}))
        else:
            out.append(mk(ctx, "ARITH_TAX", True,
                          "Each tax component matches its rate applied to the taxable value: "
                          + ", ".join(f"{c['label']} = {c['amount']}" for c in comps) + ".", evidence={"components": comps}))
    elif inv.tax_amount is not None and rates and len(rates) == len(inv.lines):
        expected_tax = q2(sum(a * r / 100 for a, r in rates))
        diff = q2(inv.tax_amount - expected_tax)
        ok = abs(diff) <= tol
        out.append(mk(ctx, "ARITH_TAX", ok,
                      f"Tax {money(ctx, inv.tax_amount)} matches line tax rates." if ok else
                      f"Tax charged is {money(ctx, inv.tax_amount)} but the line tax rates give {money(ctx, expected_tax)} "
                      f"(difference {money(ctx, diff)}).",
                      expected=str(expected_tax), actual=str(inv.tax_amount), discrepancy=str(diff), evidence=_ev(ctx, "tax_amount")))
    else:
        out.append(mk(ctx, "ARITH_TAX", None, "Not checked - no tax rates stated on the invoice."))
    tc = arith.get("total_consistency")
    if tc is None:
        out.append(mk(ctx, "ARITH_TOTAL", None, "Not checked - subtotal or total missing."))
    else:
        diff = D(tc["difference"])
        if tc["ok"] and diff != 0:
            msg = f"Total is consistent; difference of {money(ctx, diff)} is within the rounding tolerance of {money(ctx, tol)}."
        elif tc["ok"]:
            msg = "Subtotal - discount + shipping + tax equals the invoice total."
        else:
            msg = (f"The invoice total {money(ctx, D(tc['actual']))} does not equal subtotal + tax - discount + shipping "
                   f"= {money(ctx, D(tc['expected']))} (difference {money(ctx, diff)}).")
        out.append(mk(ctx, "ARITH_TOTAL", tc["ok"], msg, expected=tc["expected"], actual=tc["actual"],
                      discrepancy=tc["difference"], evidence=_ev(ctx, "total_amount")))
    return out


# ============================================================================ VENDOR_VERIFICATION
def vendor_rules(ctx: Ctx) -> list[Outcome]:
    inv, vm = ctx.inv, ctx.vendor_match
    out: list[Outcome] = []
    if vm is None or vm.vendor is None:
        out.append(mk(ctx, "VENDOR_IDENTIFIED", False,
                      f"'{inv.vendor_name_raw or 'Unknown'}' is not in the vendor master. New vendors must be onboarded before payment.",
                      actual=inv.vendor_name_raw, evidence=_ev(ctx, "vendor_name")))
        out.append(mk(ctx, "VENDOR_STATUS", None, "Not checked - vendor unknown."))
        out.append(mk(ctx, "VENDOR_BANK_DETAILS", None, "Not checked - vendor unknown."))
        return out
    v = vm.vendor
    if vm.tax_id_conflict:
        out.append(mk(ctx, "VENDOR_IDENTIFIED", False,
                      f"Vendor matched by name to {v.name}, but the tax ID on the invoice ({inv.vendor_tax_id}) differs from the "
                      f"vendor master ({v.tax_id}).", expected=v.tax_id, actual=inv.vendor_tax_id))
    elif vm.name_conflict:
        out.append(mk(ctx, "VENDOR_IDENTIFIED", False,
                      f"The tax ID on the invoice belongs to {v.name}, but the invoice is issued by '{inv.vendor_name_raw}'. "
                      "This can be a trading name or an impersonation.", expected=v.name, actual=inv.vendor_name_raw))
    elif vm.method == "TEXT_SCAN":
        out.append(mk(ctx, "VENDOR_IDENTIFIED", False,
                      f"'{inv.vendor_name_raw or 'The seller'}' is not in the vendor master; {v.name} is only mentioned in the document "
                      "text. A reviewer must confirm who issued this invoice.", expected=v.name, actual=inv.vendor_name_raw))
    else:
        out.append(mk(ctx, "VENDOR_IDENTIFIED", True, f"{v.name} ({v.vendor_code}) - {vm.detail}.", actual=v.vendor_code))
    if v.status == "APPROVED":
        out.append(mk(ctx, "VENDOR_STATUS", True, f"Vendor {v.vendor_code} is approved.", actual=v.status))
    elif v.status == "BLOCKED":
        o = mk(ctx, "VENDOR_STATUS", False, f"Vendor {v.name} is BLOCKED in the vendor master. Payments to this vendor are not allowed.",
               expected="APPROVED", actual="BLOCKED")
        o.severity = "BLOCK"
        out.append(o)
    else:
        out.append(mk(ctx, "VENDOR_STATUS", False,
                      f"Vendor {v.name} is {v.status}: onboarding is not complete, so the invoice cannot be approved automatically.",
                      expected="APPROVED", actual=v.status))
    # every account printed on the document counts: a fraudulent "new" account may be added below the genuine one
    printed = [a.replace(" ", "") for a in [inv.bank_account, *((ctx.extracted.get("meta") or {}).get("bank_accounts") or [])] if a]
    if printed and v.bank_account:
        other = next((a for a in printed if a != v.bank_account.replace(" ", "")), None)
        same = other is None
        shown = other or printed[0]
        out.append(mk(ctx, "VENDOR_BANK_DETAILS", same,
                      "Bank account on the invoice matches the vendor master." if same else
                      f"The bank account on the invoice (ending {shown[-4:]}) differs from the account on file "
                      f"(ending {v.bank_account[-4:]}). Changed bank details are a common payment-fraud signal - verify with the "
                      "vendor using contact details already on file, not those on the invoice.",
                      expected=f"****{v.bank_account[-4:]}", actual=f"****{shown[-4:]}", evidence=_ev(ctx, "bank_account")))
    elif printed:
        out.append(mk(ctx, "VENDOR_BANK_DETAILS", False,
                      f"The invoice asks for payment to an account ending {printed[0][-4:]}, but the vendor master has no bank account on "
                      "file to compare it with.", actual=f"****{printed[0][-4:]}"))
    else:
        out.append(mk(ctx, "VENDOR_BANK_DETAILS", None, "No bank account printed on the invoice; payment uses the account on file."))
    return out


# ============================================================================ DUPLICATE_CHECK
def duplicate_rules(ctx: Ctx) -> list[Outcome]:
    db, inv, cfg = ctx.db, ctx.inv, ctx.cfg
    out: list[Outcome] = []
    doc = db.get(Document, inv.document_id)
    # Earlier invoices that are decided or in flight, plus ANY approved invoice even if it arrived later:
    # a slow scan can be overtaken by a second copy, and a failed invoice can be re-processed after re-submission.
    effective = func.coalesce(Invoice.final_decision, Invoice.decision)
    prior_q = (select(Invoice).where(Invoice.id != inv.id, or_(and_(Invoice.id < inv.id, Invoice.processing_status != "FAILED"),
                                                               effective == "APPROVED"))
               .order_by((effective == "APPROVED").desc(), Invoice.id))
    same_file = db.scalars(prior_q.join(Document, Document.id == Invoice.document_id).where(Document.sha256 == doc.sha256)).first()
    if same_file:
        out.append(mk(ctx, "DUP_EXACT_FILE", False,
                      f"This exact file was already received as {same_file.ref} ({same_file.source.lower()}).",
                      evidence={"duplicate_of": same_file.id, "ref": same_file.ref}))
        ctx.duplicate_of = same_file
    else:
        out.append(mk(ctx, "DUP_EXACT_FILE", True, "File has not been received before."))

    if not inv.vendor_id or not inv.invoice_number_norm:
        out.append(mk(ctx, "DUP_BUSINESS", None, "Not checked - vendor or invoice number unknown."))
    else:
        prior = db.scalars(prior_q.where(Invoice.vendor_id == inv.vendor_id,
                                         Invoice.invoice_number_norm == inv.invoice_number_norm,
                                         Invoice.doc_type == inv.doc_type)).all()
        live = [p for p in prior if p.effective_decision != "REJECTED"]
        tol = D(cfg["tolerances"]["rounding_abs"])
        same_amt = [p for p in live if p.total_amount is not None and inv.total_amount is not None
                    and abs(p.total_amount - inv.total_amount) <= tol]
        if same_amt:
            p = same_amt[0]
            channel = f" via {p.source.lower()}" if p.source != inv.source else ""
            out.append(mk(ctx, "DUP_BUSINESS", False,
                          f"Invoice {inv.invoice_number} from this vendor for {money(ctx, inv.total_amount)} was already received"
                          f"{channel} as {p.ref} (invoice number '{p.invoice_number}', status {p.effective_decision or p.processing_status}). "
                          "Paying it again would be a duplicate payment.",
                          expected="unique vendor + invoice number + amount", actual=f"duplicate of {p.ref}",
                          evidence={"duplicate_of": p.id, "ref": p.ref, "their_number": p.invoice_number}))
            ctx.duplicate_of = p
        elif live:
            p = live[0]
            o = mk(ctx, "DUP_BUSINESS", False,
                   f"Invoice number {inv.invoice_number} was already used by {p.ref} with a different amount "
                   f"({money(ctx, p.total_amount)} vs {money(ctx, inv.total_amount)}). This may be a revised invoice or a reused number.",
                   evidence={"related": p.id, "ref": p.ref})
            o.severity = "REVIEW"
            out.append(o)
        elif prior:
            p = prior[0]
            o = mk(ctx, "DUP_BUSINESS", False,
                   f"Invoice number {inv.invoice_number} was previously received and rejected as {p.ref}; this looks like a resubmission.",
                   evidence={"related": p.id, "ref": p.ref})
            o.severity = "REVIEW"
            out.append(o)
        else:
            out.append(mk(ctx, "DUP_BUSINESS", True, "No earlier invoice with the same vendor and invoice number."))

    # near-duplicates
    if not inv.vendor_id:
        out.append(mk(ctx, "DUP_NEAR", None, "Not checked - vendor unknown."))
        return out
    th = cfg["thresholds"]
    window = th["near_duplicate_window_days"]
    amt_pct = D(th["near_duplicate_amount_pct"]) / 100
    others = db.scalars(prior_q.where(Invoice.vendor_id == inv.vendor_id, Invoice.doc_type == inv.doc_type)).all()
    hits = []
    for p in others:
        if ctx.duplicate_of is not None and p.id == ctx.duplicate_of.id:
            continue
        if inv.invoice_number_norm and p.invoice_number_norm == inv.invoice_number_norm:
            continue  # handled by DUP_BUSINESS
        reasons = []
        n1, n2 = inv.invoice_number_norm or "", p.invoice_number_norm or ""
        num_similar = False
        if n1 and n2:
            if confusable_key(n1) == confusable_key(n2):
                reasons.append(f"invoice numbers '{inv.invoice_number}' and '{p.invoice_number}' differ only by look-alike characters")
                num_similar = True
            elif (n1.startswith(n2) or n2.startswith(n1)) and min(len(n1), len(n2)) >= 5:
                reasons.append(f"invoice number '{inv.invoice_number}' extends '{p.invoice_number}' (revision suffix)")
                num_similar = True
        amt_close = (p.total_amount is not None and inv.total_amount is not None and inv.total_amount > 0
                     and abs(p.total_amount - inv.total_amount) <= inv.total_amount * amt_pct)
        days = abs((p.invoice_date - inv.invoice_date).days) if p.invoice_date and inv.invoice_date else None
        if amt_close:
            reasons.append(f"same amount ({money(ctx, p.total_amount)})")
        if days is not None and days <= window:
            reasons.append(f"dated {days} day(s) apart")
        same_po = p.po_id is not None and p.po_id == inv.po_id
        if same_po:
            reasons.append("same PO")
        # Signals: similar number with any corroboration, or same amount + PO within 3 days (re-keyed number)
        if (num_similar and (amt_close or (days is not None and days <= window) or same_po)) or \
           (amt_close and days is not None and days <= 3 and same_po and not num_similar):
            hits.append((p, reasons))
    if hits:
        p, reasons = hits[0]
        out.append(mk(ctx, "DUP_NEAR", False,
                      f"Possible duplicate or revision of {p.ref} ({p.source.lower()}, status {p.effective_decision or p.processing_status}): "
                      + "; ".join(reasons) + ". A reviewer must confirm whether this replaces, duplicates or is separate from the earlier invoice.",
                      evidence={"related": p.id, "ref": p.ref, "reasons": reasons}))
    else:
        out.append(mk(ctx, "DUP_NEAR", True, "No similar invoices from this vendor."))
    return out


# ============================================================================ PO_MATCHING
def po_rules(ctx: Ctx) -> list[Outcome]:
    inv, pm, cfg = ctx.inv, ctx.po_match, ctx.cfg
    out: list[Outcome] = []
    po: PurchaseOrder | None = pm.po if pm else None
    if pm is None or (po is None and not pm.ambiguous):
        out.append(mk(ctx, "PO_REFERENCE", False,
                      (pm.detail if pm else "No PO could be determined.") + " A valid PO is required to pay this invoice.",
                      actual=inv.po_number_raw, evidence=_ev(ctx, "po_number")))
    elif pm.ambiguous:
        cands = ", ".join(f"{c.po.po_number} (score {c.score:.0f})" for c in pm.candidates[:3])
        out.append(mk(ctx, "PO_REFERENCE", False,
                      f"{pm.detail} Candidates: {cands}. A reviewer must select the correct PO.",
                      evidence={"candidates": [c.po.po_number for c in pm.candidates[:3]]}))
    elif pm.method == "INFERRED":
        allow = cfg["policies"].get("allow_auto_approve_inferred_po", False)
        out.append(mk(ctx, "PO_REFERENCE", allow,
                      f"{pm.detail} " + ("Policy allows auto-approval of inferred POs." if allow else
                                         "Policy requires a reviewer to confirm an inferred PO before approval."),
                      actual=po.po_number))
    else:
        out.append(mk(ctx, "PO_REFERENCE", True, pm.detail, actual=po.po_number, evidence=_ev(ctx, "po_number")))

    if po is None:
        for code in ("PO_STATUS", "PO_EXPIRY", "PO_VENDOR", "PO_CURRENCY"):
            out.append(mk(ctx, code, None, "Not checked - no PO identified."))
        return out
    if po.status == "OPEN":
        out.append(mk(ctx, "PO_STATUS", True, f"{po.po_number} is open.", actual=po.status))
    else:
        out.append(mk(ctx, "PO_STATUS", False,
                      f"{po.po_number} is {po.status}. No further invoices can be paid against it; the vendor must reference an open PO.",
                      expected="OPEN", actual=po.status))
    if inv.invoice_date and po.expiry_date and inv.invoice_date > po.expiry_date:
        out.append(mk(ctx, "PO_EXPIRY", False,
                      f"{po.po_number} expired on {po.expiry_date:%d %b %Y}, before the invoice date {inv.invoice_date:%d %b %Y}.",
                      expected=f"<= {po.expiry_date.isoformat()}", actual=inv.invoice_date.isoformat()))
    elif inv.invoice_date and inv.invoice_date < po.issue_date:
        out.append(mk(ctx, "PO_EXPIRY", False,
                      f"Invoice date {inv.invoice_date:%d %b %Y} is before the PO was issued ({po.issue_date:%d %b %Y}).",
                      expected=f">= {po.issue_date.isoformat()}", actual=inv.invoice_date.isoformat()))
    else:
        out.append(mk(ctx, "PO_EXPIRY", True if inv.invoice_date else None,
                      f"Invoice date is within the PO validity ({po.issue_date:%d %b %Y} - "
                      f"{po.expiry_date:%d %b %Y})." if inv.invoice_date and po.expiry_date else "PO validity not checked."))
    if inv.vendor_id is None:
        out.append(mk(ctx, "PO_VENDOR", None, "Not checked - vendor unknown."))
    elif po.vendor_id == inv.vendor_id:
        out.append(mk(ctx, "PO_VENDOR", True, f"{po.po_number} was issued to this vendor."))
    else:
        owner = ctx.db.get(Vendor, po.vendor_id)
        out.append(mk(ctx, "PO_VENDOR", False,
                      f"{po.po_number} was issued to {owner.name}, not to the invoicing vendor. The PO reference may be wrong.",
                      expected=owner.name, actual=inv.vendor.name if inv.vendor else inv.vendor_name_raw))
    if inv.currency and inv.currency != po.currency:
        out.append(mk(ctx, "PO_CURRENCY", False, f"Invoice is in {inv.currency} but {po.po_number} is in {po.currency}.",
                      expected=po.currency, actual=inv.currency))
    else:
        out.append(mk(ctx, "PO_CURRENCY", True if inv.currency else None, f"Currency {po.currency} matches the PO."))
    return out


# ============================================================================ FINANCIAL_VALIDATION
def financial_rules(ctx: Ctx) -> list[Outcome]:
    inv, cfg = ctx.inv, ctx.cfg
    out: list[Outcome] = []
    po = ctx.po_match.po if ctx.po_match else None
    tol = cfg["tolerances"]
    comparable = po is not None and (not inv.currency or inv.currency == po.currency) and (inv.vendor_id is None or po.vendor_id == inv.vendor_id)
    if not comparable:
        reason = "no PO identified" if po is None else "PO belongs to another vendor or currency"
        for code in ("LINE_MATCH", "LINE_PRICE", "LINE_QTY", "ITEM_VALUE", "PO_BALANCE"):
            out.append(mk(ctx, code, None, f"Not checked - {reason}."))
    else:
        price_tol = D(tol["price_pct"]) / 100
        qty_tol = D(tol["qty_pct"]) / 100
        if not inv.lines:
            out.append(mk(ctx, "LINE_MATCH", False, "No line items could be read, so the invoice cannot be compared with what was ordered."))
            for code in ("LINE_PRICE", "LINE_QTY", "ITEM_VALUE"):
                out.append(mk(ctx, code, None, "Not checked - no line items."))
        elif ctx.bundled:
            rest, allow = po.remaining_amount, po_allowance(po, tol)
            full = inv.total_amount is not None and abs(inv.total_amount - rest) <= allow
            out.append(mk(ctx, "LINE_MATCH", full,
                          f"One bundled line covers all {len(po.lines)} PO lines: its total equals the remaining PO balance of {money(ctx, rest)}."
                          if full else
                          f"The single line '{inv.lines[0].description[:60]}' matches none of the {len(po.lines)} PO lines and its total is not "
                          f"the full remaining balance of {money(ctx, rest)}, so it is unclear what is being billed.",
                          expected=str(q2(rest)), actual=None if inv.total_amount is None else str(inv.total_amount), evidence={"bundled": True}))
            out.append(mk(ctx, "LINE_PRICE", None, "Not checked - bundled invoice (no unit prices per PO line)."))
            out.append(mk(ctx, "LINE_QTY", None, "Not checked - bundled invoice."))
            out.append(mk(ctx, "ITEM_VALUE", None, "Not checked - bundled invoice, validated against the whole PO."))
        else:
            unmatched = [inv.lines[m.invoice_line_idx] for m in ctx.line_matches if m.po_line is None]
            out.append(mk(ctx, "LINE_MATCH", not unmatched,
                          f"All {len(inv.lines)} invoice line(s) matched to PO lines." if not unmatched else
                          f"{len(unmatched)} invoice line(s) have no corresponding PO line: " +
                          "; ".join(f"'{li.description[:50]}'" for li in unmatched[:3]) + ".",
                          evidence={"matches": [{"line": m.invoice_line_idx + 1, "po_line": m.po_line.line_no if m.po_line else None,
                                                  "reason": m.reason} for m in ctx.line_matches]}))
            price_issues, qty_issues, price_warn = [], [], []
            no_price = [li.description[:50] for li in inv.lines if li.unit_price is None]
            no_qty = [li.description[:50] for li in inv.lines if li.quantity is None]
            for m in ctx.line_matches:
                li, pl = inv.lines[m.invoice_line_idx], m.po_line
                if pl is None:
                    continue
                if li.unit_price is not None:
                    limit = pl.unit_price * (1 + price_tol)
                    if li.unit_price > limit:
                        pct = (li.unit_price - pl.unit_price) / pl.unit_price * 100 if pl.unit_price else Decimal(100)
                        price_issues.append(dict(line=li.description[:60], po_price=str(pl.unit_price), inv_price=str(li.unit_price),
                                                 pct=f"{pct:.1f}", excess=str(q2((li.unit_price - pl.unit_price) * (li.quantity or 1)))))
                    elif li.unit_price > pl.unit_price:
                        price_warn.append(f"{li.description[:40]}: {li.unit_price} vs PO {pl.unit_price} "
                                          f"(+{(li.unit_price - pl.unit_price) / pl.unit_price * 100:.2f}%, within {tol['price_pct']}%)")
                if li.quantity is not None:
                    already = pl.invoiced_quantity or Decimal(0)
                    allowed = pl.quantity * (1 + qty_tol)
                    if already + li.quantity > allowed:
                        qty_issues.append(dict(line=li.description[:60], po_qty=fq(pl.quantity), already=fq(already),
                                               this=fq(li.quantity), excess=fq(already + li.quantity - pl.quantity)))
            if price_issues:
                p = price_issues[0]
                out.append(mk(ctx, "LINE_PRICE", False,
                              f"Unit price for '{p['line']}' is {money(ctx, D(p['inv_price']))} vs PO price {money(ctx, D(p['po_price']))} "
                              f"(+{p['pct']}%, tolerance {tol['price_pct']}%). Overcharge on this line: {money(ctx, D(p['excess']))}.",
                              expected=p["po_price"], actual=p["inv_price"], discrepancy=p["excess"], evidence={"lines": price_issues}))
            elif no_price:
                out.append(mk(ctx, "LINE_PRICE", False, f"No unit price is stated for '{no_price[0]}', so it cannot be compared with the PO price."))
            else:
                msg = "All unit prices are at or below PO prices." if not price_warn else \
                    "Unit prices within tolerance: " + "; ".join(price_warn)
                out.append(mk(ctx, "LINE_PRICE", True, msg, evidence={"within_tolerance": price_warn} if price_warn else None))
            if qty_issues:
                q = qty_issues[0]
                out.append(mk(ctx, "LINE_QTY", False,
                              f"'{q['line']}': PO quantity {q['po_qty']}, already invoiced {q['already']}, this invoice {q['this']} "
                              f"- exceeds the PO by {q['excess']}.",
                              expected=f"<= {q['po_qty']}", actual=fq(D(q["already"]) + D(q["this"])), discrepancy=q["excess"],
                              evidence={"lines": qty_issues}))
            elif no_qty:
                out.append(mk(ctx, "LINE_QTY", False, f"No quantity is stated for '{no_qty[0]}', so it cannot be compared with the ordered quantity."))
            else:
                out.append(mk(ctx, "LINE_QTY", True, "Cumulative invoiced quantities are within PO quantities."))
            out.append(_item_value(ctx, unmatched, no_qty, price_tol))
        # cumulative amount
        if inv.total_amount is not None:
            remaining = po.remaining_amount
            allow = po_allowance(po, tol)
            excess = q2(inv.total_amount - remaining)
            detail = {"po_total": str(po.total_amount), "committed": str(po.committed_amount), "remaining": str(q2(remaining)),
                      "invoice_total": str(inv.total_amount), "excess": str(excess), "tolerance": str(q2(allow))}
            if inv.total_amount <= remaining + allow:
                msg = (f"Invoice {money(ctx, inv.total_amount)} is within the remaining authorisation of {po.po_number}: "
                       f"{money(ctx, po.total_amount)} authorised, {money(ctx, po.committed_amount)} already committed, "
                       f"{money(ctx, remaining)} remaining.")
                if excess > 0:
                    msg += f" (Exceeds by {money(ctx, excess)}, within tolerance of {money(ctx, allow)}.)"
                out.append(mk(ctx, "PO_BALANCE", True, msg, expected=f"<= {q2(remaining)}", actual=str(inv.total_amount), evidence=detail))
            else:
                out.append(mk(ctx, "PO_BALANCE", False,
                              f"Approving this invoice would exceed the authorisation on {po.po_number} by {money(ctx, excess)}. "
                              f"PO authorised {money(ctx, po.total_amount)}; previously committed {money(ctx, po.committed_amount)}; "
                              f"remaining {money(ctx, remaining)}; this invoice {money(ctx, inv.total_amount)}.",
                              expected=f"<= {q2(remaining)}", actual=str(inv.total_amount), discrepancy=str(excess), evidence=detail))
        else:
            out.append(mk(ctx, "PO_BALANCE", None, "Not checked - invoice total unknown."))
    # high value
    limits = cfg["thresholds"]["auto_approve_limit"]
    limit = limits.get(inv.currency or "INR")
    if inv.total_amount is not None and limit is not None:
        ok = inv.total_amount <= D(limit)
        out.append(mk(ctx, "HIGH_VALUE", ok,
                      f"Amount is below the auto-approval limit of {money(ctx, D(limit))}." if ok else
                      f"Amount {money(ctx, inv.total_amount)} is above the auto-approval limit of {money(ctx, D(limit))}; "
                      "an AP manager must approve.", expected=f"<= {limit}", actual=str(inv.total_amount)))
    elif inv.total_amount is not None:
        out.append(mk(ctx, "HIGH_VALUE", False, f"No auto-approval limit is configured for {inv.currency}, so an AP manager must approve."))
    else:
        out.append(mk(ctx, "HIGH_VALUE", None, "Not checked - invoice total unknown."))
    return out


def po_allowance(po: PurchaseOrder, tol: dict) -> Decimal:
    """How far the total billed against a PO may exceed its authorised amount."""
    return q2(min(po.total_amount * D(tol["po_amount_pct"]) / 100, D(tol["po_amount_abs_max"])))


def _item_value(ctx: Ctx, unmatched: list, no_qty: list, price_tol: Decimal) -> Outcome:
    """Invoice total vs what the PO allows for exactly the items and quantities billed."""
    inv = ctx.inv
    if unmatched or no_qty or inv.total_amount is None:
        return mk(ctx, "ITEM_VALUE", None, "Not checked - not every line could be matched and quantified.")
    worth = q2(sum((inv.lines[m.invoice_line_idx].quantity * m.po_line.unit_price * (1 + m.po_line.tax_rate / 100)
                    for m in ctx.line_matches), Decimal(0)))
    limit = q2(worth * (1 + price_tol) + D(ctx.cfg["tolerances"]["rounding_abs"]))
    excess = q2(inv.total_amount - worth)
    if inv.total_amount <= limit:
        return mk(ctx, "ITEM_VALUE", True, f"The PO value of the billed items including tax is {money(ctx, worth)}; the invoice is within it.",
                  expected=f"<= {limit}", actual=str(inv.total_amount))
    why = []
    if inv.shipping:
        why.append(f"freight/shipping of {money(ctx, inv.shipping)} is not on the PO")
    po_tax = q2(sum((inv.lines[m.invoice_line_idx].quantity * m.po_line.unit_price * m.po_line.tax_rate / 100
                     for m in ctx.line_matches), Decimal(0)))
    if inv.tax_amount is not None and inv.tax_amount > po_tax * (1 + price_tol) + 1:
        why.append(f"tax is {money(ctx, inv.tax_amount)} but the PO tax rates give {money(ctx, po_tax)}")
    return mk(ctx, "ITEM_VALUE", False,
              f"The invoice total {money(ctx, inv.total_amount)} is {money(ctx, excess)} more than the PO value of the billed items "
              f"including tax ({money(ctx, worth)})" + (": " + "; ".join(why) if why else "") + ".",
              expected=f"<= {limit}", actual=str(inv.total_amount), discrepancy=str(excess))


def controls_complete(ctx: Ctx, outcomes: list[Outcome]) -> Outcome:
    if any(o.failed and o.severity in ("BLOCK", "REVIEW") for o in outcomes):
        return mk(ctx, "CONTROLS_COMPLETE", None, "Not needed - the invoice is already held by another check.")
    done = {o.code for o in outcomes if o.outcome in ("PASS", "FAIL")}
    missing = sorted(ESSENTIAL_CONTROLS - done)
    return mk(ctx, "CONTROLS_COMPLETE", not missing, "All essential controls were performed." if not missing else
              "These essential checks could not be performed: " + ", ".join(RULES[c][0].lower() for c in missing) + ".",
              evidence={"missing": missing} if missing else None)


def set_bundled(ctx: Ctx):
    po = ctx.po_match.po if ctx.po_match else None
    ctx.bundled = bool(po and is_bundled(ctx.inv.lines, po, ctx.line_matches)) if po else False


def norm_number(s):
    return norm_invoice_number(s) or None
