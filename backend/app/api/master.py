"""Auth, purchase orders and vendors."""
from __future__ import annotations

from fastapi import APIRouter, Depends, File, HTTPException, Request, UploadFile
from fastapi.responses import PlainTextResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select
from sqlalchemy.orm import Session, selectinload

from ..bootstrap import PO_CSV_COLUMNS, import_po_csv
from ..config import get_settings
from ..db import get_db
from ..models import Invoice, POCommitment, PurchaseOrder, User, Vendor
from ..security import PERMISSIONS, create_token, current_user, limiter, require, verify_password
from ..services.audit import audit
from . import serializers as S

auth = APIRouter(prefix="/api/auth", tags=["auth"])
router = APIRouter(prefix="/api", tags=["master-data"])


class LoginIn(BaseModel):
    email: str = Field(max_length=200)
    password: str = Field(max_length=200)


def _user(u: User) -> dict:
    return {"id": u.id, "email": u.email, "name": u.name, "role": u.role,
            "permissions": sorted(p for p, roles in PERMISSIONS.items() if u.role in roles)}


@auth.post("/login")
def login(body: LoginIn, request: Request, db: Session = Depends(get_db)):
    ip = request.client.host if request.client else "unknown"
    # per account and address: behind a hosting proxy many people share one address
    limiter.check(f"login:{ip}:{body.email.strip().lower()}", get_settings().login_rate_per_minute)
    u = db.scalars(select(User).where(User.email == body.email.strip().lower())).first()
    if u is None or not u.active or not verify_password(body.password, u.password_hash):
        audit(db, body.email[:200], "LOGIN_FAILED", "user", None, f"Failed login from {ip}")
        db.commit()
        raise HTTPException(401, "Invalid email or password")
    audit(db, u.email, "LOGIN", "user", u.id, f"Login from {ip}")
    db.commit()
    return {"token": create_token(u), "user": _user(u)}


@auth.get("/me")
def me(user: User = Depends(current_user)):
    return _user(user)


@auth.get("/demo-accounts")
def demo_accounts():
    """Demo credentials are only exposed when demo tools are enabled (never in production)."""
    s = get_settings()
    if not s.demo_tools_enabled or s.app_env == "production":
        return []
    from ..bootstrap import DEMO_USERS

    return [{"email": e, "name": n, "role": r, "password": p} for e, n, r, p in DEMO_USERS if not (r == "admin" and s.admin_password)]


# ----------------------------------------------------------------------------- purchase orders
@router.get("/pos")
def list_pos(search: str | None = None, status: str | None = None, vendor_id: int | None = None,
             user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(PurchaseOrder).options(selectinload(PurchaseOrder.vendor)).order_by(PurchaseOrder.po_number)
    if search:
        like = f"%{search}%"
        q = q.join(Vendor).where(or_(PurchaseOrder.po_number.ilike(like), PurchaseOrder.description.ilike(like), Vendor.name.ilike(like)))
    if status:
        q = q.where(PurchaseOrder.status == status)
    if vendor_id:
        q = q.where(PurchaseOrder.vendor_id == vendor_id)
    pos = db.scalars(q).all()
    counts = dict(db.execute(select(Invoice.po_id, func.count(Invoice.id)).group_by(Invoice.po_id)).all())
    return [{**S.po_row(p), "invoice_count": counts.get(p.id, 0)} for p in pos]


@router.get("/pos/template.csv", response_class=PlainTextResponse)
def po_template(user=Depends(require("read"))):
    return ",".join(PO_CSV_COLUMNS) + "\nPO-2026-0901,V001,INR,OPEN,2026-12-01,2027-03-31,Printer paper,1,SOS-A4-75,A4 copier paper 75gsm (ream),100,280.00,18\n"


@router.get("/pos/{po_id}")
def get_po(po_id: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    po = db.get(PurchaseOrder, po_id)
    if po is None:
        raise HTTPException(404, "PO not found")
    invoices = db.scalars(select(Invoice).where(Invoice.po_id == po.id).order_by(Invoice.id)).all()
    commits = db.scalars(select(POCommitment).where(POCommitment.po_id == po.id).order_by(POCommitment.id)).all()
    pending = sum((i.total_amount or 0) for i in invoices if i.effective_decision == "REVIEW_REQUIRED")
    return {**S.po_row(po), "lines": [S.po_line(pl) for pl in po.lines], "invoices": [S.invoice_row(i) for i in invoices],
            "pending_review_amount": S.s(pending) if pending else "0.00",
            "commitments": [{"id": c.id, "invoice_id": c.invoice_id, "amount": S.s(c.amount), "status": c.status,
                             "created_by": c.created_by, "created_at": S.s(c.created_at)} for c in commits]}


@router.post("/pos/import")
async def import_pos(file: UploadFile = File(...), user=Depends(require("manage_master_data")), db: Session = Depends(get_db)):
    raw = await file.read(2_000_000)
    try:
        text = raw.decode("utf-8-sig")
        res = import_po_csv(db, text)
    except (UnicodeDecodeError, ValueError) as exc:
        raise HTTPException(422, str(exc))
    audit(db, user.email, "PO_CSV_IMPORT", "purchase_order", None, f"Imported {res['imported']} PO(s); {len(res['errors'])} error(s)")
    db.commit()
    return res


# ----------------------------------------------------------------------------- vendors
@router.get("/vendors")
def list_vendors(search: str | None = None, user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(Vendor).options(selectinload(Vendor.aliases)).order_by(Vendor.vendor_code)
    if search:
        q = q.where(or_(Vendor.name.ilike(f"%{search}%"), Vendor.vendor_code.ilike(f"%{search}%")))
    vendors = db.scalars(q).all()
    stats = {vid: (n, total) for vid, n, total in db.execute(
        select(Invoice.vendor_id, func.count(Invoice.id), func.sum(Invoice.total_amount)).group_by(Invoice.vendor_id)).all()}
    out = []
    for v in vendors:
        n, total = stats.get(v.id, (0, None))
        out.append({**S.vendor_row(v), "invoice_count": n})
    return out


@router.get("/vendors/{vendor_id}")
def get_vendor(vendor_id: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    v = db.get(Vendor, vendor_id)
    if v is None:
        raise HTTPException(404, "Vendor not found")
    invoices = db.scalars(select(Invoice).where(Invoice.vendor_id == v.id).order_by(Invoice.id.desc())).all()
    pos = db.scalars(select(PurchaseOrder).where(PurchaseOrder.vendor_id == v.id).order_by(PurchaseOrder.po_number)).all()
    return {**S.vendor_row(v), "invoices": [S.invoice_row(i) for i in invoices], "pos": [S.po_row(p) for p in pos]}


class VendorStatusIn(BaseModel):
    status: str = Field(pattern="^(APPROVED|PENDING|BLOCKED)$")
    reason: str = Field(min_length=5, max_length=1000)


@router.patch("/vendors/{vendor_id}/status")
def set_vendor_status(vendor_id: int, body: VendorStatusIn, user=Depends(require("manage_master_data")), db: Session = Depends(get_db)):
    v = db.get(Vendor, vendor_id)
    if v is None:
        raise HTTPException(404, "Vendor not found")
    before = v.status
    v.status = body.status
    audit(db, user.email, "VENDOR_STATUS_CHANGED", "vendor", v.id, f"{v.name}: {before} -> {body.status}",
          before={"status": before}, after={"status": body.status}, reason=body.reason)
    db.commit()
    return S.vendor_row(v)
