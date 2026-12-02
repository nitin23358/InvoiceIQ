"""Schema creation, seed data and demo reset."""
from __future__ import annotations

import csv
import io
import re
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, func, select
from sqlalchemy.orm import Session

from .config import get_settings
from .db import Base, SessionLocal, engine
from .engine.catalog import DEFAULT_CONFIG
from .extraction.parsing import norm_company, norm_token
from .models import (
    AuditLog,
    Document,
    EmailAttachment,
    EmailMessage,
    Invoice,
    InvoiceLine,
    Job,
    MatchCandidate,
    PaymentClaim,
    POCommitment,
    POLine,
    ProcessingRun,
    PurchaseOrder,
    ReviewNote,
    ReviewTask,
    RuleResult,
    RuleSet,
    User,
    Vendor,
    VendorAlias,
    VendorCommunication,
    WorkflowEvent,
)
from .seed_data import PURCHASE_ORDERS, VENDORS, po_total
from .security import hash_password, verify_password

DEMO_USERS = [
    ("admin@invoiceiq.demo", "Asha Rao (Admin)", "admin", "Admin@123"),
    ("manager@invoiceiq.demo", "Vikram Mehta (AP Manager)", "ap_manager", "Manager@123"),
    ("clerk@invoiceiq.demo", "Neha Iyer (AP Clerk)", "ap_clerk", "Clerk@123"),
    ("viewer@invoiceiq.demo", "Auditor (Read-only)", "viewer", "Viewer@123"),
]


def init_db(seed: bool = True) -> None:
    Base.metadata.create_all(engine)
    if seed:
        with SessionLocal() as db:
            if db.scalar(select(func.count(Vendor.id))) == 0:
                seed_master_data(db)
            if db.scalar(select(func.count(User.id))) == 0:
                s = get_settings()
                if s.app_env == "production":
                    if s.admin_email and s.admin_password:
                        db.add(User(email=s.admin_email.lower(), name="Administrator", role="admin",
                                    password_hash=hash_password(s.admin_password)))
                else:  # demo accounts with published passwords only outside production
                    for email, name, role, pw in DEMO_USERS:
                        db.add(User(email=email, name=name, role=role, password_hash=hash_password(pw)))
            db.flush()
            protect_demo_admin(db)
            if db.scalar(select(func.count(RuleSet.id))) == 0:
                db.add(RuleSet(version=1, config=DEFAULT_CONFIG, active=True, note="Initial rule set"))
            db.commit()


def protect_demo_admin(db: Session) -> None:
    """Public demo: the private ADMIN_PASSWORD replaces the published one (also in an existing database)."""
    s = get_settings()
    if s.app_env == "production" or not s.admin_password:
        return
    u = db.scalars(select(User).where(User.email == DEMO_USERS[0][0])).first()
    if u and not verify_password(s.admin_password, u.password_hash):
        u.password_hash = hash_password(s.admin_password)


def seed_master_data(db: Session) -> None:
    codes: dict[str, Vendor] = {}
    for v in VENDORS:
        vendor = Vendor(vendor_code=v["code"], name=v["name"], tax_id=v["tax_id"], address=", ".join(v["address"]),
                        email=v["email"], status=v["status"], bank_account=v["bank_account"], bank_ifsc=v["ifsc"],
                        payment_terms_days=v["terms"], default_currency=v["currency"])
        for a in v["aliases"]:
            vendor.aliases.append(VendorAlias(alias=a, normalized=norm_company(a)))
        db.add(vendor)
        codes[v["code"]] = vendor
    db.flush()
    for p in PURCHASE_ORDERS:
        po = PurchaseOrder(po_number=p["po"], po_number_norm=norm_token(p["po"]), vendor_id=codes[p["vendor"]].id,
                           currency=p.get("currency", "INR"), status=p["status"], description=p["desc"], issue_date=p["issue"],
                           expiry_date=p["expiry"], total_amount=po_total(p), committed_amount=Decimal("0"),
                           requester="Operations")
        for i, ln in enumerate(p["lines"], start=1):
            po.lines.append(POLine(line_no=i, item_code=ln["item_code"], description=ln["description"], quantity=ln["quantity"],
                                   unit_price=ln["unit_price"], tax_rate=ln["tax_rate"], invoiced_quantity=Decimal("0")))
        db.add(po)
    # A closed PO is fully consumed historically
    db.flush()
    closed = db.scalars(select(PurchaseOrder).where(PurchaseOrder.status == "CLOSED")).all()
    for po in closed:
        po.committed_amount = po.total_amount
        for ln in po.lines:
            ln.invoiced_quantity = ln.quantity


def reset_demo(db: Session) -> dict:
    """Delete all transactional data and restore master data to seed state (demo env only)."""
    counts = {"invoices": db.scalar(select(func.count(Invoice.id)))}
    for model in (WorkflowEvent, Job, RuleResult, MatchCandidate, ReviewNote, ReviewTask, VendorCommunication, POCommitment, PaymentClaim,
                  InvoiceLine, EmailAttachment):
        db.execute(delete(model))
    db.execute(Invoice.__table__.update().values(duplicate_of_id=None))
    db.execute(delete(ProcessingRun))
    db.execute(delete(Invoice))
    db.execute(delete(Document))
    db.execute(delete(EmailMessage))
    db.execute(delete(AuditLog))
    for model in (POLine, PurchaseOrder, VendorAlias, Vendor):
        db.execute(delete(model))
    db.execute(delete(RuleSet).where(RuleSet.version > 1))
    db.execute(RuleSet.__table__.update().where(RuleSet.version == 1).values(active=True))
    db.flush()
    seed_master_data(db)
    if db.scalar(select(func.count(RuleSet.id))) == 0:
        db.add(RuleSet(version=1, config=DEFAULT_CONFIG, active=True, note="Initial rule set"))
    db.commit()
    return counts


# ----------------------------------------------------------------------------- CSV import
PO_CSV_COLUMNS = ["po_number", "vendor_code", "currency", "status", "issue_date", "expiry_date", "description",
                  "line_no", "item_code", "line_description", "quantity", "unit_price", "tax_rate"]


def import_po_csv(db: Session, text: str) -> dict:
    """Import POs from CSV (one row per PO line). Validates everything before writing (all-or-nothing)."""
    reader = csv.DictReader(io.StringIO(text))
    missing = [c for c in PO_CSV_COLUMNS if c not in (reader.fieldnames or [])]
    if missing:
        raise ValueError(f"Missing columns: {', '.join(missing)}")
    errors, grouped = [], {}
    vendors = {v.vendor_code: v for v in db.scalars(select(Vendor)).all()}
    existing = set(db.scalars(select(PurchaseOrder.po_number)).all())
    for i, row in enumerate(reader, start=2):
        try:
            if row["vendor_code"] not in vendors:
                raise ValueError(f"unknown vendor_code {row['vendor_code']}")
            if row["po_number"] in existing:
                raise ValueError(f"PO {row['po_number']} already exists")
            qty, price, tax = Decimal(row["quantity"]), Decimal(row["unit_price"]), Decimal(row["tax_rate"] or "0")
            if qty <= 0 or price < 0 or tax < 0:
                raise ValueError("quantity must be > 0, price and tax >= 0")
            if (row["status"] or "OPEN") not in ("OPEN", "CLOSED", "CANCELLED"):
                raise ValueError(f"status must be OPEN, CLOSED or CANCELLED, not {row['status']}")
            if not re.fullmatch(r"[A-Z]{3}", row["currency"] or "INR"):
                raise ValueError(f"currency must be a 3-letter code, not {row['currency']}")
            g = grouped.setdefault(row["po_number"], {"row": row, "lines": []})
            g["lines"].append(dict(line_no=int(row["line_no"]), item_code=row["item_code"] or None,
                                   description=row["line_description"], quantity=qty, unit_price=price, tax_rate=tax))
            date.fromisoformat(row["issue_date"])
            if row["expiry_date"]:
                date.fromisoformat(row["expiry_date"])
        except Exception as exc:
            errors.append(f"line {i}: {exc}")
    if errors:
        return {"imported": 0, "errors": errors}
    for po_no, g in grouped.items():
        r = g["row"]
        total = sum((ln["quantity"] * ln["unit_price"] * (1 + ln["tax_rate"] / 100) for ln in g["lines"]), Decimal(0))
        po = PurchaseOrder(po_number=po_no, po_number_norm=norm_token(po_no), vendor_id=vendors[r["vendor_code"]].id,
                           currency=r["currency"] or "INR", status=r["status"] or "OPEN", description=r["description"],
                           issue_date=date.fromisoformat(r["issue_date"]),
                           expiry_date=date.fromisoformat(r["expiry_date"]) if r["expiry_date"] else None,
                           total_amount=total.quantize(Decimal("0.01")), committed_amount=Decimal(0))
        for ln in g["lines"]:
            po.lines.append(POLine(**ln, invoiced_quantity=Decimal(0)))
        db.add(po)
    db.commit()
    return {"imported": len(grouped), "errors": []}
