"""Last-moment control check, run inside the transaction that commits money.

The pipeline validates an invoice stage by stage and commits after each stage (so the live view can
follow it). Between those stages another invoice can be approved, a PO closed or a vendor blocked.
Before any approval - automatic or manual - we therefore take a lock on the invoice and its vendor
and evaluate every check that depends on *other* records again."""
from __future__ import annotations

from datetime import date

from sqlalchemy import update
from sqlalchemy.orm import Session

from ..models import Invoice, Vendor, utcnow
from .matching import LineMatch, POMatch, VendorMatch
from .rules import Ctx, Outcome, duplicate_rules, financial_rules, po_rules, set_bundled, vendor_rules

# Checks whose result can change after they were first evaluated.
LIVE_CODES = {"VENDOR_STATUS", "DUP_EXACT_FILE", "DUP_BUSINESS", "DUP_NEAR", "PO_STATUS", "LINE_QTY", "PO_BALANCE"}


def lock_invoice(db: Session, inv: Invoice, with_vendor: bool = False) -> None:
    """Serialise changes to an invoice (and optionally to all invoices of its vendor) until commit, then
    reload current values. The no-op UPDATE takes a row lock on PostgreSQL and the write lock on SQLite."""
    db.flush()
    db.execute(update(Invoice).where(Invoice.id == inv.id).values(updated_at=utcnow()).execution_options(synchronize_session=False))
    if with_vendor and inv.vendor_id is not None:
        db.execute(update(Vendor).where(Vendor.id == inv.vendor_id).values(status=Vendor.status)
                   .execution_options(synchronize_session=False))
    db.expire_all()


def recheck(db: Session, inv: Invoice, cfg: dict, today: date) -> list[Outcome]:
    """Evaluate LIVE_CODES against current data. Call only after lock_invoice(..., with_vendor=True)."""
    ctx = Ctx(db=db, inv=inv, cfg=cfg, today=today, extracted=inv.extracted or {})
    ctx.vendor_match = VendorMatch(inv.vendor, inv.vendor_match_method or "NONE", 0.0, "")
    ctx.po_match = POMatch(inv.po, inv.po_match_method or "NONE", inv.po_number_raw)
    if inv.po:
        po_lines = {pl.id: pl for pl in inv.po.lines}
        ctx.line_matches = [LineMatch(i, po_lines.get(li.matched_po_line_id), li.match_score or 0.0, "") for i, li in enumerate(inv.lines)]
        set_bundled(ctx)
    outs = vendor_rules(ctx) + duplicate_rules(ctx) + po_rules(ctx) + financial_rules(ctx)
    if ctx.duplicate_of is not None and inv.duplicate_of_id is None:
        inv.duplicate_of_id = ctx.duplicate_of.id
    return [o for o in outs if o.code in LIVE_CODES]
