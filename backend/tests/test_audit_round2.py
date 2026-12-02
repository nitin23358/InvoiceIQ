"""Second review pass: attacks on the remediated version."""
import json
import threading
from decimal import Decimal

import fitz
import pytest
from sqlalchemy import update

from app.db import SessionLocal
from app.engine import pipeline as pl
from app.models import PurchaseOrder, Vendor
from app.worker import claim_job, drain, process_job
from tests.test_audit_defects import approved_ids, chairs, committed, decide, gd, pdf, run


def test_several_invoices_in_one_pdf_are_not_auto_approved(h):
    """Number of the first, total of the last: must never be paid as one invoice, even when the amounts are equal."""
    doc = fitz.open()
    for n in ("SOS/88/0001", "SOS/88/0002"):
        doc.insert_pdf(fitz.open(stream=chairs(n, 3), filetype="pdf"))
    inv = run(h, "batch.pdf", doc.tobytes())
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_manual_approval_rechecks_po_consumed_after_validation(h):
    """Both invoices are held; approving the first uses up the PO, so the second approval must not rely on old results."""
    a = run(h, "a.pdf", chairs(None, 8))
    b = run(h, "b.pdf", chairs(None, 8, date=gd.D(2026, 11, 2)))
    assert decide(h, a).status_code == 200
    r = decide(h, b)
    assert r.status_code == 409 and "changed since the last validation" in r.json()["detail"]
    assert committed("PO-2026-0102") == Decimal("80240.00")


@pytest.mark.parametrize("change", ["vendor_blocked", "po_closed"])
def test_vendor_blocked_or_po_closed_between_checks_and_decision(h, monkeypatch, change):
    real = pl.Pipeline._decide

    def interleave(self, ctx):
        with SessionLocal() as db:
            if change == "vendor_blocked":
                db.execute(update(Vendor).where(Vendor.vendor_code == "V001").values(status="BLOCKED"))
            else:
                db.execute(update(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0102").values(status="CLOSED"))
            db.commit()
        return real(self, ctx)

    monkeypatch.setattr(pl.Pipeline, "_decide", interleave)
    inv = run(h, "a.pdf", chairs("SOS/88/0010", 4))
    assert inv["decision"] == "REJECTED" and committed("PO-2026-0102") == 0
    codes = [r["code"] for r in inv["rules"]]
    assert len(codes) == len(set(codes))  # one result per check after the re-check


def test_line_quantities_cannot_be_over_allocated_concurrently(h):
    """Each invoice fits the remaining quantity and the PO money balance, together they exceed the line quantity."""
    po = "PO-2026-0101"
    for n in ("SOS/88/0021", "SOS/88/0022"):
        h.upload_bytes(f"{n[-4:]}.pdf", pdf("V001", n, po, [gd.L(po, "SOS-A4-75", qty=30)]))
    jobs = claim_job("w1"), claim_job("w2")
    barrier, real = threading.Barrier(2), pl.Pipeline._decide

    def synced(self, ctx):
        barrier.wait(30)
        return real(self, ctx)

    pl.Pipeline._decide = synced
    try:
        ts = [threading.Thread(target=process_job, args=(j, f"w{j}")) for j in jobs]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        pl.Pipeline._decide = real
    drain()
    assert len(approved_ids()) == 1


def test_parallel_revalidate_and_approve_leave_consistent_state(h):
    inv = h.upload("16_orbit_missing_date.pdf")
    ts = [threading.Thread(target=f) for f in
          [lambda: decide(h, inv), lambda: h.c.post(f"/api/invoices/{inv['id']}/revalidate", headers=h.t["ap_clerk"])] * 3]
    [t.start() for t in ts]
    [t.join() for t in ts]
    drain()
    after = h.invoice(inv["id"])
    assert after["processing_status"] == "DECIDED"
    paid = after["effective_decision"] == "APPROVED"
    assert Decimal(after["po"]["committed_amount"]) == (Decimal(after["total_amount"]) if paid else 0)


def test_real_sdk_builds_a_valid_request_and_parses_the_response(monkeypatch):
    """Uses the real Anthropic SDK over a local transport (no network): proves request serialisation and parsing,
    not model quality."""
    import anthropic
    import httpx2 as httpx

    from app.extraction import llm as llm_mod
    from app.extraction.schema import HEADER_FIELDS
    from tests.test_reliability import _doc

    seen = {}
    out = {f: {"value": None, "source_text": None} for f in HEADER_FIELDS}
    out.update(document_type="invoice", line_items=[])
    out["invoice_number"] = {"value": "BWL/26/0930", "source_text": "BWL/26/0930"}

    def handler(req: httpx.Request):
        seen.update(json.loads(req.content), path=req.url.path, beta=req.headers.get("anthropic-beta"))
        return httpx.Response(200, json={"id": "msg_1", "type": "message", "role": "assistant", "model": seen["model"], "stop_reason": "end_turn",
                                         "stop_sequence": None, "content": [{"type": "text", "text": json.dumps(out)}],
                                         "usage": {"input_tokens": 1000, "output_tokens": 200}})

    real = anthropic.Anthropic
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", lambda **kw: real(**kw, http_client=httpx.Client(transport=httpx.MockTransport(handler))))
    res = llm_mod.extract_llm(_doc())
    assert res.value("invoice_number") == "BWL/26/0930"
    assert seen["path"] == "/v1/messages" and seen["output_config"]["format"]["type"] == "json_schema"
    assert "tools" not in seen
