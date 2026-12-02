"""Operational endpoints: dashboard/analytics, review queue, email inbox, communications,
audit trail, settings (rule versions, integrations), demo tooling and health."""
from __future__ import annotations

import json
import math
import re
from collections import Counter, defaultdict
from datetime import timedelta
from decimal import Decimal

from fastapi import APIRouter, Depends, File, HTTPException, Query, UploadFile
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, text, update
from sqlalchemy.orm import Session, selectinload

from ..bootstrap import reset_demo
from ..config import REPO_DIR, get_settings
from ..db import get_db
from ..engine.catalog import DEFAULT_CONFIG, PROTECTED_CONTROLS, RULES, STAGES, merged_config
from ..engine.decision import load_rule_set
from ..extraction.llm import llm_configured
from ..ingestion.email_ingest import ingest_email_bytes, poller
from ..ingestion.intake import create_invoice
from ..ingestion.validation import UploadRejected
from ..models import (
    AuditLog,
    EmailMessage,
    Invoice,
    Job,
    ProcessingRun,
    ReviewTask,
    RuleResult,
    RuleSet,
    VendorCommunication,
    WorkflowEvent,
    utcnow,
)
from ..money import q2
from ..security import require
from ..services import comms
from ..services.audit import audit
from . import serializers as S

router = APIRouter(prefix="/api", tags=["operations"])

# Documented assumption for the time-saved ESTIMATE (not a measurement).
MANUAL_MINUTES_PER_INVOICE = 12
REVIEW_MINUTES_SAVED = 6


# ----------------------------------------------------------------------------- dashboard / analytics
def _latest_failed_codes(db: Session) -> dict[int, set[str]]:
    rows = db.execute(select(RuleResult.invoice_id, RuleResult.code).join(Invoice, Invoice.id == RuleResult.invoice_id)
                      .where(RuleResult.run_id == Invoice.latest_run_id, RuleResult.outcome == "FAIL")).all()
    out: dict[int, set[str]] = defaultdict(set)
    for iid, code in rows:
        out[iid].add(code)
    return out


@router.get("/dashboard")
def dashboard(user=Depends(require("read")), db: Session = Depends(get_db)):
    invs = db.scalars(select(Invoice).options(selectinload(Invoice.vendor), selectinload(Invoice.document),
                                              selectinload(Invoice.po))).all()
    decided = [i for i in invs if i.processing_status == "DECIDED"]
    failed_codes = _latest_failed_codes(db)
    eff = Counter(i.effective_decision for i in decided)
    sys_dec = Counter(i.decision for i in decided)
    tech_fail = [i for i in invs if i.processing_status == "FAILED"]
    doc_errors = sum(1 for i in tech_fail if (i.decision_detail or {}).get("category") == "INVALID_DOCUMENT")
    in_flight = sum(1 for i in invs if i.processing_status in ("QUEUED", "PROCESSING"))
    dups = [i for i in decided if failed_codes.get(i.id, set()) & {"DUP_BUSINESS", "DUP_EXACT_FILE", "DUP_NEAR"}]
    dup_blocked_value: dict[str, Decimal] = defaultdict(Decimal)
    for i in dups:
        if failed_codes[i.id] & {"DUP_BUSINESS", "DUP_EXACT_FILE"} and i.total_amount and i.effective_decision == "REJECTED":
            dup_blocked_value[i.currency or "INR"] += i.total_amount
    value: dict[str, Decimal] = defaultdict(Decimal)
    approved_value: dict[str, Decimal] = defaultdict(Decimal)
    for i in decided:
        if i.total_amount is not None and i.doc_type == "invoice":
            value[i.currency or "INR"] += i.total_amount
            if i.effective_decision == "APPROVED":
                approved_value[i.currency or "INR"] += i.total_amount
    ms = [i.processing_ms for i in decided if i.processing_ms]
    ms_native = [i.processing_ms for i in decided if i.processing_ms and not i.ocr_used]
    ms_ocr = [i.processing_ms for i in decided if i.processing_ms and i.ocr_used]
    avg = lambda xs: int(sum(xs) / len(xs)) if xs else None  # noqa: E731
    # failure reasons across latest runs
    reasons = Counter(c for codes in failed_codes.values() for c in codes)
    top_reasons = [{"code": c, "name": RULES[c][0] if c in RULES else c, "count": n} for c, n in reasons.most_common(8)]
    # per-day decisions (last 14 days)
    today = utcnow().date()
    days = [(today - timedelta(days=d)) for d in range(13, -1, -1)]
    by_day = {d.isoformat(): {"date": d.isoformat(), "APPROVED": 0, "REVIEW_REQUIRED": 0, "REJECTED": 0, "FAILED": 0} for d in days}
    for i in invs:
        k = i.created_at.date().isoformat()
        if k in by_day:
            key = "FAILED" if i.processing_status == "FAILED" else i.effective_decision
            if key in by_day[k]:
                by_day[k][key] += 1
    # sources
    sources = Counter(i.source for i in invs)
    open_reviews = db.scalars(select(ReviewTask).where(ReviewTask.status == "OPEN")).all()
    oldest = min((t.created_at for t in open_reviews), default=None)
    # vendors
    vend = defaultdict(lambda: {"invoices": 0, "approved": 0, "review": 0, "rejected": 0})
    for i in decided:
        name = i.vendor.name if i.vendor else (i.vendor_name_raw or "Unknown")
        v = vend[name]
        v["invoices"] += 1
        v[{"APPROVED": "approved", "REVIEW_REQUIRED": "review", "REJECTED": "rejected"}[i.effective_decision]] += 1
    # straight-through = approved by the system with no human correction, PO selection or later reversal
    auto_n = sum(1 for i in decided if i.decision == "APPROVED" and not i.final_decision
                 and not [c for c in i.corrections or [] if not c.get("superseded")])
    review_n = sys_dec.get("REVIEW_REQUIRED", 0)
    est_hours = (auto_n * MANUAL_MINUTES_PER_INVOICE + review_n * REVIEW_MINUTES_SAVED) / 60
    recent = db.scalars(select(Invoice).options(selectinload(Invoice.vendor), selectinload(Invoice.document), selectinload(Invoice.po))
                        .order_by(Invoice.id.desc()).limit(10)).all()
    return {
        "kpis": {
            "total_received": len(invs),
            "decided": len(decided),
            "in_flight": in_flight,
            "approved": eff.get("APPROVED", 0),
            "auto_approved": auto_n,
            "review_required": eff.get("REVIEW_REQUIRED", 0),
            "rejected": eff.get("REJECTED", 0),
            "failed": len(tech_fail),
            "failed_invalid_document": doc_errors,
            "failed_technical": len(tech_fail) - doc_errors,
            "duplicates_detected": len(dups),
            "duplicate_value_blocked": {k: str(q2(v)) for k, v in dup_blocked_value.items()},
            "value_processed": {k: str(q2(v)) for k, v in value.items()},
            "value_approved": {k: str(q2(v)) for k, v in approved_value.items()},
            "avg_processing_ms": avg(ms),
            "avg_processing_ms_native": avg(ms_native),
            "avg_processing_ms_ocr": avg(ms_ocr),
            "auto_approval_rate": round(auto_n / len(decided) * 100, 1) if decided else None,
            "open_reviews": len(open_reviews),
            "oldest_open_review": S.s(oldest),
            "llm_cost_usd": round(sum(i.llm_cost_usd or 0 for i in invs), 4),
        },
        "time_saved_estimate": {
            "hours": round(est_hours, 1),
            "basis": "ESTIMATE, not a measurement",
            "assumptions": f"{MANUAL_MINUTES_PER_INVOICE} min manual handling per invoice avoided for auto-approved invoices; "
                           f"{REVIEW_MINUTES_SAVED} min saved per review case because discrepancies are pre-computed.",
        },
        "decisions_by_day": list(by_day.values()),
        "top_failure_reasons": top_reasons,
        "sources": dict(sources),
        "vendors": sorted(({"vendor": k, **v} for k, v in vend.items()), key=lambda x: -x["invoices"])[:10],
        "recent": [S.invoice_row(i) for i in recent],
    }


# ----------------------------------------------------------------------------- review queue
@router.get("/reviews")
def review_queue(status: str = "OPEN", user=Depends(require("read")), db: Session = Depends(get_db)):
    tasks = db.scalars(select(ReviewTask).options(selectinload(ReviewTask.invoice)).where(ReviewTask.status == status)
                       .order_by(ReviewTask.priority, ReviewTask.created_at)).all()
    return [S.review_row(t) for t in tasks]


# ----------------------------------------------------------------------------- email inbox
@router.get("/emails")
def list_emails(user=Depends(require("read")), db: Session = Depends(get_db)):
    emails = db.scalars(select(EmailMessage).options(selectinload(EmailMessage.attachments))
                        .order_by(EmailMessage.received_at.desc(), EmailMessage.id.desc()).limit(200)).all()
    ids = [a.invoice_id for e in emails for a in e.attachments if a.invoice_id]
    invs = {i.id: i for i in db.scalars(select(Invoice).where(Invoice.id.in_(ids))).all()} if ids else {}
    return [S.email_row(e, invs) for e in emails]


@router.get("/emails/status")
def email_status(user=Depends(require("read"))):
    s = get_settings()
    return {"imap_configured": s.imap_configured, "imap_enabled": s.imap_enabled, "imap_host": s.imap_host,
            "imap_user": s.imap_user, "imap_folder": s.imap_folder, "poll_seconds": s.imap_poll_seconds,
            "last_poll": poller.last_poll, "outbound_mode": s.email_mode, "smtp_configured": s.smtp_configured}


@router.post("/emails/ingest-eml")
async def ingest_eml(files: list[UploadFile] = File(...), user=Depends(require("upload")), db: Session = Depends(get_db)):
    """Ingest raw RFC 822 messages (.eml). Uses exactly the same code path as the IMAP poller."""
    out = []
    for f in files[:20]:
        raw = await f.read(25 * 1024 * 1024)
        out.append({"filename": f.filename, **ingest_email_bytes(db, raw, channel="EML_UPLOAD", actor=user.email)})
    return out


@router.post("/emails/poll")
def poll_now(user=Depends(require("upload"))):
    return poller.poll_once()


# ----------------------------------------------------------------------------- communications
@router.get("/communications")
def list_comms(status: str | None = None, user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(VendorCommunication).order_by(VendorCommunication.id.desc()).limit(300)
    if status:
        q = q.where(VendorCommunication.status == status)
    return [S.comm_row(c) for c in db.scalars(q).all()]


class CommEdit(BaseModel):
    subject: str | None = Field(default=None, max_length=300)
    body: str | None = Field(default=None, max_length=10000)


@router.patch("/communications/{comm_id}")
def edit_comm(comm_id: int, body: CommEdit, user=Depends(require("review")), db: Session = Depends(get_db)):
    c = db.get(VendorCommunication, comm_id)
    if c is None or c.status != "PENDING_APPROVAL":
        raise HTTPException(409, "Only drafts awaiting approval can be edited")
    before = {"subject": c.subject, "body": c.body}
    c.subject = body.subject or c.subject
    c.body = body.body or c.body
    audit(db, user.email, "COMMUNICATION_EDITED", "communication", c.id, c.subject, before=before,
          after={"subject": c.subject, "body": c.body})
    db.commit()
    return S.comm_row(c)


@router.post("/communications/{comm_id}/approve")
def approve_comm(comm_id: int, user=Depends(require("send_comms")), db: Session = Depends(get_db)):
    c = db.get(VendorCommunication, comm_id)
    # conditional update: a double click can never send the message twice
    claimed = c is not None and db.execute(update(VendorCommunication).where(
        VendorCommunication.id == comm_id, VendorCommunication.status == "PENDING_APPROVAL").values(status="APPROVED")).rowcount == 1
    if not claimed:
        raise HTTPException(409, "Communication is not awaiting approval")
    c.approved_by = user.email
    comms.send(db, c, actor=user.email)
    db.commit()
    return S.comm_row(c)


@router.post("/communications/{comm_id}/discard")
def discard_comm(comm_id: int, user=Depends(require("review")), db: Session = Depends(get_db)):
    c = db.get(VendorCommunication, comm_id)
    if c is None or c.status != "PENDING_APPROVAL":
        raise HTTPException(409, "Communication is not awaiting approval")
    c.status = "DISCARDED"
    audit(db, user.email, "COMMUNICATION_DISCARDED", "communication", c.id, c.subject)
    db.commit()
    return S.comm_row(c)


# ----------------------------------------------------------------------------- audit
@router.get("/audit")
def audit_trail(search: str | None = None, action: str | None = None, entity_type: str | None = None, entity_id: str | None = None,
                page: int = Query(1, ge=1), page_size: int = Query(50, ge=1, le=200),
                user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(AuditLog)
    if search:
        like = f"%{search}%"
        q = q.where(or_(AuditLog.summary.ilike(like), AuditLog.actor.ilike(like), AuditLog.reason.ilike(like),
                        AuditLog.correlation_id == search))
    if action:
        q = q.where(AuditLog.action == action)
    if entity_type:
        q = q.where(AuditLog.entity_type == entity_type)
    if entity_id:
        q = q.where(AuditLog.entity_id == entity_id)
    total = db.scalar(select(func.count()).select_from(q.subquery()))
    rows = db.scalars(q.order_by(AuditLog.id.desc()).offset((page - 1) * page_size).limit(page_size)).all()
    actions = [a for (a,) in db.execute(select(AuditLog.action).distinct().order_by(AuditLog.action)).all()]
    return {"items": [S.audit_row(a) for a in rows], "total": total, "page": page, "page_size": page_size, "actions": actions}


# ----------------------------------------------------------------------------- settings
@router.get("/settings/rules")
def get_rules(user=Depends(require("read")), db: Session = Depends(get_db)):
    version, cfg = load_rule_set(db)
    versions = db.scalars(select(RuleSet).order_by(RuleSet.version.desc())).all()
    return {"active_version": version, "config": cfg,
            "catalog": [{"code": c, "name": n, "stage": st, "default_severity": sev, "severity": cfg["severity_overrides"].get(c, sev),
                         "description": d} for c, (n, st, sev, d) in RULES.items()],
            "versions": [{"version": r.version, "active": r.active, "note": r.note, "created_by": r.created_by,
                          "created_at": S.s(r.created_at)} for r in versions],
            "stages": STAGES}


class RulesIn(BaseModel):
    config: dict
    note: str = Field(min_length=3, max_length=500)


TOLERANCE_MAX = {"price_pct": 50, "qty_pct": 50, "po_amount_pct": 50, "po_amount_abs_max": 1_000_000, "rounding_abs": 100}


def _num(section: str, key: str, v, hi: float = 1e12) -> None:
    if isinstance(v, bool) or not isinstance(v, (int, float)) or not math.isfinite(v) or not 0 <= v <= hi:
        raise HTTPException(422, f"{section}.{key} must be a number between 0 and {hi:g}")


def _validate_cfg(cfg: dict) -> dict:
    """A bad rule set would silently change or break every later decision, so nothing unknown gets through."""
    for section, value in cfg.items():
        if section not in DEFAULT_CONFIG or not isinstance(value, dict):
            raise HTTPException(422, f"Unknown or invalid section '{section}'")
        if section != "severity_overrides" and (unknown := set(value) - set(DEFAULT_CONFIG[section])):
            raise HTTPException(422, f"Unknown setting(s) in {section}: {', '.join(sorted(unknown))}")
    merged = merged_config(cfg)
    for k, v in merged["tolerances"].items():
        _num("tolerances", k, v, TOLERANCE_MAX[k])
    for k, v in merged["thresholds"].items():
        if k != "auto_approve_limit":
            _num("thresholds", k, v, 100 if k in ("min_extraction_quality", "near_duplicate_amount_pct") else 10_000)
        elif not isinstance(v, dict):
            raise HTTPException(422, "thresholds.auto_approve_limit must map currencies to amounts")
        else:
            for cur, limit in v.items():
                if not re.fullmatch(r"[A-Z]{3}", cur):
                    raise HTTPException(422, f"'{cur}' is not a currency code")
                _num("auto_approve_limit", cur, limit)
    for k, v in merged["policies"].items():
        if not isinstance(v, bool):
            raise HTTPException(422, f"policies.{k} must be true or false")
    for code, sev in merged["severity_overrides"].items():
        if code not in RULES or sev not in ("BLOCK", "REVIEW", "WARN", "INFO"):
            raise HTTPException(422, f"Invalid severity override {code}={sev}")
        if code in PROTECTED_CONTROLS and sev in ("WARN", "INFO"):
            raise HTTPException(422, f"{RULES[code][0]} is an essential control and cannot be downgraded below REVIEW")
    return merged


@router.post("/settings/rules")
def save_rules(body: RulesIn, user=Depends(require("manage_rules")), db: Session = Depends(get_db)):
    """Create a new immutable rule-set version and activate it. Decisions record the version used."""
    merged = _validate_cfg(body.config)
    latest = db.scalar(select(func.max(RuleSet.version))) or 0
    db.execute(RuleSet.__table__.update().values(active=False))
    db.add(RuleSet(version=latest + 1, config=merged, active=True, note=body.note, created_by=user.email))
    audit(db, user.email, "RULESET_ACTIVATED", "ruleset", latest + 1, body.note, after=merged)
    db.commit()
    return {"active_version": latest + 1}


@router.get("/settings/integrations")
def integrations(user=Depends(require("read"))):
    s = get_settings()
    return {
        "llm": {"configured": llm_configured(), "provider": "Anthropic Claude", "model": s.llm_model, "mode": s.extraction_mode,
                "note": "API key read from ANTHROPIC_API_KEY; never displayed."},
        "ocr": {"engine": "RapidOCR (PP-OCR models, ONNX Runtime, CPU)", "dpi": s.ocr_dpi},
        "email_inbound": {"imap_configured": s.imap_configured, "enabled": s.imap_enabled, "host": s.imap_host,
                          "user": s.imap_user, "folder": s.imap_folder},
        "email_outbound": {"mode": s.email_mode, "smtp_configured": s.smtp_configured, "allowlist": s.allowlist},
        "storage": {"type": "local filesystem (content-addressed)"},
        "database": {"type": "SQLite (WAL)" if s.is_sqlite else "PostgreSQL"},
        "limits": {"max_upload_mb": s.max_upload_mb, "max_pages": s.max_pages, "worker_threads": s.worker_threads,
                   "job_max_attempts": s.job_max_attempts},
        "environment": s.app_env,
    }


# ----------------------------------------------------------------------------- demo
def _manifest() -> dict:
    p = REPO_DIR / "data" / "manifest.json"
    if not p.exists():
        raise HTTPException(404, "Dataset not generated - run python data/generate_dataset.py")
    return json.loads(p.read_text())


def _demo_guard(user):
    s = get_settings()
    if not s.demo_tools_enabled or s.app_env == "production":
        raise HTTPException(403, "Demo tools are disabled in this environment")


@router.get("/demo/scenarios")
def demo_scenarios(user=Depends(require("read"))):
    _demo_guard(user)
    m = _manifest()
    return {"documents": [{k: d[k] for k in ("seq", "id", "file", "title", "channel", "email", "showcase", "demo", "holdout",
                                                 "scanned")} | {"expected": d["expected"]["decision"],
                                                                "expected_rules": d["expected"].get("rules", [])}
                          for d in m["documents"]],
            "emails": m["emails"]}


class DemoRunIn(BaseModel):
    id: str = Field(max_length=100)
    channel: str | None = None  # override: "upload" | "email"


@router.post("/demo/run")
def demo_run(body: DemoRunIn, user=Depends(require("upload")), db: Session = Depends(get_db)):
    """Submit a fixture through the REAL ingestion path (upload or .eml) - nothing is pre-computed."""
    _demo_guard(user)
    m = _manifest()
    base = REPO_DIR / "data"
    email = next((e for e in m["emails"] if e["id"] == body.id), None)
    if email:
        return {"kind": "email", **ingest_email_bytes(db, (base / email["file"]).read_bytes(), "EML_UPLOAD", user.email)}
    d = next((d for d in m["documents"] if d["id"] == body.id), None)
    if d is None:
        raise HTTPException(404, "Unknown scenario")
    channel = body.channel or d["channel"]
    if channel == "email" and d.get("email"):
        e = next(e for e in m["emails"] if e["id"] == d["email"])
        return {"kind": "email", **ingest_email_bytes(db, (base / e["file"]).read_bytes(), "EML_UPLOAD", user.email)}
    path = base / d["file"]
    try:
        inv, run = create_invoice(db, path.name, path.read_bytes(), "UPLOAD", user.email)
        db.commit()
    except UploadRejected as exc:
        db.rollback()
        return {"kind": "upload", "accepted": False, "error": exc.message, "error_code": exc.code}
    return {"kind": "upload", "accepted": True, "invoice_id": inv.id, "run_id": run.id}


@router.post("/demo/reset")
def demo_reset(user=Depends(require("demo_admin")), db: Session = Depends(get_db)):
    _demo_guard(user)
    pending = db.scalar(select(func.count(Job.id)).where(Job.status.in_(["PENDING", "RUNNING"])))
    if pending:
        raise HTTPException(409, "Jobs are still running - wait for them to finish before resetting")
    counts = reset_demo(db)
    audit(db, user.email, "DEMO_RESET", "system", None, f"Demo data reset ({counts['invoices']} invoices removed)")
    db.commit()
    return {"ok": True, **counts}


# ----------------------------------------------------------------------------- health
@router.get("/health")
def health(db: Session = Depends(get_db)):
    from ..main import worker  # late import to avoid cycle

    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception:
        db_ok = False
    alive = sum(1 for t in (worker._threads if worker else []) if t.is_alive())
    pending = db.scalar(select(func.count(Job.id)).where(Job.status == "PENDING")) if db_ok else None
    running = db.scalar(select(func.count(Job.id)).where(Job.status == "RUNNING")) if db_ok else None
    s = get_settings()
    status = "ok" if db_ok and (alive or not s.worker_in_process) else "degraded"
    return {"status": status, "database": db_ok, "worker_threads_alive": alive, "jobs_pending": pending, "jobs_running": running,
            "llm_configured": llm_configured(), "imap_configured": s.imap_configured, "version": "1.0.0", "env": s.app_env}


__all__ = ["router", "ProcessingRun", "WorkflowEvent", "DEFAULT_CONFIG"]
