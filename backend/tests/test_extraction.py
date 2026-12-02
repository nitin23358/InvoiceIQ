"""Extraction tests on generated documents (native, hold-out layout, OCR), classification and injection detection."""
from decimal import Decimal
from pathlib import Path

import pytest

from app.extraction.analysis import classify, detect_prompt_injection
from app.extraction.heuristic import extract_heuristic
from app.extraction.text import extract_text
from app.ingestion.validation import InvalidDocument, UploadRejected, precheck, validate_document

DATA = Path(__file__).resolve().parents[2] / "data" / "invoices"


def _doc(name):
    data = (DATA / name).read_bytes()
    mime = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg"}[name.rsplit(".", 1)[1]]
    return extract_text(data, mime)


def test_native_invoice_fields_and_evidence():
    d = _doc("01_happy_sharma_office.pdf")
    r = extract_heuristic(d)
    assert r.value("invoice_number") == "SOS/26-27/0457"
    assert r.value("invoice_date") == "2026-11-18"
    assert r.value("po_number") == "PO-2026-0101"
    assert Decimal(r.value("total_amount")) == Decimal("62894.00")
    assert Decimal(r.value("tax_amount")) == Decimal("9594.00")
    assert len(r.lines) == 3 and r.lines[0].item_code == "SOS-A4-75"
    ev = r.get("total_amount").evidence
    assert ev["page"] == 1 and len(ev["bbox"]) == 4 and "Grand Total" in ev["text"]


def test_label_above_value_layout():
    r = extract_heuristic(_doc("06_bluewave_no_po_ambiguous.pdf"))
    assert r.value("invoice_number") == "BWL/26/0912"
    assert r.value("po_number") is None  # not invented
    assert r.value("shipping") is None   # 'freight' line item is not a shipping charge


def test_holdout_layout():
    r = extract_heuristic(_doc("47_holdout_sunrise.pdf"))
    assert r.value("invoice_number") == "SPI/2026/1490"
    assert r.value("po_number") == "PO-2026-0119"
    assert Decimal(r.value("total_amount")) == Decimal("43660.00")


def test_multipage_line_items():
    r = extract_heuristic(_doc("30_precision_multipage.pdf"))
    assert len(r.lines) == 24


def test_missing_invoice_number_is_explicitly_missing():
    r = extract_heuristic(_doc("15_sunrise_missing_invoice_number.pdf"))
    assert r.value("invoice_number") is None
    assert r.get("invoice_number").confidence == "MISSING"


@pytest.mark.slow
def test_ocr_rotated_png():
    d = _doc("31_sunrise_rotated_scan.png")
    assert d.ocr_used and d.pages[0].rotation_corrected in (90, 270)
    r = extract_heuristic(d)
    assert Decimal(r.value("total_amount")) == Decimal("32096.00")


@pytest.mark.parametrize("name,kind", [("01_happy_sharma_office.pdf", "invoice"), ("40_sharma_credit_note.pdf", "credit_note"),
                                       ("38_purchase_order_document.pdf", "purchase_order"), ("39_payment_receipt.pdf", "receipt")])
def test_classification(name, kind):
    assert classify(_doc(name))["type"] == kind


def test_prompt_injection_detected():
    hits = detect_prompt_injection(_doc("42_bluewave_prompt_injection.pdf"))
    assert hits and "ignore previous instructions" in hits[0]["match"].lower()
    assert not detect_prompt_injection(_doc("01_happy_sharma_office.pdf"))


def test_validation_rejects_bad_files():
    with pytest.raises(UploadRejected):
        precheck("x.txt", (DATA / "37_unsupported_txt.txt").read_bytes())
    with pytest.raises(UploadRejected):
        precheck("fake.pdf", b"MZ\x90\x00 not a pdf")  # extension lies, signature decides
    with pytest.raises(InvalidDocument) as e:
        validate_document((DATA / "35_password_protected.pdf").read_bytes(), "application/pdf")
    assert e.value.code == "PASSWORD_PROTECTED"
