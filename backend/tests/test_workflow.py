"""End-to-end workflow tests through the API + job queue: the four showcase edge cases and
financially important regressions."""
from decimal import Decimal


# ------------------------------------------------------------------ happy path
def test_happy_path_approved_and_committed(h):
    inv = h.upload("01_happy_sharma_office.pdf")
    assert inv["decision"] == "APPROVED", inv["decision_summary"]
    assert inv["po"]["po_number"] == "PO-2026-0101"
    assert Decimal(inv["po"]["committed_amount"]) == Decimal("62894.00")
    stages = [e["stage"] for e in h.c.get(f"/api/runs/{inv['latest_run_id']}", headers=h.t["viewer"]).json()["events"]]
    for s in ["RECEIVED", "DOCUMENT_VALIDATION", "TEXT_EXTRACTION", "CLASSIFICATION", "STRUCTURED_EXTRACTION", "FIELD_VALIDATION",
              "VENDOR_VERIFICATION", "DUPLICATE_CHECK", "PO_MATCHING", "FINANCIAL_VALIDATION", "DECISION_GENERATION", "COMPLETED"]:
        assert s in stages
    assert inv["decision_detail"]["rule_version"] == 1 and inv["decision_detail"]["counts"]["failed"] == 0


# ------------------------------------------------------------------ showcase 1: duplicate across channels + formats
def test_showcase_duplicate_email_then_reformatted_upload(h):
    res = h.eml("E1_technova_invoice.eml")
    assert res["status"] == "PROCESSED"
    first = h.invoice(res["invoices"][0]["invoice_id"])
    assert first["decision"] == "APPROVED"
    dup = h.upload("03_technova_amc_duplicate_upload.pdf")
    assert dup["decision"] == "REJECTED"
    assert "DUP_BUSINESS" in h.failed(dup)
    assert dup["related"][0]["id"] == first["id"]
    assert "already received via email" in dup["decision_summary"]
    # PO committed only once
    assert Decimal(dup["po"]["committed_amount"]) == Decimal("141600.00")


def test_exact_same_file_twice_is_rejected(h):
    h.upload("43_metro_maintenance_original.pdf")
    again = h.upload("43_metro_maintenance_original.pdf")
    assert again["decision"] == "REJECTED" and "DUP_EXACT_FILE" in h.failed(again)


# ------------------------------------------------------------------ showcase 2: cumulative PO overrun
def test_showcase_partial_invoices_exceed_cumulative_authorisation(h):
    a = h.upload("04_precision_cnc_partial_1.pdf")
    assert a["decision"] == "APPROVED"
    b = h.upload("05_precision_cnc_partial_2_exceeds.pdf")
    assert b["decision"] == "REVIEW_REQUIRED"
    bal = next(r for r in b["rules"] if r["code"] == "PO_BALANCE")
    assert bal["outcome"] == "FAIL" and Decimal(bal["discrepancy"]) == Decimal("7522.50")
    assert b["decision_summary"].startswith("Needs review: Approving this invoice would exceed the authorisation on PO-2026-0115 by INR 7,522.50")
    assert Decimal(b["po"]["committed_amount"]) == Decimal("60180.00")  # second invoice not committed


# ------------------------------------------------------------------ showcase 3: ambiguous PO
def test_showcase_missing_po_ranks_candidates_and_never_auto_approves(h):
    inv = h.upload("06_bluewave_no_po_ambiguous.pdf")
    assert inv["decision"] == "REVIEW_REQUIRED"
    assert "PO_REFERENCE" in h.failed(inv)
    ranked = [c["po_number"] for c in inv["candidates"]]
    assert set(ranked[:2]) == {"PO-2026-0105", "PO-2026-0106"}
    assert all(c["reasons"] for c in inv["candidates"])
    assert inv["po"] is None  # nothing auto-selected


# ------------------------------------------------------------------ showcase 4: low-quality scan, inconsistent totals
def test_showcase_scanned_inconsistent_total(h):
    inv = h.upload("07_metro_scanned_inconsistent.pdf")
    assert inv["ocr_used"] is True
    assert inv["decision"] == "REVIEW_REQUIRED"
    t = next(r for r in inv["rules"] if r["code"] == "ARITH_TOTAL")
    assert t["outcome"] == "FAIL" and Decimal(t["discrepancy"]) == Decimal("270.00")


# ------------------------------------------------------------------ regressions
import pytest  # noqa: E402

REGRESSIONS = [
    ("15_sunrise_missing_invoice_number.pdf", "REVIEW_REQUIRED", "REQ_INVOICE_NUMBER"),
    ("16_orbit_missing_date.pdf", "REVIEW_REQUIRED", "REQ_INVOICE_DATE"),
    ("17_precision_invalid_date.pdf", "REVIEW_REQUIRED", "REQ_INVOICE_DATE"),
    ("18_unknown_vendor.pdf", "REVIEW_REQUIRED", "VENDOR_IDENTIFIED"),
    ("19_vertex_pending_vendor.pdf", "REVIEW_REQUIRED", "VENDOR_STATUS"),
    ("20_delta_blocked_vendor.pdf", "REJECTED", "VENDOR_STATUS"),
    ("21_sharma_closed_po.pdf", "REJECTED", "PO_STATUS"),
    ("22_greenleaf_expired_po.pdf", "REVIEW_REQUIRED", "PO_EXPIRY"),
    ("23_apex_vendor_mismatch.pdf", "REVIEW_REQUIRED", "PO_VENDOR"),
    ("24_cloudpeak_currency_mismatch.pdf", "REVIEW_REQUIRED", "PO_CURRENCY"),
    ("13_apex_price_mismatch.pdf", "REVIEW_REQUIRED", "LINE_PRICE"),
    ("14_apex_qty_mismatch.pdf", "REVIEW_REQUIRED", "LINE_QTY"),
    ("25_technova_incorrect_tax.pdf", "REVIEW_REQUIRED", "ARITH_TAX"),
    ("26_sunrise_incorrect_total.pdf", "REVIEW_REQUIRED", "ARITH_TOTAL"),
    ("27_sunrise_rounding.pdf", "APPROVED", None),
    ("28_greenleaf_within_tolerance.pdf", "APPROVED", None),
    ("29_orbit_bundled.pdf", "APPROVED", None),
    ("30_precision_multipage.pdf", "APPROVED", None),
    ("32_greenleaf_mixed_pdf.pdf", "APPROVED", None),
    ("38_purchase_order_document.pdf", "REJECTED", "DOC_TYPE"),
    ("39_payment_receipt.pdf", "REJECTED", "DOC_TYPE"),
    ("40_sharma_credit_note.pdf", "REVIEW_REQUIRED", "DOC_TYPE"),
    ("41_sunrise_bank_change.pdf", "REVIEW_REQUIRED", "VENDOR_BANK_DETAILS"),
    ("42_bluewave_prompt_injection.pdf", "REVIEW_REQUIRED", "PROMPT_INJECTION"),
    ("46_metro_high_value.pdf", "REVIEW_REQUIRED", "HIGH_VALUE"),
    ("09_cloudpeak_usd.pdf", "APPROVED", None),
    ("47_holdout_sunrise.pdf", "APPROVED", None),
]


@pytest.mark.parametrize("name,decision,rule", REGRESSIONS)
def test_regression_cases(h, name, decision, rule):
    inv = h.upload(name)
    assert inv["decision"] == decision, (name, inv["decision_summary"])
    if rule:
        assert rule in h.failed(inv)


def test_rounding_within_tolerance_is_explained(h):
    inv = h.upload("27_sunrise_rounding.pdf")
    t = next(r for r in inv["rules"] if r["code"] == "ARITH_TOTAL")
    assert t["outcome"] == "PASS" and "within the rounding tolerance" in t["message"]


def test_price_within_tolerance_noted(h):
    h.upload("10_greenleaf_month1.pdf")
    inv = h.upload("28_greenleaf_within_tolerance.pdf")
    price = next(r for r in inv["rules"] if r["code"] == "LINE_PRICE")
    assert price["outcome"] == "PASS" and "within 2.0%" in price["message"]


def test_near_duplicate_ocr_substitution(h):
    a = h.upload("43_metro_maintenance_original.pdf")
    b = h.upload("44_metro_near_duplicate.pdf")
    assert a["decision"] == "APPROVED" and b["decision"] == "REVIEW_REQUIRED" and "DUP_NEAR" in h.failed(b)


def test_revised_invoice_flagged_not_rejected(h):
    h.upload("14_apex_qty_mismatch.pdf")
    rev = h.upload("45_apex_revised_invoice.pdf")
    assert rev["decision"] == "REVIEW_REQUIRED" and "DUP_NEAR" in h.failed(rev)


def test_sequential_invoices_are_not_near_duplicates(h):
    h.upload("11_sharma_chairs_part1.pdf")
    b = h.upload("12_sharma_chairs_part2.pdf")
    assert b["decision"] == "APPROVED"
    assert Decimal(b["po"]["remaining_amount"]) == Decimal("0.00")


@pytest.mark.parametrize("name,code", [("34_corrupted_pdf.pdf", "CORRUPTED"), ("35_password_protected.pdf", "PASSWORD_PROTECTED"),
                                       ("36_empty_pdf.pdf", "EMPTY")])
def test_invalid_documents_fail_separately_from_rejection(h, name, code):
    inv = h.upload(name)
    assert inv["processing_status"] == "FAILED" and inv["decision"] is None
    assert inv["decision_detail"]["error_code"] == code
    assert inv["communications"][0]["template"] == "INCORRECT_DOCUMENT"


def test_unsupported_file_rejected_at_upload(h):
    res = h.upload("37_unsupported_txt.txt")
    assert res["accepted"] is False and res["error_code"] == "UNSUPPORTED_TYPE"
