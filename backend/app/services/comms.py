"""Vendor communication: drafts generated from recorded rule results (no free-form AI text),
approval gate for sensitive messages, sandbox/allowlist enforcement for sending.
Bank details and internal PO balances are never included in outbound messages."""
from __future__ import annotations

import smtplib
import ssl
from email.message import EmailMessage

from sqlalchemy import select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Invoice, Vendor, VendorCommunication, utcnow
from ..money import fmt_money
from .audit import audit

SIGNATURE = "\n\nRegards,\nAccounts Payable\n{company}\n(This message was prepared by the InvoiceIQ AP workflow.)"

# template -> (requires approval, subject, body)
TEMPLATES = {
    "ACKNOWLEDGEMENT": (False, "Invoice {number} received",
                        "Dear {vendor},\n\nWe have received your invoice {number} dated {date} for {amount}. "
                        "It has been validated against purchase order {po} and scheduled for payment according to the agreed terms."),
    "MISSING_INVOICE_NUMBER": (True, "Action required: invoice number missing ({ref})",
                               "Dear {vendor},\n\nWe received a document from you for {amount} that does not show an invoice number. "
                               "To avoid duplicate payments we can only process invoices with a unique invoice number. "
                               "Please re-issue the invoice with an invoice number."),
    "MISSING_PO": (True, "Action required: purchase order reference for invoice {number}",
                   "Dear {vendor},\n\nYour invoice {number} for {amount} does not quote a valid purchase order number. "
                   "Please confirm the PO number this invoice relates to, or re-issue the invoice quoting it."),
    "AMOUNT_DISCREPANCY": (True, "Query on invoice {number}",
                           "Dear {vendor},\n\nWe are unable to approve invoice {number} ({amount}) in its current form because:\n{issues}\n\n"
                           "Please review and send a corrected invoice or credit note if appropriate."),
    "DUPLICATE": (True, "Invoice {number} already received",
                  "Dear {vendor},\n\nInvoice {number} for {amount} appears to have been received already, so this copy "
                  "will not be processed again. If this is a different invoice, please reply with an explanation."),
    "INCORRECT_DOCUMENT": (True, "Document could not be processed ({ref})",
                           "Dear {vendor},\n\nWe could not process the document you sent ({filename}): {issues}\n\n"
                           "Please send the invoice as an unprotected PDF, PNG or JPEG file."),
    "NO_ATTACHMENT": (True, "Re: {subject}",
                      "Hello,\n\nThank you for your email. We could not find an invoice attached. "
                      "Please reply with the invoice attached as a PDF, PNG or JPEG file."),
}

# Rule messages are written for AP staff. Where they contain internal figures, vendors get this text instead.
VENDOR_SAFE = {"PO_BALANCE": "The invoice exceeds the amount still authorised on the purchase order {po}."}
DISCREPANCY_CODES = {"PO_BALANCE", "ITEM_VALUE", "LINE_PRICE", "LINE_QTY", "ARITH_TOTAL", "ARITH_TAX", "ARITH_LINES_SUBTOTAL", "PO_CURRENCY",
                     "PO_STATUS", "PO_EXPIRY"}


def _ctx(inv: Invoice, vendor: Vendor | None) -> dict:
    s = get_settings()
    return {
        "vendor": vendor.name if vendor else (inv.vendor_name_raw or "Supplier"),
        "number": inv.invoice_number or "(no number)",
        "date": inv.invoice_date.strftime("%d %b %Y") if inv.invoice_date else "(no date)",
        "amount": fmt_money(inv.total_amount, inv.currency) if inv.total_amount is not None else "(amount unclear)",
        "po": inv.po.po_number if inv.po else "(none)",
        "ref": inv.ref,
        "company": s.company_name,
        "filename": inv.document.filename if inv.document else "",
    }


def draft(db: Session, template: str, inv: Invoice | None, to: str | None, extra: dict | None = None,
          vendor: Vendor | None = None) -> VendorCommunication:
    needs_approval, subj, body = TEMPLATES[template]
    ctx = _ctx(inv, vendor) if inv else {"company": get_settings().company_name}
    ctx.update(extra or {})
    s_subj = subj.format_map(_Default(ctx))
    s_body = (body + SIGNATURE).format_map(_Default(ctx))
    comm = VendorCommunication(invoice_id=inv.id if inv else None, vendor_id=vendor.id if vendor else None, template=template,
                               to_address=to, subject=s_subj, body=s_body, requires_approval=needs_approval,
                               status="PENDING_APPROVAL" if needs_approval else "APPROVED")
    db.add(comm)
    db.flush()
    return comm


def send_ready(db: Session, invoice_id: int) -> None:
    """Send messages that need no human approval. Called after the decision has been committed."""
    for c in db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == invoice_id,
                                                          VendorCommunication.status == "APPROVED",
                                                          VendorCommunication.requires_approval.is_(False))).all():
        send(db, c, actor="system")
        db.commit()


class _Default(dict):
    def __missing__(self, key):
        return "{" + key + "}"


def drafts_for_decision(db: Session, inv: Invoice, failed: list, decision: str):
    vendor = inv.vendor
    to = vendor.email if vendor else None
    if inv.source == "EMAIL" and not to and inv.email_id:
        from ..models import EmailMessage

        em = db.get(EmailMessage, inv.email_id)
        to = em.from_address if em else None
    codes = {o.code for o in failed}
    if decision == "APPROVED":
        draft(db, "ACKNOWLEDGEMENT", inv, to, vendor=vendor)
        return
    if codes & {"DUP_BUSINESS", "DUP_EXACT_FILE"}:
        draft(db, "DUPLICATE", inv, to, vendor=vendor)
        return
    if "REQ_INVOICE_NUMBER" in codes:
        draft(db, "MISSING_INVOICE_NUMBER", inv, to, vendor=vendor)
    if "PO_REFERENCE" in codes and not inv.po_number_raw:
        draft(db, "MISSING_PO", inv, to, vendor=vendor)
    po = inv.po.po_number if inv.po else "quoted"
    issues = [f"- {VENDOR_SAFE.get(o.code, o.message).replace('{po}', po)}" for o in failed if o.code in DISCREPANCY_CODES]
    if issues:
        draft(db, "AMOUNT_DISCREPANCY", inv, to, {"issues": "\n".join(issues)}, vendor=vendor)
    if "DOC_TYPE" in codes and inv.doc_type not in ("credit_note",):
        draft(db, "INCORRECT_DOCUMENT", inv, to, {"issues": "it is not an invoice."}, vendor=vendor)


def _allowed(to: str | None) -> bool:
    if not to:
        return False
    allow = get_settings().allowlist
    to = to.lower()
    return any(to == a or (a.startswith("@") and to.endswith(a)) for a in allow)


def send(db: Session, comm: VendorCommunication, actor: str) -> VendorCommunication:
    s = get_settings()
    if s.email_mode != "live":
        comm.status = "SANDBOXED"
        comm.sent_at = utcnow()
        comm.error = None
    elif not _allowed(comm.to_address):
        comm.status = "BLOCKED"
        comm.error = f"Recipient {comm.to_address!r} is not on the outbound allowlist"
    elif not s.smtp_configured:
        comm.status = "FAILED"
        comm.error = "SMTP is not configured"
    else:
        try:
            msg = EmailMessage()
            msg["From"] = s.smtp_from
            msg["To"] = comm.to_address
            msg["Subject"] = comm.subject
            msg.set_content(comm.body)
            with smtplib.SMTP(s.smtp_host, s.smtp_port, timeout=20) as smtp:
                smtp.starttls(context=ssl.create_default_context())  # verifies the server certificate
                smtp.login(s.smtp_user, s.smtp_password)
                smtp.send_message(msg)
            comm.status = "SENT"
            comm.sent_at = utcnow()
        except Exception as exc:  # pragma: no cover - network
            comm.status = "FAILED"
            comm.error = str(exc)[:500]
    audit(db, actor, "COMMUNICATION_" + comm.status, "communication", comm.id,
          f"{comm.template} to {comm.to_address}: {comm.status}", after={"subject": comm.subject, "error": comm.error})
    return comm
