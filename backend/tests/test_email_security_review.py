"""Email ingestion, security/RBAC, and human-in-the-loop review tests."""
from decimal import Decimal

from app.worker import drain


# ------------------------------------------------------------------ email
def test_email_redelivery_is_idempotent(h):
    first = h.eml("E1_technova_invoice.eml")
    again = h.eml("E3_technova_redelivered.eml")
    assert first["status"] == "PROCESSED" and again["status"] == "DUPLICATE_MESSAGE"
    assert h.c.get("/api/invoices", headers=h.t["viewer"]).json()["total"] == 1


def test_email_multiple_attachments_and_unsupported(h):
    res = h.eml("E2_sunrise_two_invoices.eml")
    assert len(res["invoices"]) == 2 and res["rejected_attachments"] == 1
    emails = h.c.get("/api/emails", headers=h.t["viewer"]).json()
    atts = {a["filename"]: a for a in emails[0]["attachments"]}
    assert atts["terms_and_conditions.txt"]["status"] == "REJECTED"
    decisions = {a["filename"]: a["invoice"]["decision"] for a in atts.values() if a["invoice"]}
    assert decisions["27_sunrise_rounding.pdf"] == "APPROVED" and decisions["41_sunrise_bank_change.pdf"] == "REVIEW_REQUIRED"


def test_email_without_attachment_drafts_reply(h):
    res = h.eml("E4_no_attachment.eml")
    assert res["status"] == "NO_ATTACHMENTS"
    comms = h.c.get("/api/communications", headers=h.t["viewer"]).json()
    assert any(c["template"] == "NO_ATTACHMENT" and c["status"] == "PENDING_APPROVAL" for c in comms)


def test_forwarded_email_attachment_extracted(h):
    res = h.eml("E5_forwarded_invoice.eml")
    assert len(res["invoices"]) == 1
    em = h.c.get("/api/emails", headers=h.t["viewer"]).json()[0]
    assert em["is_forwarded"] is True


# ------------------------------------------------------------------ security
def test_endpoints_require_authentication(client):
    for path in ["/api/invoices", "/api/dashboard", "/api/audit", "/api/emails", "/api/settings/rules", "/api/pos", "/api/runs"]:
        assert client.get(path).status_code == 401, path
    assert client.post("/api/invoices/upload").status_code in (401, 422)
    assert client.get("/api/invoices", headers={"Authorization": "Bearer forged.token.value"}).status_code == 401


def test_rbac(h):
    pdf = ("a.pdf", b"%PDF-1.4 x", "application/pdf")
    assert h.c.post("/api/invoices/upload", headers=h.t["viewer"], files=[("files", pdf)]).status_code == 403
    assert h.c.post("/api/demo/reset", headers=h.t["ap_clerk"]).status_code == 403
    assert h.c.post("/api/settings/rules", headers=h.t["ap_manager"], json={"config": {}, "note": "x" * 5}).status_code == 403


def test_bad_login_and_no_secrets_exposed(client, tokens):
    assert client.post("/api/auth/login", json={"email": "admin@invoiceiq.demo", "password": "wrong"}).status_code == 401
    integ = client.get("/api/settings/integrations", headers=tokens["admin"]).text.lower()
    assert "password" not in integ.replace("imap_password", "") and "sk-ant" not in integ


def test_search_input_is_parameterised(h):
    h.upload("01_happy_sharma_office.pdf")
    r = h.c.get("/api/invoices", params={"search": "x' OR '1'='1"}, headers=h.t["viewer"])
    assert r.status_code == 200 and r.json()["total"] == 0


def test_spa_route_blocks_path_traversal(client):
    r = client.get("/..%2F..%2Fbackend%2Fapp%2Fconfig.py")
    assert "jwt_secret" not in r.text


def test_security_headers(client):
    r = client.get("/api/health")
    assert r.headers["x-content-type-options"] == "nosniff" and "frame-ancestors" in r.headers["content-security-policy"]


def test_duplicate_control_cannot_be_downgraded(h):
    r = h.c.post("/api/settings/rules", headers=h.t["admin"], json={"config": {"severity_overrides": {"DUP_BUSINESS": "INFO"}}, "note": "try"})
    assert r.status_code == 422


# ------------------------------------------------------------------ human review
def test_duplicate_cannot_be_approved_even_by_admin(h):
    h.eml("E1_technova_invoice.eml")
    dup = h.upload("03_technova_amc_duplicate_upload.pdf")
    r = h.c.post(f"/api/invoices/{dup['id']}/decision", headers=h.t["admin"],
                 json={"decision": "APPROVED", "reason": "override please", "exception": True})
    assert r.status_code in (403, 409)


def test_exception_requires_manager_and_is_audited(h):
    h.upload("04_precision_cnc_partial_1.pdf")
    b = h.upload("05_precision_cnc_partial_2_exceeds.pdf")
    r = h.c.post(f"/api/invoices/{b['id']}/decision", headers=h.t["ap_clerk"], json={"decision": "APPROVED", "reason": "looks fine to me"})
    assert r.status_code == 403
    r = h.c.post(f"/api/invoices/{b['id']}/decision", headers=h.t["ap_manager"], json={"decision": "APPROVED", "reason": "PO amendment A-17"})
    assert r.status_code == 422  # must explicitly confirm the exception
    r = h.c.post(f"/api/invoices/{b['id']}/decision", headers=h.t["ap_manager"],
                 json={"decision": "APPROVED", "reason": "PO amendment A-17 approved by requester", "exception": True})
    assert r.status_code == 200
    inv = h.invoice(b["id"])
    assert inv["final_decision"] == "APPROVED" and inv["decision"] == "REVIEW_REQUIRED"  # original preserved
    assert any(a["action"] == "AUTHORISED_EXCEPTION" and a["reason"] for a in inv["audit"])
    assert Decimal(inv["po"]["committed_amount"]) == Decimal("107822.50")


def test_reviewer_corrects_field_and_revalidates(h):
    inv = h.upload("15_sunrise_missing_invoice_number.pdf")
    r = h.c.patch(f"/api/invoices/{inv['id']}/fields", headers=h.t["ap_clerk"],
                  json={"changes": {"invoice_number": "SPI/2026/1455"}, "reason": "Number confirmed by vendor phone call"})
    assert r.status_code == 200
    r = h.c.post(f"/api/invoices/{inv['id']}/revalidate", headers=h.t["ap_clerk"])
    assert r.status_code == 202
    drain()
    after = h.invoice(inv["id"])
    assert after["decision"] == "APPROVED"
    assert after["corrections"][0]["from"] is None and after["corrections"][0]["to"] == "SPI/2026/1455"
    assert after["review_task"]["status"] == "RESOLVED"


def test_reviewer_selects_po_for_ambiguous_invoice(h):
    inv = h.upload("06_bluewave_no_po_ambiguous.pdf")
    po_id = next(c["po_id"] for c in inv["candidates"] if c["po_number"] == "PO-2026-0106")
    r = h.c.post(f"/api/invoices/{inv['id']}/select-po", headers=h.t["ap_clerk"], json={"po_id": po_id, "reason": "Confirmed lane Chennai with vendor"})
    assert r.status_code == 202
    drain()
    after = h.invoice(inv["id"])
    assert after["po"]["po_number"] == "PO-2026-0106"
    assert "PO_REFERENCE" not in h.failed(after)


def test_manual_decision_requires_reason(h):
    inv = h.upload("16_orbit_missing_date.pdf")
    r = h.c.post(f"/api/invoices/{inv['id']}/decision", headers=h.t["ap_clerk"], json={"decision": "REJECTED", "reason": ""})
    assert r.status_code == 422


def test_sensitive_communication_needs_manager_approval_and_sandbox(h):
    inv = h.upload("13_apex_price_mismatch.pdf")
    draft = next(c for c in inv["communications"] if c["template"] == "AMOUNT_DISCREPANCY")
    assert draft["status"] == "PENDING_APPROVAL" and "A/c" not in draft["body"]
    assert h.c.post(f"/api/communications/{draft['id']}/approve", headers=h.t["ap_clerk"]).status_code == 403
    r = h.c.post(f"/api/communications/{draft['id']}/approve", headers=h.t["ap_manager"])
    assert r.status_code == 200 and r.json()["status"] == "SANDBOXED"


def test_rate_limiter_blocks_bursts():
    import pytest
    from fastapi import HTTPException

    from app.security import RateLimiter

    rl = RateLimiter()
    for _ in range(5):
        rl.check("login:1.2.3.4", 5)
    with pytest.raises(HTTPException) as e:
        rl.check("login:1.2.3.4", 5)
    assert e.value.status_code == 429
