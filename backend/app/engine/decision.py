"""Decision aggregation, explanations and atomic PO commitment."""
from __future__ import annotations

from sqlalchemy import delete, select, update
from sqlalchemy.orm import Session

from ..models import Invoice, PaymentClaim, POCommitment, POLine, PurchaseOrder, RuleSet, utcnow
from ..money import fmt_money, q2
from .catalog import DEFAULT_CONFIG, merged_config
from .rules import Outcome, po_allowance

SEV_ORDER = {"BLOCK": 0, "REVIEW": 1, "WARN": 2, "INFO": 3}

NEXT_ACTION = {
    "DOC_TYPE": "Route the document to the right team (credit notes: match to the original invoice and adjust the payable). "
                "Ask the vendor for the actual invoice if one is expected.",
    "PROMPT_INJECTION": "Open the original document and verify every value manually; report the vendor to procurement if the text "
                        "looks deliberate.",
    "EXTRACTION_QUALITY": "Compare the extracted values with the original document, correct any errors, then re-run validation.",
    "REQ_INVOICE_NUMBER": "Request a re-issued invoice with an invoice number (draft prepared), or enter it if visible on the document.",
    "REQ_INVOICE_DATE": "Confirm the correct invoice date with the vendor, correct it, then re-run validation.",
    "INVOICE_DATE_RANGE": "Confirm the invoice date with the vendor.",
    "REQ_TOTAL": "Enter the invoice total from the document and re-run validation.",
    "REQ_CURRENCY": "Confirm the invoice currency.",
    "ARITH_LINE_MATH": "Ask the vendor to correct the line amounts.",
    "ARITH_LINES_SUBTOTAL": "Check the line items against the subtotal; request a corrected invoice if the vendor made an error.",
    "ARITH_TAX": "Ask the vendor for a corrected invoice with the right tax amount (draft prepared).",
    "ARITH_TOTAL": "Check the scanned figures against the original; if the vendor's arithmetic is wrong, request a corrected invoice.",
    "VENDOR_IDENTIFIED": "Start vendor onboarding (KYC, tax and bank verification) before this invoice can be paid.",
    "VENDOR_STATUS": "Complete vendor onboarding / resolve the vendor's status with procurement.",
    "VENDOR_BANK_DETAILS": "Call the vendor on the phone number already on file to confirm the bank change; update the vendor master "
                           "only through the controlled change process.",
    "DUP_EXACT_FILE": "No payment. The same file was already received.",
    "DUP_BUSINESS": "No payment. Inform the vendor that this invoice was already received (draft prepared).",
    "DUP_NEAR": "Compare both invoices. If this one replaces the earlier invoice, reject the earlier one first; otherwise reject this one.",
    "PO_REFERENCE": "Select the correct purchase order from the ranked candidates, or ask the vendor for the PO number.",
    "PO_STATUS": "No payment against this PO. Ask the requester whether a new PO is needed.",
    "PO_EXPIRY": "Ask the PO owner to extend the PO validity or raise a new PO.",
    "PO_VENDOR": "Confirm the PO number with the vendor; the quoted PO belongs to a different vendor.",
    "PO_CURRENCY": "Ask the vendor to invoice in the PO currency, or ask procurement to amend the PO.",
    "LINE_MATCH": "Check that the invoiced items were ordered on this PO.",
    "LINE_PRICE": "Ask the vendor for a credit note for the price difference, or ask procurement to approve a PO price amendment.",
    "LINE_QTY": "Confirm the delivered quantity with the receiving team; request a corrected invoice for the excess.",
    "PO_BALANCE": "Ask the requester to approve a PO amendment for the excess amount, or ask the vendor to invoice only the "
                  "remaining balance.",
    "HIGH_VALUE": "AP manager approval required.",
    "ITEM_VALUE": "Ask the vendor to remove or justify the extra charge or tax, or ask procurement to amend the PO.",
    "CORRECTION_CONTROL": "A different AP manager compares the corrected values with the document and approves or rejects.",
    "CONTROLS_COMPLETE": "Complete the missing information, then re-run validation.",
}


def load_rule_set(db: Session) -> tuple[int, dict]:
    rs = db.scalars(select(RuleSet).where(RuleSet.active.is_(True)).order_by(RuleSet.version.desc())).first()
    if rs is None:
        return 0, merged_config(DEFAULT_CONFIG)
    return rs.version, merged_config(rs.config)


# Within a severity, lead the explanation with the most business-critical finding.
CODE_PRIORITY = ["DUP_EXACT_FILE", "DUP_BUSINESS", "VENDOR_STATUS", "DOC_TYPE", "PO_STATUS", "VENDOR_BANK_DETAILS",
                 "PROMPT_INJECTION", "DUP_NEAR", "VENDOR_IDENTIFIED", "PO_BALANCE", "PO_REFERENCE", "PO_VENDOR", "PO_CURRENCY",
                 "PO_EXPIRY", "LINE_PRICE", "LINE_QTY", "ITEM_VALUE", "CORRECTION_CONTROL", "HIGH_VALUE", "ARITH_TOTAL", "ARITH_TAX", "ARITH_LINES_SUBTOTAL",
                 "ARITH_LINE_MATH", "REQ_INVOICE_NUMBER", "REQ_INVOICE_DATE", "REQ_TOTAL", "EXTRACTION_QUALITY", "LINE_MATCH"]


def _rank(o: Outcome) -> tuple[int, int]:
    return SEV_ORDER.get(o.severity, 9), CODE_PRIORITY.index(o.code) if o.code in CODE_PRIORITY else 99


def aggregate(outcomes: list[Outcome]) -> tuple[str, list[Outcome], list[Outcome], list[Outcome]]:
    failed = sorted([o for o in outcomes if o.failed], key=_rank)
    blocking = [o for o in failed if o.severity == "BLOCK"]
    review = [o for o in failed if o.severity == "REVIEW"]
    warns = [o for o in failed if o.severity in ("WARN", "INFO")]
    if blocking:
        return "REJECTED", failed, blocking, warns
    if review:
        return "REVIEW_REQUIRED", failed, review, warns
    return "APPROVED", failed, [], warns


def summarize(inv: Invoice, decision: str, outcomes: list[Outcome], primary: list[Outcome], warns: list[Outcome]) -> tuple[str, str]:
    vendor = inv.vendor.name if inv.vendor else (inv.vendor_name_raw or "Unknown vendor")
    amount = fmt_money(inv.total_amount, inv.currency) if inv.total_amount is not None else "an unknown amount"
    number = inv.invoice_number or "(no number)"
    passed = sum(1 for o in outcomes if o.outcome == "PASS")
    if decision == "APPROVED":
        s = (f"Approved: {vendor} invoice {number} for {amount} matches {inv.po.po_number if inv.po else 'its PO'} "
             f"and passed all {passed} applicable checks.")
        if warns:
            s += " Note: " + " ".join(o.message for o in warns[:2])
        return s, "Release for payment on the due date" + (f" ({inv.due_date:%d %b %Y})." if inv.due_date else ".")
    lead = "Rejected" if decision == "REJECTED" else "Needs review"
    s = f"{lead}: {primary[0].message}"
    if len(primary) > 1:
        s += f" Also: {primary[1].message}"
    if len(primary) > 2:
        s += f" (+{len(primary) - 2} more issue(s).)"
    action = NEXT_ACTION.get(primary[0].code, "Review the failed checks.")
    return s, action


def commit_po(db: Session, inv: Invoice, cfg: dict, actor: str, override: bool = False) -> tuple[bool, str]:
    """Atomically reserve the invoice amount against the PO balance.

    The conditional UPDATE (balance check inside the WHERE clause) makes the check-and-reserve
    a single atomic statement, so two invoices processed concurrently can never both consume
    the same remaining balance. Returns (ok, message)."""
    if inv.po_id is None or inv.total_amount is None or inv.total_amount <= 0:
        return False, "An invoice can only be approved with a purchase order and a total greater than zero"
    existing = db.scalars(select(POCommitment).where(POCommitment.invoice_id == inv.id, POCommitment.status == "ACTIVE")).first()
    if existing:
        return True, "Already committed"
    po = db.get(PurchaseOrder, inv.po_id)
    amt = q2(inv.total_amount)
    stmt = update(PurchaseOrder).where(PurchaseOrder.id == po.id)
    if not override:
        stmt = stmt.where(PurchaseOrder.committed_amount + amt <= PurchaseOrder.total_amount + po_allowance(po, cfg["tolerances"]))
    res = db.execute(stmt.values(committed_amount=PurchaseOrder.committed_amount + amt).execution_options(synchronize_session=False))
    if res.rowcount != 1:
        return False, "PO balance was consumed by another invoice approved at the same time"
    for li in inv.lines:
        if li.matched_po_line_id and li.quantity is not None:
            db.execute(update(POLine).where(POLine.id == li.matched_po_line_id)
                       .values(invoiced_quantity=POLine.invoiced_quantity + li.quantity)
                       .execution_options(synchronize_session=False))
    db.add(POCommitment(po_id=po.id, invoice_id=inv.id, amount=amt, created_by=actor))
    # unique per invoice and per vendor + invoice number: the database refuses a second live approval
    db.add(PaymentClaim(invoice_id=inv.id, vendor_id=inv.vendor_id, invoice_number_norm=inv.invoice_number_norm))
    db.flush()
    db.refresh(po)
    return True, f"Committed {fmt_money(amt, po.currency)} against {po.po_number}; remaining {fmt_money(po.remaining_amount, po.currency)}"


def release_po(db: Session, inv: Invoice, actor: str) -> bool:
    c = db.scalars(select(POCommitment).where(POCommitment.invoice_id == inv.id, POCommitment.status == "ACTIVE")).first()
    if not c:
        return False
    db.execute(update(PurchaseOrder).where(PurchaseOrder.id == c.po_id)
               .values(committed_amount=PurchaseOrder.committed_amount - c.amount).execution_options(synchronize_session=False))
    for li in inv.lines:
        if li.matched_po_line_id and li.quantity is not None:
            db.execute(update(POLine).where(POLine.id == li.matched_po_line_id)
                       .values(invoiced_quantity=POLine.invoiced_quantity - li.quantity).execution_options(synchronize_session=False))
    db.execute(delete(PaymentClaim).where(PaymentClaim.invoice_id == inv.id))
    c.status = "RELEASED"
    c.released_at = utcnow()
    return True
