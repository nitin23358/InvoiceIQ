"""Invoice endpoints: ingestion (upload / REST), workspace, detail, human review actions."""
from __future__ import annotations

import io
import re
from datetime import date
from decimal import Decimal, InvalidOperation

import fitz
from fastapi import APIRouter, Depends, File, HTTPException, Query, Request, UploadFile
from fastapi.responses import Response
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..config import get_settings
from ..db import get_db
from ..engine.controls import lock_invoice, recheck
from ..engine.decision import commit_po, load_rule_set, release_po
from ..engine.rules import financial_corrections
from ..extraction.parsing import norm_invoice_number
from ..extraction.text import render_page
from ..ingestion.intake import create_invoice, enqueue_run
from ..ingestion.validation import UploadRejected
from ..models import (
    AuditLog,
    Document,
    Invoice,
    MatchCandidate,
    PaymentClaim,
    ProcessingRun,
    PurchaseOrder,
    ReviewNote,
    ReviewTask,
    RuleResult,
    Vendor,
    VendorCommunication,
    utcnow,
)
from ..money import D, q2
from ..security import can, current_user, limiter, require
from ..services import comms
from ..services.audit import audit
from ..services.storage import storage
from . import serializers as S

router = APIRouter(prefix="/api/invoices", tags=["invoices"])

# Rules whose failure can never be approved by anyone (hard financial controls)
HARD_BLOCK = {"DUP_EXACT_FILE", "DUP_BUSINESS"}
# Rules whose failure needs an authorised exception (AP manager / admin) to approve
EXCEPTION_REQUIRED = {"PO_BALANCE", "LINE_PRICE", "LINE_QTY", "LINE_MATCH", "ITEM_VALUE", "HIGH_VALUE", "VENDOR_BANK_DETAILS",
                      "PROMPT_INJECTION", "CORRECTION_CONTROL", "CONTROLS_COMPLETE", "REQ_INVOICE_NUMBER", "DUP_BUSINESS", "DUP_NEAR",
                      "VENDOR_STATUS", "VENDOR_IDENTIFIED", "PO_STATUS", "PO_EXPIRY", "PO_VENDOR", "PO_CURRENCY", "DOC_TYPE"}
EDITABLE_FIELDS = {"vendor_name_raw", "vendor_tax_id", "invoice_number", "invoice_date", "due_date", "po_number_raw", "currency",
                   "subtotal", "discount", "shipping", "tax_amount", "total_amount", "bank_account"}


def _get(db: Session, invoice_id: int) -> Invoice:
    inv = db.get(Invoice, invoice_id)
    if inv is None:
        raise HTTPException(404, "Invoice not found")
    return inv


def _locked(db: Session, invoice_id: int) -> Invoice:
    """Load an invoice for a state change. Concurrent requests (double clicks, two reviewers, the worker) wait here."""
    inv = _get(db, invoice_id)
    lock_invoice(db, inv)
    return inv


def _approval_blocker(db: Session, inv: Invoice, user, failed: dict[str, str]) -> tuple[int, str] | None:
    """Why this user can never approve this invoice in its current state (None = allowed, possibly as an exception).
    ``failed`` maps failed rule codes to their severity."""
    hard = sorted(c for c in HARD_BLOCK if failed.get(c) == "BLOCK")
    if hard:
        return 403, f"Cannot approve: hard control failed ({', '.join(hard)}). Duplicates are never payable."
    if failed.get("VENDOR_STATUS") == "BLOCK":
        return 403, "Cannot approve: vendor is BLOCKED."
    if inv.doc_type == "credit_note":
        return 403, "Cannot approve: a credit note reduces what we owe, so it must not be released for payment. Apply it to the original invoice."
    if inv.vendor_id is None:
        return 422, "Cannot approve: the vendor is not in the vendor master. Onboard the vendor first."
    if inv.total_amount is None or inv.total_amount <= 0:
        return 422, "Cannot approve: the invoice has no total greater than zero."
    if inv.po_id is None:
        return 422, "Select the purchase order before approving."
    if user.email in {c["by"] for c in financial_corrections(inv)}:
        return 403, "You changed payment-critical data on this invoice, so a different AP manager must approve it."
    run = db.get(ProcessingRun, inv.latest_run_id) if inv.latest_run_id else None
    if run is None or run.status != "COMPLETED" or run.decision is None:
        return 409, "Validation has not finished. Re-validate the invoice first."
    if any(c["at"] >= run.started_at.isoformat() for c in inv.corrections or []):
        return 409, "The data was changed after the last validation. Re-validate the invoice first."
    return None


# ----------------------------------------------------------------------------- ingestion
@router.post("/upload", status_code=202)
async def upload(request: Request, files: list[UploadFile] = File(...), user=Depends(require("upload")), db: Session = Depends(get_db)):
    """Upload one or more invoice files (PDF / PNG / JPEG). Each accepted file is queued for processing."""
    limiter.check(f"upload:{user.id}", get_settings().upload_rate_per_minute)
    if len(files) > 25:
        raise HTTPException(400, "At most 25 files per request")
    results = []
    max_bytes = get_settings().max_upload_mb * 1024 * 1024
    for f in files:
        data = await f.read(max_bytes + 1)
        try:
            inv, run = create_invoice(db, f.filename or "upload", data, "API" if request.headers.get("x-client") == "api" else "UPLOAD",
                                      user.email)
            db.commit()
            results.append({"filename": f.filename, "accepted": True, "invoice_id": inv.id, "run_id": run.id,
                            "status_url": f"/api/invoices/{inv.id}", "stream_url": f"/api/runs/{run.id}/stream"})
        except UploadRejected as exc:
            db.rollback()
            audit(db, user.email, "UPLOAD_REJECTED", "upload", None, f"{f.filename}: {exc.message}")
            db.commit()
            results.append({"filename": f.filename, "accepted": False, "error_code": exc.code, "error": exc.message})
    return {"results": results}


# ----------------------------------------------------------------------------- workspace
SORTS = {"created_at": Invoice.created_at, "total_amount": Invoice.total_amount, "invoice_date": Invoice.invoice_date,
         "vendor": Invoice.vendor_name_raw, "decision": Invoice.decision}


@router.get("")
def list_invoices(search: str | None = None, decision: str | None = None, status: str | None = None, source: str | None = None,
                  vendor_id: int | None = None, po_id: int | None = None, page: int = Query(1, ge=1),
                  page_size: int = Query(25, ge=1, le=200), sort: str = "created_at", order: str = "desc",
                  user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(Invoice).options(selectinload(Invoice.document), selectinload(Invoice.vendor), selectinload(Invoice.po))
    if search:
        like = f"%{search.strip()}%"
        q = q.outerjoin(Vendor, Vendor.id == Invoice.vendor_id).where(or_(
            Invoice.invoice_number.ilike(like), Invoice.vendor_name_raw.ilike(like), Vendor.name.ilike(like),
            Invoice.po_number_raw.ilike(like)))
    if decision:
        if decision == "FAILED":
            q = q.where(Invoice.processing_status == "FAILED")
        else:
            q = q.where(func.coalesce(Invoice.final_decision, Invoice.decision) == decision)
    if status:
        q = q.where(Invoice.processing_status == status)
    if source:
        q = q.where(Invoice.source == source)
    if vendor_id:
        q = q.where(Invoice.vendor_id == vendor_id)
    if po_id:
        q = q.where(Invoice.po_id == po_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    col = SORTS.get(sort, Invoice.created_at)
    q = q.order_by(col.desc() if order == "desc" else col.asc(), Invoice.id.desc())
    items = db.scalars(q.offset((page - 1) * page_size).limit(page_size)).all()
    return {"items": [S.invoice_row(i) for i in items], "total": total, "page": page, "page_size": page_size}


@router.get("/{invoice_id}")
def get_invoice(invoice_id: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    runs = db.scalars(select(ProcessingRun).where(ProcessingRun.invoice_id == inv.id).order_by(ProcessingRun.id.desc())).all()
    rules = db.scalars(select(RuleResult).where(RuleResult.invoice_id == inv.id, RuleResult.run_id == inv.latest_run_id)
                       .order_by(RuleResult.id)).all()
    if not rules:  # latest run may still be running; show the last completed run's results
        last = next((r for r in runs if r.status == "COMPLETED"), None)
        if last:
            rules = db.scalars(select(RuleResult).where(RuleResult.run_id == last.id).order_by(RuleResult.id)).all()
    cands = db.scalars(select(MatchCandidate).where(MatchCandidate.invoice_id == inv.id).order_by(MatchCandidate.rank)).all()
    task = db.scalars(select(ReviewTask).where(ReviewTask.invoice_id == inv.id).order_by(ReviewTask.id.desc())).first()
    notes = db.scalars(select(ReviewNote).where(ReviewNote.invoice_id == inv.id).order_by(ReviewNote.id)).all()
    comms_ = db.scalars(select(VendorCommunication).where(VendorCommunication.invoice_id == inv.id)
                        .order_by(VendorCommunication.id)).all()
    audit_ = db.scalars(select(AuditLog).where(AuditLog.entity_type == "invoice", AuditLog.entity_id == str(inv.id))
                        .order_by(AuditLog.id)).all()
    related = []
    if inv.duplicate_of_id:
        d = db.get(Invoice, inv.duplicate_of_id)
        related.append({"relation": "duplicate_of", **S.invoice_row(d)})
    for d in db.scalars(select(Invoice).where(Invoice.duplicate_of_id == inv.id)).all():
        related.append({"relation": "duplicated_by", **S.invoice_row(d)})
    ext = dict(inv.extracted or {})
    ext.pop("text", None)
    po = inv.po
    rule_version, cfg = load_rule_set(db)
    failed = [r for r in rules if r.outcome == "FAIL"]
    blocker = _approval_blocker(db, inv, user, {r.code: r.severity for r in failed})
    return {
        **S.invoice_row(inv),
        "due_date": S.s(inv.due_date), "vendor_tax_id": inv.vendor_tax_id, "vendor_name_raw": inv.vendor_name_raw,
        "vendor_match_method": inv.vendor_match_method, "po_number_raw": inv.po_number_raw, "subtotal": S.s(inv.subtotal),
        "discount": S.s(inv.discount), "shipping": S.s(inv.shipping), "tax_amount": S.s(inv.tax_amount),
        "payment_terms": inv.payment_terms, "bank_account": inv.bank_account, "bank_ifsc": inv.bank_ifsc,
        "extraction_method": inv.extraction_method, "ocr_confidence": inv.ocr_confidence, "llm_cost_usd": inv.llm_cost_usd,
        "next_action": inv.next_action, "rule_version": inv.rule_version, "decision_detail": inv.decision_detail,
        "corrections": inv.corrections or [], "extracted": ext,
        "document": {"id": inv.document.id, "filename": inv.document.filename, "mime_type": inv.document.mime_type,
                     "size": inv.document.size, "page_count": inv.document.page_count, "sha256": inv.document.sha256},
        "lines": [S.line(li) for li in inv.lines],
        "vendor": S.vendor_row(inv.vendor) if inv.vendor else None,
        "po": {**S.po_row(po), "lines": [S.po_line(pl) for pl in po.lines]} if po else None,
        "rules": [S.rule_row(r) for r in rules],
        "candidates": [S.candidate_row(c) for c in cands],
        "runs": [S.run_row(r) for r in runs],
        "review_task": S.review_row(task) if task else None,
        "notes": [{"author": n.author, "note": n.note, "created_at": S.s(n.created_at)} for n in notes],
        "communications": [S.comm_row(c) for c in comms_],
        "audit": [S.audit_row(a) for a in audit_],
        "related": related,
        "permissions": {
            "can_review": can(user, "review"), "can_approve": can(user, "approve"),
            "can_approve_exception": can(user, "approve_exception"),
            "approval_blocked_reason": blocker[1] if blocker else None,
            "hard_blocked": sorted({r.code for r in failed if r.code in HARD_BLOCK and r.severity == "BLOCK"}),
            "exception_required": sorted({r.code for r in failed if r.code in EXCEPTION_REQUIRED}),
        },
        "current_rule_version": rule_version,
    }


@router.get("/{invoice_id}/document")
def get_document(invoice_id: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    doc = inv.document
    data = storage().get(doc.storage_key)
    return Response(data, media_type=doc.mime_type, headers={
        "Content-Disposition": f'inline; filename="{re.sub(r"[^A-Za-z0-9 ._()-]", "_", doc.filename)}"',
        "Cache-Control": "private, max-age=300", "X-Content-Type-Options": "nosniff"})


@router.get("/{invoice_id}/pages/{page}.png")
def get_page_image(invoice_id: int, page: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    doc = inv.document
    data = storage().get(doc.storage_key)
    if doc.mime_type != "application/pdf":
        if page != 1:
            raise HTTPException(404, "Page not found")
        from PIL import Image

        out = io.BytesIO()
        try:
            img = Image.open(io.BytesIO(data))
            img.thumbnail((1400, 1400))
            img.convert("RGB").save(out, "PNG")
        except Exception as exc:
            raise HTTPException(422, "Image cannot be rendered") from exc
        return Response(out.getvalue(), media_type="image/png", headers={"Cache-Control": "private, max-age=300"})
    try:
        pdf = fitz.open(stream=data, filetype="pdf")
        if pdf.needs_pass or page < 1 or page > pdf.page_count:
            raise HTTPException(404, "Page not available")
        png = render_page(pdf[page - 1], 110).tobytes("png")
    except HTTPException:
        raise
    except Exception:
        raise HTTPException(422, "Page cannot be rendered")
    return Response(png, media_type="image/png", headers={"Cache-Control": "private, max-age=300"})


# ----------------------------------------------------------------------------- processing actions
@router.post("/{invoice_id}/reprocess", status_code=202)
def reprocess(invoice_id: int, user=Depends(require("review")), db: Session = Depends(get_db)):
    """Full re-processing from the original document (e.g. after a technical failure). On an invoice that a person
    already rejected or reversed this re-opens the case, which only an AP manager may do."""
    inv = _locked(db, invoice_id)
    if inv.processing_status in ("QUEUED", "PROCESSING"):
        raise HTTPException(409, "Invoice is already being processed")
    if inv.effective_decision == "APPROVED":
        raise HTTPException(409, "Approved invoices cannot be re-processed")
    reopened = inv.final_decision is not None
    if reopened and not can(user, "approve_exception"):
        raise HTTPException(403, "Only an AP manager can re-open an invoice that already has a final decision")
    before = {"decision": inv.decision, "final_decision": inv.final_decision}
    inv.decision = inv.final_decision = inv.duplicate_of_id = None
    run = enqueue_run(db, inv, "RETRY", user.email)
    audit(db, user.email, "INVOICE_REOPENED" if reopened else "REPROCESS_REQUESTED", "invoice", inv.id,
          "Re-opened and processed again from the document" if reopened else "Full re-processing requested",
          before=before, correlation_id=run.correlation_id)
    db.commit()
    return {"run_id": run.id}


@router.post("/{invoice_id}/revalidate", status_code=202)
def revalidate(invoice_id: int, user=Depends(require("review")), db: Session = Depends(get_db)):
    """Re-run the business rules on the stored (possibly corrected) data."""
    inv = _locked(db, invoice_id)
    if inv.processing_status != "DECIDED":
        raise HTTPException(409, "Only decided invoices can be re-validated")
    if inv.effective_decision == "APPROVED" or inv.final_decision:
        raise HTTPException(409, "Invoice already has a final decision")
    run = enqueue_run(db, inv, "RERUN", user.email)
    audit(db, user.email, "REVALIDATE_REQUESTED", "invoice", inv.id, "Re-validation requested", correlation_id=run.correlation_id)
    db.commit()
    return {"run_id": run.id}


class FieldCorrection(BaseModel):
    changes: dict[str, str | None]
    reason: str = Field(min_length=3, max_length=1000)


def _coerce(field: str, value: str | None):
    if value in (None, ""):
        return None
    if field in ("invoice_date", "due_date"):
        try:
            return date.fromisoformat(value)
        except ValueError as exc:
            raise HTTPException(422, f"{field} must be a valid date (YYYY-MM-DD)") from exc
    if field in ("subtotal", "discount", "shipping", "tax_amount", "total_amount"):
        try:
            amount = Decimal(value.replace(",", ""))
        except InvalidOperation as exc:
            raise HTTPException(422, f"Invalid amount for {field}") from exc
        if not amount.is_finite() or not 0 <= amount < Decimal("1e13"):
            raise HTTPException(422, f"{field} must be zero or a positive amount")
        return q2(amount)
    if field == "currency":
        if not re.fullmatch(r"[A-Za-z]{3}", value.strip()):
            raise HTTPException(422, "Currency must be a 3-letter ISO code")
        return value.strip().upper()
    value = value.strip()
    limit = {"bank_account": 40, "vendor_tax_id": 30, "invoice_number": 80, "po_number_raw": 80}.get(field, 200)
    if len(value) > limit:
        raise HTTPException(422, f"{field} is too long (max {limit} characters)")
    return value


@router.patch("/{invoice_id}/fields")
def correct_fields(invoice_id: int, body: FieldCorrection, user=Depends(require("review")), db: Session = Depends(get_db)):
    """Correct extraction errors. Every change keeps the original value, the reviewer and the reason."""
    inv = _locked(db, invoice_id)
    if inv.processing_status != "DECIDED":
        raise HTTPException(409, "Data can be corrected once processing has finished")
    if inv.final_decision or inv.effective_decision == "APPROVED":
        raise HTTPException(409, "Invoice already has a final decision; corrections are locked")
    bad = set(body.changes) - EDITABLE_FIELDS
    if bad:
        raise HTTPException(422, f"Fields not editable: {', '.join(sorted(bad))}")
    history = list(inv.corrections or [])
    before, after = {}, {}
    for f, raw in body.changes.items():
        new = _coerce(f, raw)
        old = getattr(inv, f)
        if old == new:
            continue
        before[f], after[f] = S.s(old), S.s(new)
        setattr(inv, f, new)
        history.append({"field": f, "from": S.s(old), "to": S.s(new), "by": user.email, "at": utcnow().isoformat(),
                        "reason": body.reason})
        ext = dict(inv.extracted or {})
        fields = dict(ext.get("fields") or {})
        key = {"vendor_name_raw": "vendor_name", "po_number_raw": "po_number"}.get(f, f)
        prev = fields.get(key) or {}
        fields[key] = {**prev, "value": S.s(new), "method": "manual", "score": 1.0, "confidence": "HIGH",
                       "note": f"Corrected by {user.email}: {body.reason}"}
        ext["fields"] = fields
        inv.extracted = ext
    if "invoice_number" in after:
        inv.invoice_number_norm = norm_invoice_number(inv.invoice_number) or None
    if not after:
        return {"changed": 0}
    inv.corrections = history
    audit(db, user.email, "FIELDS_CORRECTED", "invoice", inv.id, f"Corrected {', '.join(after)}", before=before, after=after,
          reason=body.reason)
    db.commit()
    return {"changed": len(after), "corrections": history}


class SelectPO(BaseModel):
    po_id: int
    reason: str = Field(min_length=3, max_length=1000)


@router.post("/{invoice_id}/select-po", status_code=202)
def select_po(invoice_id: int, body: SelectPO, user=Depends(require("review")), db: Session = Depends(get_db)):
    """Reviewer selects the PO (e.g. for an ambiguous match); validation re-runs against it."""
    inv = _locked(db, invoice_id)
    if inv.processing_status != "DECIDED":
        raise HTTPException(409, "Wait until processing has finished")
    if inv.final_decision or inv.effective_decision == "APPROVED":
        raise HTTPException(409, "Invoice already has a final decision")
    po = db.get(PurchaseOrder, body.po_id)
    if po is None:
        raise HTTPException(404, "PO not found")
    old = inv.po_number_raw
    inv.po_number_raw = po.po_number
    inv.corrections = list(inv.corrections or []) + [{"field": "po_number_raw", "from": old, "to": po.po_number, "by": user.email,
                                                      "at": utcnow().isoformat(), "reason": body.reason, "kind": "PO_SELECTED"}]
    run = enqueue_run(db, inv, "RERUN", user.email)
    audit(db, user.email, "PO_SELECTED", "invoice", inv.id, f"PO {po.po_number} selected by reviewer",
          before={"po_number_raw": old}, after={"po_number_raw": po.po_number}, reason=body.reason, correlation_id=run.correlation_id)
    db.commit()
    return {"run_id": run.id}


class ManualDecision(BaseModel):
    decision: str = Field(pattern="^(APPROVED|REJECTED)$")
    reason: str = Field(min_length=5, max_length=2000)
    exception: bool = False  # explicit authorised exception for control failures


@router.post("/{invoice_id}/decision")
def manual_decision(invoice_id: int, body: ManualDecision, user=Depends(require("approve")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    lock_invoice(db, inv, with_vendor=body.decision == "APPROVED")
    if inv.processing_status != "DECIDED":
        raise HTTPException(409, "Invoice has not finished processing")
    if inv.final_decision:
        raise HTTPException(409, f"Invoice already has a final decision ({inv.final_decision})")
    if inv.decision == "APPROVED":
        raise HTTPException(409, "Invoice was approved automatically")
    failed = db.scalars(select(RuleResult).where(RuleResult.invoice_id == inv.id, RuleResult.run_id == inv.latest_run_id,
                                                 RuleResult.outcome == "FAIL")).all()
    codes = {r.code: r.severity for r in failed}
    before = {"decision": inv.decision, "final_decision": inv.final_decision}
    version, cfg = load_rule_set(db)
    exception_used = []
    if body.decision == "APPROVED":
        blocker = _approval_blocker(db, inv, user, codes)
        if blocker:
            raise HTTPException(*blocker)
        # The reviewer decides on what the last validation showed. If other invoices, the PO or the vendor have
        # changed since then, they must look at the new facts first.
        changed = [o for o in recheck(db, inv, cfg, date.today()) if o.failed and codes.get(o.code) != o.severity]
        if changed:
            raise HTTPException(409, f"The situation changed since the last validation: {changed[0].message} Re-validate the invoice.")
        if inv.invoice_number_norm and (other := db.scalar(select(PaymentClaim.invoice_id).where(
                PaymentClaim.vendor_id == inv.vendor_id, PaymentClaim.invoice_number_norm == inv.invoice_number_norm))):
            raise HTTPException(409, f"Invoice number {inv.invoice_number} is already approved for this vendor as IQ-{other:06d}. "
                                     "If this invoice replaces it, reverse that approval first.")
        needs = set(codes) & EXCEPTION_REQUIRED
        if needs:
            if not can(user, "approve_exception"):
                raise HTTPException(403, f"Approval requires an authorised exception by an AP manager ({', '.join(sorted(needs))}).")
            if not body.exception:
                raise HTTPException(422, f"Confirm this as an authorised exception to approve despite: {', '.join(sorted(needs))}.")
            exception_used = sorted(needs)
        ok, msg = commit_po(db, inv, cfg, actor=user.email, override=bool(exception_used and "PO_BALANCE" in exception_used))
        if not ok:
            raise HTTPException(409, msg + ". Re-validate the invoice.")
    inv.final_decision = body.decision
    inv.decided_at = utcnow()
    inv.decision_summary = (f"{'Approved' if body.decision == 'APPROVED' else 'Rejected'} by {user.name} after review"
                            + (f" (authorised exception for {', '.join(exception_used)})" if exception_used else "")
                            + f": {body.reason}. Original system decision: {inv.decision}.")
    inv.next_action = "Release for payment on the due date." if body.decision == "APPROVED" else "No payment."
    inv.review_status = "RESOLVED"
    task = db.scalars(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status == "OPEN")).first()
    if task:
        task.status, task.resolution, task.resolution_note = "RESOLVED", body.decision, body.reason
        task.resolved_by, task.resolved_at = user.email, utcnow()
    audit(db, user.email, "AUTHORISED_EXCEPTION" if exception_used else f"MANUAL_{body.decision}", "invoice", inv.id,
          inv.decision_summary, before=before, after={"final_decision": body.decision, "exception_for": exception_used},
          reason=body.reason)
    db.commit()
    return S.invoice_row(inv)


class NoteIn(BaseModel):
    note: str = Field(min_length=1, max_length=4000)


@router.post("/{invoice_id}/notes")
def add_note(invoice_id: int, body: NoteIn, user=Depends(require("review")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    db.add(ReviewNote(invoice_id=inv.id, author=user.email, note=body.note))
    audit(db, user.email, "NOTE_ADDED", "invoice", inv.id, body.note[:200])
    db.commit()
    return {"ok": True}


class ClarificationIn(BaseModel):
    message: str = Field(min_length=5, max_length=4000)


@router.post("/{invoice_id}/clarification")
def request_clarification(invoice_id: int, body: ClarificationIn, user=Depends(require("review")), db: Session = Depends(get_db)):
    inv = _get(db, invoice_id)
    to = inv.vendor.email if inv.vendor else None
    c = comms.draft(db, "AMOUNT_DISCREPANCY", inv, to, {"issues": body.message}, vendor=inv.vendor)
    audit(db, user.email, "CLARIFICATION_DRAFTED", "invoice", inv.id, body.message[:200])
    db.commit()
    return S.comm_row(c)


@router.post("/{invoice_id}/reverse")
def reverse_approval(invoice_id: int, body: NoteIn, user=Depends(require("approve_exception")), db: Session = Depends(get_db)):
    """Reverse an approval (before payment): releases the PO commitment. Audited."""
    inv = _locked(db, invoice_id)
    if inv.effective_decision != "APPROVED":
        raise HTTPException(409, "Only approved invoices can be reversed")
    released = release_po(db, inv, user.email)
    before = {"decision": inv.decision, "final_decision": inv.final_decision}
    inv.final_decision = "REJECTED"
    inv.decision_summary = f"Approval reversed by {user.name}: {body.note}"
    inv.next_action = "No payment."
    audit(db, user.email, "APPROVAL_REVERSED", "invoice", inv.id, inv.decision_summary, before=before,
          after={"final_decision": "REJECTED", "po_released": released}, reason=body.note)
    db.commit()
    return S.invoice_row(inv)


__all__ = ["router", "Document", "D"]
