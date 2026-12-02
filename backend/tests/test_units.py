"""Unit tests: money/parsing, normalisation, fixed-point storage, classification, decision precedence."""
from decimal import Decimal

import pytest

from app.db import FixedDecimal
from app.engine.decision import aggregate
from app.engine.rules import Outcome
from app.extraction.parsing import confusable_key, money_tokens, norm_company, norm_invoice_number, parse_date
from app.money import fmt_money, parse_amount, q2


@pytest.mark.parametrize("text,expected", [
    ("1,23,456.78", "123456.78"), ("12,345.00", "12345.00"), ("INR 4,500", "4500"), ("(1,200.00)", "-1200.00"),
    ("1.234,56", "1234.56"), ("Rs. 83,440.00", "83440.00"), ("$12,000.00", "12000.00"), ("abc", None), ("", None),
])
def test_parse_amount(text, expected):
    got = parse_amount(text)
    assert (got is None and expected is None) or got == Decimal(expected)


def test_money_tokens_ignore_percentages():
    vals = [v for v, _ in money_tokens("CGST @ 9%   4,797.00")]
    assert vals == [Decimal("4797.00")]


@pytest.mark.parametrize("text,iso,amb", [
    ("18/11/2026", "2026-11-18", False), ("05/11/2026", "2026-11-05", True), ("2026-11-05", "2026-11-05", False),
    ("05 Nov 2026", "2026-11-05", False), ("November 3, 2026", "2026-11-03", False), ("27-Nov-2026", "2026-11-27", False),
])
def test_parse_date(text, iso, amb):
    d, ambiguous, _ = parse_date(text)
    assert d.isoformat() == iso and ambiguous == amb


def test_invalid_date_is_detected_not_invented():
    d, _, matched = parse_date("Invoice Date: 31/02/2026")
    assert d is None and matched == "31/02/2026"


def test_invoice_number_normalisation_and_confusables():
    assert norm_invoice_number("TN/2026/1187") == norm_invoice_number("TN-2026-1187") == "TN20261187"
    assert norm_invoice_number("ME/1043") != norm_invoice_number("ME/1O43")
    assert confusable_key("ME/1043") == confusable_key("ME/1O43")


def test_company_normalisation():
    assert norm_company("Sharma Office Supplies Pvt. Ltd.") == norm_company("SHARMA OFFICE SUPPLIES PRIVATE LIMITED")


def test_fixed_decimal_roundtrip_exact():
    t = FixedDecimal(2)
    for v in ["0.10", "0.20", "100300.00", "7522.50", "-0.71"]:
        assert t.process_result_value(t.process_bind_param(Decimal(v), None), None) == Decimal(v)
    # binary float classic: 0.1 + 0.2 stays exact in fixed point
    assert q2(Decimal("0.1") + Decimal("0.2")) == Decimal("0.30")


def test_fmt_money_indian_grouping():
    assert fmt_money(Decimal("100300"), "INR") == "INR 1,00,300.00"
    assert fmt_money(Decimal("12000"), "USD") == "USD 12,000.00"


def _o(code, outcome, sev):
    return Outcome(code=code, outcome=outcome, message=code, severity=sev, name=code, stage="X")


def test_decision_precedence_block_over_review():
    dec, failed, primary, _ = aggregate([_o("LINE_QTY", "FAIL", "REVIEW"), _o("DUP_BUSINESS", "FAIL", "BLOCK"), _o("X", "PASS", "REVIEW")])
    assert dec == "REJECTED" and primary[0].code == "DUP_BUSINESS"


def test_decision_review_and_warn_and_approve():
    assert aggregate([_o("A", "FAIL", "REVIEW"), _o("B", "FAIL", "WARN")])[0] == "REVIEW_REQUIRED"
    assert aggregate([_o("B", "FAIL", "WARN"), _o("C", "PASS", "BLOCK")])[0] == "APPROVED"
    assert aggregate([_o("C", "NA", "BLOCK")])[0] == "APPROVED"


def test_explanation_leads_with_business_critical_issue():
    _, _, primary, _ = aggregate([_o("LINE_QTY", "FAIL", "REVIEW"), _o("PO_BALANCE", "FAIL", "REVIEW")])
    assert primary[0].code == "PO_BALANCE"
