"""Single intake path used by every channel (upload, REST API, email)."""
from __future__ import annotations

import uuid

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from ..config import get_settings
from ..models import Document, Invoice, Job, ProcessingRun, WorkflowEvent, utcnow
from ..services.audit import audit
from ..services.storage import storage
from .validation import precheck


def new_correlation_id() -> str:
    return uuid.uuid4().hex[:12]


def _safe_name(name: str) -> str:
    name = (name or "document").replace("\\", "/").split("/")[-1]
    return "".join(ch for ch in name if ch.isprintable())[:200] or "document"


def emit(db: Session, run: ProcessingRun, stage: str, status: str, message: str, data: dict | None = None,
         level: str = "info", duration_ms: int | None = None) -> WorkflowEvent:
    seq = (db.scalar(select(func.max(WorkflowEvent.seq)).where(WorkflowEvent.run_id == run.id)) or 0) + 1
    ev = WorkflowEvent(run_id=run.id, seq=seq, stage=stage, status=status, message=message, data=data, level=level,
                       duration_ms=duration_ms)
    db.add(ev)
    db.flush()
    return ev


def enqueue_run(db: Session, invoice: Invoice, trigger: str, requested_by: str | None = None) -> ProcessingRun:
    run = ProcessingRun(invoice_id=invoice.id, trigger=trigger, status="QUEUED", correlation_id=new_correlation_id(),
                        requested_by=requested_by)
    db.add(run)
    db.flush()
    invoice.latest_run_id = run.id
    invoice.processing_status = "QUEUED"  # also for re-validation: no decision may be taken until the new run has finished
    db.add(Job(run_id=run.id, max_attempts=get_settings().job_max_attempts))
    emit(db, run, "QUEUED", "COMPLETED", f"Queued for processing ({trigger.lower()})")
    return run


def create_invoice(db: Session, filename: str, data: bytes, source: str, actor: str,
                   email_id: int | None = None, mime: str | None = None) -> tuple[Invoice, ProcessingRun]:
    """Store the document, create the invoice record and enqueue processing.
    Raises UploadRejected for files that are not acceptable at all."""
    mime = mime or precheck(filename, data)
    key, sha = storage().put(data, mime)
    doc = Document(sha256=sha, filename=_safe_name(filename), mime_type=mime, size=len(data), storage_key=key,
                   source=source, email_id=email_id, uploaded_by=actor)
    db.add(doc)
    db.flush()
    inv = Invoice(document_id=doc.id, source=source, email_id=email_id, processing_status="QUEUED", created_at=utcnow())
    db.add(inv)
    db.flush()
    run = ProcessingRun(invoice_id=inv.id, trigger="INITIAL", status="QUEUED", correlation_id=new_correlation_id(),
                        requested_by=actor)
    db.add(run)
    db.flush()
    inv.latest_run_id = run.id
    emit(db, run, "RECEIVED", "COMPLETED", f"Received '{doc.filename}' via {source.lower()}",
         {"filename": doc.filename, "size_bytes": len(data), "mime_type": mime, "sha256": sha, "channel": source})
    db.add(Job(run_id=run.id, max_attempts=get_settings().job_max_attempts))
    emit(db, run, "QUEUED", "COMPLETED", "Queued for processing")
    audit(db, actor, "INVOICE_RECEIVED", "invoice", inv.id, f"{doc.filename} received via {source}",
          after={"document_id": doc.id, "sha256": sha}, correlation_id=run.correlation_id)
    return inv, run
