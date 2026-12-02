"""Plain-dict serialisers (Decimal -> string to avoid float rounding in JSON)."""
from __future__ import annotations

from datetime import date, datetime
from decimal import Decimal

from ..models import (
    AuditLog,
    EmailMessage,
    Invoice,
    MatchCandidate,
    POLine,
    ProcessingRun,
    PurchaseOrder,
    ReviewTask,
    RuleResult,
    Vendor,
    VendorCommunication,
    WorkflowEvent,
)


def s(v):
    if v is None:
        return None
    if isinstance(v, Decimal):
        return str(v)
    if isinstance(v, (datetime, date)):
        return v.isoformat()
    return v


def invoice_row(inv: Invoice) -> dict:
    return {
        "id": inv.id,
        "ref": inv.ref,
        "source": inv.source,
        "filename": inv.document.filename if inv.document else None,
        "processing_status": inv.processing_status,
        "decision": inv.decision,
        "final_decision": inv.final_decision,
        "effective_decision": inv.effective_decision,
        "review_status": inv.review_status,
        "doc_type": inv.doc_type,
        "vendor_id": inv.vendor_id,
        "vendor_name": inv.vendor.name if inv.vendor else inv.vendor_name_raw,
        "vendor_known": inv.vendor_id is not None,
        "invoice_number": inv.invoice_number,
        "invoice_date": s(inv.invoice_date),
        "currency": inv.currency,
        "total_amount": s(inv.total_amount),
        "po_number": inv.po.po_number if inv.po else None,
        "po_match_method": inv.po_match_method,
        "decision_summary": inv.decision_summary,
        "extraction_quality": inv.extraction_quality,
        "ocr_used": inv.ocr_used,
        "processing_ms": inv.processing_ms,
        "latest_run_id": inv.latest_run_id,
        "created_at": s(inv.created_at),
        "decided_at": s(inv.decided_at),
    }


def line(li) -> dict:
    return {"id": li.id, "line_no": li.line_no, "item_code": li.item_code, "description": li.description,
            "quantity": s(li.quantity), "unit_price": s(li.unit_price), "tax_rate": s(li.tax_rate), "amount": s(li.amount),
            "matched_po_line_id": li.matched_po_line_id, "match_score": li.match_score}


def po_line(pl: POLine) -> dict:
    return {"id": pl.id, "line_no": pl.line_no, "item_code": pl.item_code, "description": pl.description,
            "quantity": s(pl.quantity), "unit_price": s(pl.unit_price), "tax_rate": s(pl.tax_rate),
            "invoiced_quantity": s(pl.invoiced_quantity)}


def po_row(po: PurchaseOrder) -> dict:
    return {"id": po.id, "po_number": po.po_number, "vendor_id": po.vendor_id, "vendor_name": po.vendor.name if po.vendor else None,
            "currency": po.currency, "status": po.status, "description": po.description, "issue_date": s(po.issue_date),
            "expiry_date": s(po.expiry_date), "total_amount": s(po.total_amount), "committed_amount": s(po.committed_amount),
            "remaining_amount": s(po.remaining_amount),
            "utilisation_pct": float(round(po.committed_amount / po.total_amount * 100, 1)) if po.total_amount else 0.0}


def vendor_row(v: Vendor) -> dict:
    return {"id": v.id, "vendor_code": v.vendor_code, "name": v.name, "tax_id": v.tax_id, "status": v.status, "email": v.email,
            "address": v.address, "bank_account_masked": f"****{v.bank_account[-4:]}" if v.bank_account else None,
            "bank_ifsc": v.bank_ifsc, "payment_terms_days": v.payment_terms_days, "default_currency": v.default_currency,
            "aliases": [a.alias for a in v.aliases]}


def run_row(r: ProcessingRun) -> dict:
    return {"id": r.id, "invoice_id": r.invoice_id, "trigger": r.trigger, "status": r.status, "current_stage": r.current_stage,
            "attempt": r.attempt, "correlation_id": r.correlation_id, "error": r.error, "rule_version": r.rule_version,
            "decision": r.decision, "requested_by": r.requested_by, "created_at": s(r.created_at), "started_at": s(r.started_at),
            "finished_at": s(r.finished_at)}


def event_row(e: WorkflowEvent) -> dict:
    return {"id": e.id, "seq": e.seq, "stage": e.stage, "status": e.status, "message": e.message, "data": e.data,
            "level": e.level, "duration_ms": e.duration_ms, "created_at": s(e.created_at)}


def rule_row(r: RuleResult) -> dict:
    return {"code": r.code, "name": r.name, "stage": r.stage, "severity": r.severity, "outcome": r.outcome, "message": r.message,
            "expected": r.expected, "actual": r.actual, "discrepancy": r.discrepancy, "evidence": r.evidence}


def candidate_row(c: MatchCandidate) -> dict:
    return {"po_id": c.po_id, "po_number": c.po.po_number, "rank": c.rank, "score": c.score, "reasons": c.reasons,
            "selected": c.selected, "remaining_amount": s(c.po.remaining_amount), "total_amount": s(c.po.total_amount),
            "description": c.po.description, "currency": c.po.currency}


def review_row(t: ReviewTask) -> dict:
    inv = t.invoice
    return {"id": t.id, "invoice_id": t.invoice_id, "status": t.status, "priority": t.priority, "reasons": t.reasons,
            "assigned_to": t.assigned_to, "resolution": t.resolution, "resolution_note": t.resolution_note,
            "resolved_by": t.resolved_by, "created_at": s(t.created_at), "resolved_at": s(t.resolved_at),
            "invoice": invoice_row(inv) if inv else None}


def comm_row(c: VendorCommunication) -> dict:
    return {"id": c.id, "invoice_id": c.invoice_id, "vendor_id": c.vendor_id, "template": c.template, "to_address": c.to_address,
            "subject": c.subject, "body": c.body, "status": c.status, "requires_approval": c.requires_approval,
            "approved_by": c.approved_by, "error": c.error, "created_at": s(c.created_at), "sent_at": s(c.sent_at)}


def audit_row(a: AuditLog) -> dict:
    return {"id": a.id, "at": s(a.at), "actor": a.actor, "action": a.action, "entity_type": a.entity_type,
            "entity_id": a.entity_id, "summary": a.summary, "before": a.before, "after": a.after, "reason": a.reason,
            "correlation_id": a.correlation_id}


def email_row(e: EmailMessage, invoices: dict[int, Invoice] | None = None) -> dict:
    invoices = invoices or {}
    return {"id": e.id, "message_id": e.message_id, "channel": e.channel, "from_address": e.from_address, "from_name": e.from_name,
            "subject": e.subject, "received_at": s(e.received_at), "body_preview": e.body_preview, "is_forwarded": e.is_forwarded,
            "status": e.status, "error": e.error, "created_at": s(e.created_at),
            "attachments": [{"id": a.id, "filename": a.filename, "content_type": a.content_type, "size": a.size,
                             "status": a.status, "reason": a.reason, "invoice_id": a.invoice_id,
                             "invoice": invoice_row(invoices[a.invoice_id]) if a.invoice_id in invoices else None}
                            for a in e.attachments]}
