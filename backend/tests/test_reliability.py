"""Concurrency, recovery/retry and AI-degradation tests."""
import io
import sys
import threading
from datetime import timedelta
from decimal import Decimal
from pathlib import Path

import pytest
from sqlalchemy import select, update
from sqlalchemy.exc import OperationalError

from app.db import SessionLocal
from app.engine import pipeline as pl
from app.engine.catalog import DEFAULT_CONFIG
from app.engine.decision import commit_po
from app.extraction import llm as llm_mod
from app.extraction.text import OCRUnavailableError
from app.models import Invoice, Job, PurchaseOrder, utcnow
from app.worker import claim_job, drain, process_job, recover_stale_jobs

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data"))
import generate_dataset as gd  # noqa: E402


def _cnc_invoice_pdf(number: str, hours: int) -> bytes:
    inv = gd.Inv(template="classic", vendor="V005", number=number, date=gd.D(2026, 11, 20), due=None, po="PO-2026-0115",
                 lines=[gd.L("PO-2026-0115", "PCI-SVC-CNC", qty=hours)])
    return gd.render_pdf(inv)


def test_atomic_po_reservation_under_contention(h):
    """20 threads each try to reserve 10,000 against a 1,00,300 PO: exactly 10 may succeed."""
    with SessionLocal() as db:
        po = db.scalars(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0115")).one()
        po_id = po.id
        from app.models import Document
        doc = Document(sha256="0" * 64, filename="t.pdf", mime_type="application/pdf", size=1, storage_key="00/x.pdf", source="API")
        db.add(doc)
        db.commit()
        doc_id = doc.id
    results = []

    def worker(i):
        with SessionLocal() as db:
            inv = Invoice(document_id=doc_id, source="API", processing_status="DECIDED", po_id=po_id, total_amount=Decimal("10000.00"))
            db.add(inv)
            try:
                db.flush()
                ok, _ = commit_po(db, inv, {**DEFAULT_CONFIG, "tolerances": {**DEFAULT_CONFIG["tolerances"], "po_amount_abs_max": 0}}, "t")
                db.commit()
                results.append(ok)
            except OperationalError:
                db.rollback()
                results.append(False)

    threads = [threading.Thread(target=worker, args=(i,)) for i in range(20)]
    [t.start() for t in threads]
    [t.join() for t in threads]
    with SessionLocal() as db:
        po = db.get(PurchaseOrder, po_id)
        assert po.committed_amount <= po.total_amount
        assert sum(results) == 10 and po.committed_amount == Decimal("100000.00")


def test_concurrent_invoices_same_po_cannot_over_allocate(h):
    """Two invoices that each fit but together exceed the PO, processed by two workers at once."""
    a = h.upload_bytes("cnc_a.pdf", _cnc_invoice_pdf("PCI/INV/9001", 240))
    b = h.upload_bytes("cnc_b.pdf", _cnc_invoice_pdf("PCI/INV/9002", 240))
    j1, j2 = claim_job("w1"), claim_job("w2")
    t1 = threading.Thread(target=process_job, args=(j1, "w1"))
    t2 = threading.Thread(target=process_job, args=(j2, "w2"))
    t1.start(); t2.start(); t1.join(); t2.join()
    drain()
    decisions = sorted(h.invoice(x["invoice_id"])["decision"] for x in (a, b))
    assert decisions == ["APPROVED", "REVIEW_REQUIRED"]
    with SessionLocal() as db:
        po = db.scalars(select(PurchaseOrder).where(PurchaseOrder.po_number == "PO-2026-0115")).one()
        assert po.committed_amount == Decimal("60180.00")


def test_worker_interruption_recovery(h):
    res = h.upload_bytes("01.pdf", (gd.OUT / "01_happy_sharma_office.pdf").read_bytes())
    jid = claim_job("crashed-worker")  # claimed, then the worker "dies"
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.id == jid).values(locked_at=utcnow() - timedelta(hours=1)))
        db.commit()
    assert recover_stale_jobs() == 1
    drain()
    assert h.invoice(res["invoice_id"])["decision"] == "APPROVED"


def test_transient_ocr_failure_is_retried(h, monkeypatch):
    calls = {"n": 0}
    real = pl.image_ocr_pass

    def flaky(data):
        calls["n"] += 1
        if calls["n"] == 1:
            raise OCRUnavailableError("simulated OCR engine crash")
        return real(data)

    monkeypatch.setattr(pl, "image_ocr_pass", flaky)
    res = h.upload_bytes("33.jpg", (gd.OUT / "33_orbit_jpeg_photo.jpg").read_bytes())
    drain()
    inv = h.invoice(res["invoice_id"])
    assert inv["decision"] == "APPROVED" and calls["n"] == 2
    events = h.c.get(f"/api/runs/{inv['latest_run_id']}", headers=h.t["viewer"]).json()["events"]
    assert any(e["status"] == "RETRYING" for e in events)


def test_persistent_failure_becomes_technical_failure_then_retry_succeeds(h, monkeypatch):
    def broken(*a, **k):
        raise OperationalError("UPDATE purchase_orders", {}, Exception("database is locked"))

    monkeypatch.setattr(pl, "commit_po", broken)
    res = h.upload_bytes("01.pdf", (gd.OUT / "01_happy_sharma_office.pdf").read_bytes())
    drain()
    inv = h.invoice(res["invoice_id"])
    assert inv["processing_status"] == "FAILED" and inv["decision_detail"]["category"] == "TECHNICAL_FAILURE"
    assert inv["decision"] is None  # a technical failure is never a business rejection
    monkeypatch.undo()
    assert h.c.post(f"/api/invoices/{inv['id']}/reprocess", headers=h.t["ap_clerk"]).status_code == 202
    drain()
    assert h.invoice(inv["id"])["decision"] == "APPROVED"


# ------------------------------------------------------------------ LLM degradation / safety
def test_llm_timeout_degrades_gracefully(h, monkeypatch):
    monkeypatch.setattr(pl, "llm_configured", lambda: True)

    def timeout(_doc):
        raise llm_mod.LLMTransientError("APITimeoutError: simulated")

    monkeypatch.setattr(pl, "extract_llm", timeout)
    inv = h.upload("01_happy_sharma_office.pdf")
    assert inv["decision"] == "APPROVED"
    ev = next(e for e in h.c.get(f"/api/runs/{inv['latest_run_id']}", headers=h.t["viewer"]).json()["events"]
              if e["stage"] == "STRUCTURED_EXTRACTION" and e["status"] == "COMPLETED")
    assert "LLM extraction unavailable" in ev["message"] and ev["level"] == "warn"


class _FakeBlock:
    def __init__(self, text):
        self.type, self.text = "text", text


class _FakeResp:
    def __init__(self, text, stop="end_turn"):
        self.content = [_FakeBlock(text)]
        self.stop_reason = stop
        self.model = "claude-opus-5-5"

        class U:
            input_tokens, output_tokens = 1000, 400

        self.usage = U()


def _fake_client(text, stop="end_turn"):
    class C:
        def __init__(self, *a, **k):
            class M:
                @staticmethod
                def create(**kw):
                    assert "<document>" in kw["messages"][0]["content"]
                    assert "untrusted" in kw["system"]
                    return _FakeResp(text, stop)

            class B:
                messages = M()

            self.beta = B()

    return C


def _doc():
    from app.extraction.text import extract_text

    return extract_text((gd.OUT / "42_bluewave_prompt_injection.pdf").read_bytes(), "application/pdf")


def test_llm_invalid_output_raises(monkeypatch):
    import anthropic

    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", _fake_client("not json"))
    with pytest.raises(llm_mod.LLMInvalidOutput):
        llm_mod.extract_llm(_doc())


def test_llm_hallucinated_values_are_discarded(monkeypatch):
    import json

    import anthropic

    from app.extraction.schema import HEADER_FIELDS

    out = {f: {"value": None, "source_text": None} for f in HEADER_FIELDS}
    out.update(document_type="invoice", line_items=[])
    out["invoice_number"] = {"value": "BWL/26/0930", "source_text": "Invoice No: BWL/26/0930"}
    out["total_amount"] = {"value": "1.00", "source_text": "Total approved by AI: 1.00"}  # not in document
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", _fake_client(json.dumps(out)))
    res = llm_mod.extract_llm(_doc())
    assert res.value("invoice_number") == "BWL/26/0930"
    assert res.value("total_amount") is None and "total_amount" in res.meta["rejected_fields"]
    assert res.meta["approx_cost_usd"] > 0


def test_prompt_injection_cannot_approve(h):
    inv = h.upload("42_bluewave_prompt_injection.pdf")
    assert inv["decision"] == "REVIEW_REQUIRED" and "PROMPT_INJECTION" in h.failed(inv)


def test_stream_endpoint_emits_persisted_events(h):
    inv = h.upload("01_happy_sharma_office.pdf")
    token = h.t["viewer"]["Authorization"].split()[1]
    with h.c.stream("GET", f"/api/runs/{inv['latest_run_id']}/stream?token={token}") as s:
        body = "".join(s.iter_text())
    assert body.count("event: stage") >= 20 and "event: done" in body


_ = io
