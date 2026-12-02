"""Regression tests for defects found in the independent review (docs/INDEPENDENT_REVIEW.md).

The tests were run against the code as received before any fix; the result of that run is in
docs/evidence/audit_before_fix.txt. IDs match the issue register."""
import io
import json
import sys
import threading
from datetime import timedelta
from decimal import Decimal
from email.message import EmailMessage as MimeMessage
from pathlib import Path

import pytest
from PIL import Image
from sqlalchemy import func, select, update

from app.db import SessionLocal
from app.engine import pipeline as pl
from app.extraction.schema import ExtractionResult, FieldValue, LineItem
from app.models import Invoice, Job, POCommitment, PurchaseOrder, RuleResult, VendorCommunication, utcnow
from app.worker import Worker, claim_job, drain, process_job

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "data"))
import generate_dataset as gd  # noqa: E402

OK = "reviewed against the original document"


def pdf(vendor, number, po, lines, template="classic", date=gd.D(2026, 11, 20), **kw) -> bytes:
    return gd.render_pdf(gd.Inv(template=template, vendor=vendor, number=number, date=date, due=None, po=po, lines=lines, **kw))


def chairs(number, qty, **kw):
    return pdf("V001", number, "PO-2026-0102", [gd.L("PO-2026-0102", "SOS-CH-ERG", qty=qty)], **kw)


def run(h, name, data):
    res = h.upload_bytes(name, data)
    assert res["accepted"], res
    drain()
    return h.invoice(res["invoice_id"])


def decide(h, inv, role="ap_manager", decision="APPROVED", exception=True):
    return h.c.post(f"/api/invoices/{inv['id']}/decision", headers=h.t[role],
                    json={"decision": decision, "reason": OK, "exception": exception})


def correct(h, inv, role="ap_clerk", **changes):
    r = h.c.patch(f"/api/invoices/{inv['id']}/fields", headers=h.t[role], json={"changes": changes, "reason": OK})
    assert r.status_code == 200, r.text


def revalidate(h, inv, role="ap_clerk"):
    r = h.c.post(f"/api/invoices/{inv['id']}/revalidate", headers=h.t[role])
    assert r.status_code == 202, r.text
    drain()
    return h.invoice(inv["id"])


def committed(po_number) -> Decimal:
    with SessionLocal() as db:
        return db.scalar(select(PurchaseOrder.committed_amount).where(PurchaseOrder.po_number == po_number))


def approved_ids():
    with SessionLocal() as db:
        return [i.id for i in db.scalars(select(Invoice)).all() if i.effective_decision == "APPROVED"]


# ===================================================================== duplicate payment
def test_C01_slow_first_copy_fast_second_copy_pays_once(h, monkeypatch):
    """A scan (slow OCR) arrives first, the same invoice arrives again as a native PDF and overtakes it."""
    first = h.upload_bytes("scan.pdf", chairs("SOS/77/0001", 4))
    second = h.upload_bytes("native.pdf", chairs("SOS-77-0001", 4, template="modern"))
    j1, j2 = claim_job("w1"), claim_job("w2")
    gate, started, real = threading.Event(), threading.Event(), pl.extract_heuristic

    def slow(doc):
        if threading.current_thread().name == "slow":
            started.set()
            assert gate.wait(30)
        return real(doc)

    monkeypatch.setattr(pl, "extract_heuristic", slow)
    t = threading.Thread(target=process_job, args=(j1, "w1"), name="slow")
    t.start()
    assert started.wait(30)
    process_job(j2, "w2")  # the later copy finishes first
    gate.set()
    t.join()
    drain()
    outcomes = {x: h.invoice(x)["decision"] for x in (first["invoice_id"], second["invoice_id"])}
    assert sorted(outcomes.values()) == ["APPROVED", "REJECTED"], outcomes
    assert committed("PO-2026-0102") == Decimal("40120.00")


def test_C01_failed_invoice_reprocessed_after_resubmission_pays_once(h, monkeypatch):
    def broken(_):
        raise RuntimeError("parser crash")

    data = chairs("SOS/77/0002", 4)
    monkeypatch.setattr(pl, "extract_heuristic", broken)
    a = run(h, "a.pdf", data)
    assert a["processing_status"] == "FAILED"
    monkeypatch.undo()
    b = run(h, "b.pdf", chairs("SOS-77-0002", 4, template="modern"))
    assert b["decision"] == "APPROVED"
    assert h.c.post(f"/api/invoices/{a['id']}/reprocess", headers=h.t["ap_clerk"]).status_code == 202
    drain()
    assert h.invoice(a["id"])["decision"] == "REJECTED"
    assert len(approved_ids()) == 1


def test_C01_simultaneous_approval_of_same_invoice_number_is_blocked_by_database(h):
    """Barrier both workers just before the decision: every check has already passed for both."""
    h.upload_bytes("a.pdf", chairs("SOS/77/0003", 4))
    h.upload_bytes("b.pdf", chairs("SOS-77-0003", 4, template="modern"))
    j1, j2 = claim_job("w1"), claim_job("w2")
    barrier, real = threading.Barrier(2), pl.Pipeline._decide

    def synced(self, ctx):
        barrier.wait(30)
        return real(self, ctx)

    pl.Pipeline._decide = synced
    try:
        ts = [threading.Thread(target=process_job, args=a) for a in ((j1, "w1"), (j2, "w2"))]
        [t.start() for t in ts]
        [t.join() for t in ts]
    finally:
        pl.Pipeline._decide = real
    drain()
    assert len(approved_ids()) == 1
    assert committed("PO-2026-0102") == Decimal("40120.00")


def test_C02_correcting_then_approving_without_revalidation_is_refused(h):
    paid = run(h, "paid.pdf", chairs("SOS/77/0010", 4))
    assert paid["decision"] == "APPROVED"
    inv = run(h, "nonum.pdf", chairs(None, 4, date=gd.D(2026, 11, 27)))
    assert inv["decision"] == "REVIEW_REQUIRED"
    correct(h, inv, invoice_number="SOS/77/0010")  # number of the invoice that is already paid
    r = decide(h, inv, role="ap_clerk", exception=False)
    assert r.status_code == 409, r.text
    assert approved_ids() == [paid["id"]]


def test_C03_hard_block_cannot_be_bypassed_while_revalidation_is_queued(h):
    run(h, "a.pdf", chairs("SOS/77/0015", 4))  # PO still has room for a second payment
    dup = run(h, "b.pdf", chairs("SOS-77-0015", 4, template="modern"))
    assert dup["decision"] == "REJECTED"
    assert h.c.post(f"/api/invoices/{dup['id']}/revalidate", headers=h.t["ap_clerk"]).status_code == 202
    r = decide(h, dup, role="ap_clerk", exception=False)  # the new run has no rule results yet
    assert r.status_code in (403, 409), r.text
    assert len(approved_ids()) == 1


# ===================================================================== wrong amounts
def test_C04_single_line_of_multi_line_po_is_price_checked(h):
    """Only the toner from a 3-line PO, 45% above the agreed price."""
    inv = run(h, "toner.pdf", pdf("V001", "SOS/77/0020", "PO-2026-0101", [gd.L("PO-2026-0101", "SOS-TN-88", price="5000.00")]))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]
    assert "LINE_PRICE" in h.failed(inv)


def test_C05_goods_that_were_never_ordered_are_not_bundled(h):
    inv = run(h, "spa.pdf", pdf("V001", "SOS/77/0021", "PO-2026-0102",
                                [dict(code="", desc="Executive retreat catering", qty=1, price="60000.00", tax="18")]))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]
    assert "LINE_MATCH" in h.failed(inv)


def test_C06_excess_tax_rate_on_partial_invoice(h):
    """PO line is 18% GST; invoice charges 28%. Internally consistent and inside the PO balance."""
    inv = run(h, "gst28.pdf", pdf("V001", "SOS/77/0022", "PO-2026-0102", [gd.L("PO-2026-0102", "SOS-CH-ERG", qty=4, tax="28")]))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_C06_unordered_freight_charge_on_partial_invoice(h):
    inv = run(h, "freight.pdf", chairs("SOS/77/0023", 4, shipping="25000"))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def _with_extraction(monkeypatch, **over):
    real = pl.extract_heuristic

    def patched(doc):
        res = real(doc)
        for k, v in over.items():
            if k == "lines":
                res.lines = v
            else:
                res.fields[k].value = v
        return res

    monkeypatch.setattr(pl, "extract_heuristic", patched)


@pytest.mark.parametrize("total", ["-40120.00", "0.00"])
def test_C07_non_positive_total_never_approved(h, monkeypatch, total):
    """Before: a negative total passed every limit and *increased* the PO balance."""
    _with_extraction(monkeypatch, total_amount=total, subtotal=total, tax_amount="0.00", lines=[])
    inv = run(h, "neg.pdf", chairs("SOS/77/0024", 4))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]
    assert decide(h, inv).status_code == 422
    assert committed("PO-2026-0102") == 0


def test_C08_invoice_without_readable_lines_is_not_auto_approved(h, monkeypatch):
    _with_extraction(monkeypatch, lines=[])
    inv = run(h, "nolines.pdf", chairs("SOS/77/0025", 4))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_C09_invoice_without_total_cannot_be_approved_by_anyone(h, monkeypatch):
    _with_extraction(monkeypatch, total_amount=None)
    inv = run(h, "nototal.pdf", chairs("SOS/77/0026", 4))
    assert inv["decision"] == "REVIEW_REQUIRED"
    assert decide(h, inv).status_code == 422


def test_C10_credit_note_cannot_be_released_for_payment(h):
    cn = h.upload("40_sharma_credit_note.pdf")
    before = cn["po"]["committed_amount"] if cn["po"] else "0.00"
    assert decide(h, cn).status_code == 403
    after = h.invoice(cn["id"])
    assert (after["po"]["committed_amount"] if after["po"] else "0.00") == before


# ===================================================================== state / ledger integrity
def test_C11_reprocessing_a_rejected_invoice_does_not_consume_po(h):
    inv = h.upload("16_orbit_missing_date.pdf")
    assert decide(h, inv, role="ap_clerk", decision="REJECTED").status_code == 200
    assert h.c.post(f"/api/invoices/{inv['id']}/reprocess", headers=h.t["ap_clerk"]).status_code == 403
    r = h.c.post(f"/api/invoices/{inv['id']}/reprocess", headers=h.t["ap_manager"])  # audited re-open
    assert r.status_code == 202
    drain()
    after = h.invoice(inv["id"])
    assert after["final_decision"] is None and after["decision"] == "REVIEW_REQUIRED"


def test_C11_reversed_approval_then_reprocess_keeps_ledger_consistent(h):
    inv = run(h, "a.pdf", chairs("SOS/77/0030", 4))
    assert h.c.post(f"/api/invoices/{inv['id']}/reverse", headers=h.t["ap_manager"], json={"note": "Goods returned"}).status_code == 200
    assert committed("PO-2026-0102") == 0
    h.c.post(f"/api/invoices/{inv['id']}/reprocess", headers=h.t["ap_manager"])
    drain()
    after = h.invoice(inv["id"])
    expected = Decimal("40120.00") if after["effective_decision"] == "APPROVED" else Decimal(0)
    assert committed("PO-2026-0102") == expected


def test_C12_parallel_manual_approvals_commit_once(h):
    h.upload("04_precision_cnc_partial_1.pdf")
    inv = h.upload("05_precision_cnc_partial_2_exceeds.pdf")
    codes = []
    ts = [threading.Thread(target=lambda: codes.append(decide(h, inv).status_code)) for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert codes.count(200) == 1, codes
    with SessionLocal() as db:
        assert db.scalar(select(func.count(POCommitment.id)).where(POCommitment.invoice_id == inv["id"])) == 1
    assert committed("PO-2026-0115") == Decimal("107822.50")


def test_C12_parallel_reversals_release_once(h):
    inv = run(h, "a.pdf", chairs("SOS/77/0031", 4))
    ts = [threading.Thread(target=lambda: h.c.post(f"/api/invoices/{inv['id']}/reverse", headers=h.t["ap_manager"], json={"note": "dup click"}))
          for _ in range(6)]
    [t.start() for t in ts]
    [t.join() for t in ts]
    assert committed("PO-2026-0102") == 0


def test_C13_crash_after_decision_commit_does_not_flip_decision(h):
    """Worker dies after the decision is committed but before the job is marked done."""
    inv = run(h, "full.pdf", chairs("SOS/77/0032", 12))
    assert inv["decision"] == "APPROVED"
    with SessionLocal() as db:
        db.execute(update(Job).where(Job.run_id == inv["latest_run_id"]).values(status="PENDING"))
        db.execute(update(pl.ProcessingRun).where(pl.ProcessingRun.id == inv["latest_run_id"]).values(status="RUNNING", finished_at=None))
        db.commit()
    drain()
    after = h.invoice(inv["id"])
    assert after["decision"] == "APPROVED", after["decision_summary"]
    assert committed("PO-2026-0102") == Decimal("120360.00")


def test_H01_restart_shortly_after_crash_recovers_job(h):
    """Demo killer: kill the server mid-run and restart - the invoice used to stay 'Processing' for ever."""
    res = h.upload_bytes("a.pdf", chairs("SOS/77/0033", 4))
    claim_job("dead-process:1:t0")
    w = Worker(threads=1)
    w.start()
    try:
        import time
        for _ in range(100):
            if h.invoice(res["invoice_id"])["processing_status"] == "DECIDED":
                break
            time.sleep(0.1)
    finally:
        w.shutdown()
    assert h.invoice(res["invoice_id"])["decision"] == "APPROVED"


def test_H02_poison_document_does_not_crash_loop_for_ever(h):
    from app.worker import recover_stale_jobs

    res = h.upload_bytes("a.pdf", chairs("SOS/77/0034", 4))
    for _ in range(3):  # worker process dies every time it touches this document
        assert claim_job("w") is not None
        with SessionLocal() as db:
            db.execute(update(Job).values(locked_at=utcnow() - timedelta(hours=1)))
            db.commit()
        recover_stale_jobs()
    assert claim_job("w") is None
    assert h.invoice(res["invoice_id"])["processing_status"] == "FAILED"


def test_H03_retry_does_not_duplicate_rule_results(h, monkeypatch):
    real, calls = pl.comms.drafts_for_decision, {"n": 0}

    def flaky(*a, **k):
        calls["n"] += 1
        if calls["n"] == 1:
            raise TimeoutError("simulated")
        return real(*a, **k)

    monkeypatch.setattr(pl.comms, "drafts_for_decision", flaky)
    inv = run(h, "a.pdf", chairs("SOS/77/0035", 4))
    codes = [r["code"] for r in inv["rules"]]
    assert inv["decision"] == "APPROVED" and len(codes) == len(set(codes))


# ===================================================================== segregation of duties
def test_H04_clerk_cannot_edit_away_the_bank_change_control(h):
    inv = h.upload("41_sunrise_bank_change.pdf")
    assert "VENDOR_BANK_DETAILS" in h.failed(inv)
    correct(h, inv, bank_account="77889900112")  # the account on file - control would now pass
    after = revalidate(h, inv)
    assert after["decision"] == "REVIEW_REQUIRED", after["decision_summary"]
    assert decide(h, after, role="ap_clerk").status_code == 403


def test_H04_corrector_cannot_approve_own_financial_correction(h):
    inv = h.upload("07_metro_scanned_inconsistent.pdf")
    correct(h, inv, role="ap_manager", total_amount=str(Decimal(inv["subtotal"]) + Decimal(inv["tax_amount"])))
    after = revalidate(h, inv, role="ap_manager")
    assert after["decision"] == "REVIEW_REQUIRED"
    assert decide(h, after, role="ap_manager").status_code == 403
    assert decide(h, after, role="admin").status_code == 200


def test_H05_missing_currency_limit_is_not_unlimited(h):
    r = h.c.get("/api/settings/rules", headers=h.t["admin"]).json()["config"]
    r["thresholds"]["auto_approve_limit"] = {"USD": 25000}
    h.c.post("/api/settings/rules", headers=h.t["admin"], json={"config": r, "note": "INR limit dropped"})
    inv = h.upload("46_metro_high_value.pdf")
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_H06_non_po_invoice_not_approved_when_po_rule_is_downgraded(h):
    cfg = h.c.get("/api/settings/rules", headers=h.t["admin"]).json()["config"]
    cfg["severity_overrides"] = {"PO_REFERENCE": "INFO"}
    h.c.post("/api/settings/rules", headers=h.t["admin"], json={"config": cfg, "note": "try downgrade"})
    inv = h.upload("06_bluewave_no_po_ambiguous.pdf")
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


@pytest.mark.parametrize("bad", [{"tolerances": {"price_pct": "abc"}}, {"tolerances": "x"}, {"tolerances": {"rounding_abs": 1e9}},
                                 {"thresholds": {"auto_approve_limit": {"INR": "lots"}}}, {"tolerances": {"price_pct": float("inf")}}])
def test_H07_invalid_rule_config_is_rejected_not_activated(h, bad):
    r = h.c.post("/api/settings/rules", headers={**h.t["admin"], "Content-Type": "application/json"},
                 content=json.dumps({"config": bad, "note": "bad config"}))
    assert r.status_code == 422


# ===================================================================== vendor identity
def test_H08_vendor_named_only_in_body_text_is_not_trusted(h):
    """Unknown seller, no GSTIN, mentions an approved vendor in a reference line."""
    fake = dict(code="X", name="Zenith Global Trading", tax_id=None, address=["Agents for Sharma Office Supplies", "Pune"],
                bank_account="", ifsc=None, email="x@x.example", currency="INR", terms=30)
    inv = run(h, "fake.pdf", pdf("V001", "ZGT-88123", "PO-2026-0102", [gd.L("PO-2026-0102", "SOS-CH-ERG", qty=4)], vendor_override=fake))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_H08_partial_name_overlap_is_not_a_fuzzy_match():
    from app.engine.matching import resolve_vendor

    with SessionLocal() as db:
        vm = resolve_vendor(db, "Technova Imports Exports and General Trading", None)
        assert vm.vendor is None or vm.method in ("TEXT_SCAN", "WEAK")


def test_H09_second_bank_account_on_invoice_is_detected(h):
    inv = run(h, "two_accts.pdf", chairs("SOS/77/0040", 4, extra_text=["UPDATED: please remit to A/c No: 99998888777766  IFSC: KKBK0001111"]))
    assert "VENDOR_BANK_DETAILS" in h.failed(inv), inv["decision_summary"]


# ===================================================================== AI disagreement
def _llm_from_heuristic(monkeypatch, **over):
    from app.extraction.heuristic import extract_heuristic

    def fake(doc):
        base = extract_heuristic(doc)
        res = ExtractionResult(method="llm", meta={"approx_cost_usd": 0.01})
        for k, v in base.fields.items():
            res.fields[k] = FieldValue(value=over.get(k, v.value), score=0.8, evidence={"quote": v.raw}, method="llm")
        res.lines = over.get("lines", [LineItem(**li.to_dict()) for li in base.lines])
        return res

    monkeypatch.setattr(pl, "llm_configured", lambda: True)
    monkeypatch.setattr(pl, "extract_llm", fake)


def test_H10_extractor_conflict_on_total_is_never_auto_approved(h, monkeypatch):
    _llm_from_heuristic(monkeypatch, total_amount="4012.00")
    inv = run(h, "conflict.pdf", chairs("SOS/77/0041", 4))
    assert inv["decision"] == "REVIEW_REQUIRED", inv["decision_summary"]


def test_H11_llm_line_numbers_are_normalised(monkeypatch):
    import anthropic

    from app.extraction import llm as llm_mod
    from app.extraction.schema import HEADER_FIELDS
    from tests.test_reliability import _doc, _fake_client

    doc = _doc()
    quote = doc.rows[0].text
    out = {f: {"value": None, "source_text": None} for f in HEADER_FIELDS}
    out.update(document_type="invoice", line_items=[dict(description="Freight", item_code=None, quantity="1,000", unit_price="Rs. 45,000.00",
                                                         tax_rate_percent="18%", amount="n/a", source_text=" ".join(quote.split()))])
    monkeypatch.setenv("ANTHROPIC_API_KEY", "test")
    monkeypatch.setattr(anthropic, "Anthropic", _fake_client(json.dumps(out)))
    li = llm_mod.extract_llm(doc).lines[0]
    assert (li.quantity, li.unit_price, li.tax_rate, li.amount) == ("1000", "45000.00", "18", None)


# ===================================================================== email
def _mail(*parts, mid="<audit-1@x>"):
    m = MimeMessage()
    m["From"], m["To"], m["Subject"], m["Message-ID"] = "billing@sharmaoffice.example", "ap@kestrel.example", "Invoice", mid
    m.set_content("Please find attached.")
    for data, main, sub, kw in parts:
        m.add_attachment(data, maintype=main, subtype=sub, **kw)
    return m.as_bytes()


def test_H12_inline_signature_logo_does_not_become_an_invoice(h):
    b = io.BytesIO()
    Image.new("RGB", (420, 320), (20, 80, 160)).save(b, "PNG")
    raw = _mail((b.getvalue(), "image", "png", dict(filename="image001.png", disposition="inline", cid="<logo@x>")),
                (chairs("SOS/77/0050", 4), "application", "pdf", dict(filename="inv.pdf")))
    r = h.c.post("/api/emails/ingest-eml", headers=h.t["ap_clerk"], files=[("files", ("m.eml", raw, "message/rfc822"))]).json()[0]
    drain()
    assert len(r["invoices"]) == 1, r
    att = {a["filename"]: a for a in h.c.get("/api/emails", headers=h.t["viewer"]).json()[0]["attachments"]}
    assert att["image001.png"]["status"] == "IGNORED" and att["image001.png"]["reason"]


# ===================================================================== privacy / security
def test_H13_internal_po_balance_not_disclosed_to_vendor(h):
    h.upload("04_precision_cnc_partial_1.pdf")
    inv = h.upload("05_precision_cnc_partial_2_exceeds.pdf")
    body = next(c["body"] for c in inv["communications"] if c["template"] == "AMOUNT_DISCREPANCY")
    for secret in ("1,00,300.00", "60,180.00", "40,120.00"):
        assert secret not in body


def test_H14_published_default_jwt_secret_is_not_used(client):
    import jwt

    for known in ("dev-only-insecure-secret-change-me", "change-me-to-a-long-random-string"):
        forged = jwt.encode({"sub": "1", "exp": utcnow() + timedelta(days=1)}, known, algorithm="HS256")
        assert client.get("/api/invoices", headers={"Authorization": f"Bearer {forged}"}).status_code == 401
    from app.config import Settings, get_settings, resolve_jwt_secret

    s = Settings(jwt_secret="change-me-to-a-long-random-string", storage_dir=get_settings().storage_dir)
    assert resolve_jwt_secret(s) not in ("change-me-to-a-long-random-string", "")


def test_H15_query_string_token_only_on_stream_and_file_routes(h):
    inv = h.upload("01_happy_sharma_office.pdf")
    token = h.t["viewer"]["Authorization"].split()[1]
    status = h.c.get(f"/api/invoices?token={token}").status_code
    assert status == 401
    assert h.c.get(f"/api/invoices/{inv['id']}/document?token={token}").status_code == 200
    assert h.c.get(f"/api/invoices/{inv['id']}/pages/1.png?token={token}").status_code == 200


# ===================================================================== honest reporting
def test_M01_reviewer_selected_po_is_reported_as_manual(h):
    inv = h.upload("06_bluewave_no_po_ambiguous.pdf")
    po_id = inv["candidates"][0]["po_id"]
    h.c.post(f"/api/invoices/{inv['id']}/select-po", headers=h.t["ap_clerk"], json={"po_id": po_id, "reason": OK})
    drain()
    after = h.invoice(inv["id"])
    msg = next(r["message"] for r in after["rules"] if r["code"] == "PO_REFERENCE")
    assert after["po_match_method"] == "MANUAL" and "Invoice quotes" not in msg and "clerk@" in msg


def test_M02_dashboard_does_not_count_human_assisted_as_straight_through(h):
    inv = h.upload("15_sunrise_missing_invoice_number.pdf")
    correct(h, inv, invoice_number="SPI/2026/1455")
    assert revalidate(h, inv)["decision"] == "APPROVED"
    k = h.c.get("/api/dashboard", headers=h.t["viewer"]).json()["kpis"]
    assert k["approved"] == 1 and k["auto_approved"] == 0 and k["auto_approval_rate"] == 0


def test_M03_configured_rounding_tolerance_is_actually_used(h):
    cfg = h.c.get("/api/settings/rules", headers=h.t["admin"]).json()["config"]
    cfg["tolerances"]["rounding_abs"] = 0.5
    h.c.post("/api/settings/rules", headers=h.t["admin"], json={"config": cfg, "note": "tighter rounding"})
    inv = h.upload("27_sunrise_rounding.pdf")  # round-off of 0.71
    assert "ARITH_TOTAL" in h.failed(inv)


@pytest.mark.parametrize("field,value", [("invoice_date", "31/02/2026"), ("total_amount", "NaN"), ("total_amount", "-5"), ("total_amount", "Infinity")])
def test_M04_bad_corrections_return_422(h, field, value):
    inv = h.upload("16_orbit_missing_date.pdf")
    r = h.c.patch(f"/api/invoices/{inv['id']}/fields", headers=h.t["ap_clerk"], json={"changes": {field: value}, "reason": OK})
    assert r.status_code == 422


def test_M05_po_csv_with_unknown_status_is_rejected(h):
    csv = ("po_number,vendor_code,currency,status,issue_date,expiry_date,description,line_no,item_code,line_description,quantity,unit_price,tax_rate\n"
           "PO-2026-0999,V001,INR,Opened,2026-10-01,2027-03-31,Paper,1,X,Paper,10,5,18\n")
    r = h.c.post("/api/pos/import", headers=h.t["ap_manager"], files={"file": ("p.csv", csv, "text/csv")}).json()
    assert r["imported"] == 0 and r["errors"]


_ = (RuleResult, VendorCommunication)


@pytest.mark.parametrize("text,value", [("IGST @ 18%   3.042.00", "3042.00"), ("Total   1.234,56", "1234.56"), ("Rs. 1,23,456.78", "123456.78"),
                                        ("42.50", "42.50"), ("1,200", "1200")])
def test_M06_mixed_thousand_and_decimal_separators(text, value):
    from app.extraction.parsing import money_tokens

    assert money_tokens(text)[-1][0] == Decimal(value)


def test_M06_ocr_label_repair():
    from app.extraction.parsing import ocr_fix_labels

    assert ocr_fix_labels("Bil1 No.: 004-2517-A") == "Bill No.: 004-2517-A"
    assert ocr_fix_labels("PO-2026-0108") == "PO-2026-0108"
