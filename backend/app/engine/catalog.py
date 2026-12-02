"""Rule catalogue and default (version 1) rule-set configuration.

Severity semantics (precedence BLOCK > REVIEW > WARN > INFO):
  BLOCK  - a failed check means the invoice must not be paid -> REJECTED
  REVIEW - a failed check needs a human decision          -> REVIEW_REQUIRED
  WARN   - noted on the decision, does not stop approval
  INFO   - informational observation
"""
from __future__ import annotations

import copy

STAGES = [
    "RECEIVED",
    "QUEUED",
    "DOCUMENT_VALIDATION",
    "TEXT_EXTRACTION",
    "OCR_PROCESSING",
    "CLASSIFICATION",
    "STRUCTURED_EXTRACTION",
    "FIELD_VALIDATION",
    "VENDOR_VERIFICATION",
    "DUPLICATE_CHECK",
    "PO_MATCHING",
    "FINANCIAL_VALIDATION",
    "DECISION_GENERATION",
    "COMPLETED",
]

# code: (name, stage, default severity, description)
RULES: dict[str, tuple[str, str, str, str]] = {
    "DOC_TYPE": ("Document is an invoice", "FIELD_VALIDATION", "BLOCK",
                 "Only invoices are processed automatically. Credit notes go to review; POs, receipts and other documents are rejected."),
    "PROMPT_INJECTION": ("No embedded instructions", "FIELD_VALIDATION", "REVIEW",
                         "Document text that tries to instruct an automated system is treated as suspicious."),
    "EXTRACTION_QUALITY": ("Extraction quality", "FIELD_VALIDATION", "REVIEW",
                           "Deterministic extraction-quality score must reach the configured minimum."),
    "REQ_INVOICE_NUMBER": ("Invoice number present", "FIELD_VALIDATION", "REVIEW", "An invoice number is required."),
    "REQ_INVOICE_DATE": ("Valid invoice date", "FIELD_VALIDATION", "REVIEW", "A valid, parseable invoice date is required."),
    "INVOICE_DATE_RANGE": ("Invoice date plausible", "FIELD_VALIDATION", "REVIEW",
                           "Invoice date may not be in the future or older than the configured maximum age."),
    "REQ_TOTAL": ("Invoice total present", "FIELD_VALIDATION", "REVIEW", "A total amount greater than zero is required."),
    "CORRECTION_CONTROL": ("No unapproved financial corrections", "FIELD_VALIDATION", "REVIEW",
                           "When a reviewer changes the amount, currency, vendor or bank account, a second person must approve."),
    "REQ_CURRENCY": ("Currency identified", "FIELD_VALIDATION", "WARN",
                     "Currency should be stated on the invoice; otherwise the vendor's default currency is assumed."),
    "ARITH_LINE_MATH": ("Line arithmetic", "FIELD_VALIDATION", "REVIEW", "Quantity x unit price must equal each line amount."),
    "ARITH_LINES_SUBTOTAL": ("Lines add up to subtotal", "FIELD_VALIDATION", "REVIEW", "Sum of line amounts must equal the subtotal."),
    "ARITH_TAX": ("Tax calculation", "FIELD_VALIDATION", "REVIEW", "Stated tax must equal tax computed from line tax rates."),
    "ARITH_TOTAL": ("Total calculation", "FIELD_VALIDATION", "REVIEW",
                    "Total must equal subtotal - discount + shipping + tax (within rounding tolerance)."),
    "VENDOR_IDENTIFIED": ("Vendor identified", "VENDOR_VERIFICATION", "REVIEW", "Vendor must exist in the vendor master."),
    "VENDOR_STATUS": ("Vendor approved", "VENDOR_VERIFICATION", "REVIEW",
                      "Vendor must be APPROVED. BLOCKED vendors are rejected; PENDING vendors need review."),
    "VENDOR_BANK_DETAILS": ("Bank details unchanged", "VENDOR_VERIFICATION", "REVIEW",
                            "Bank account on the invoice must match the vendor master (payment-fraud control)."),
    "DUP_EXACT_FILE": ("Not a re-submitted file", "DUPLICATE_CHECK", "BLOCK", "The identical file has already been processed."),
    "DUP_BUSINESS": ("Not a duplicate invoice", "DUPLICATE_CHECK", "BLOCK",
                     "Same vendor + invoice number + amount already received."),
    "DUP_NEAR": ("No near-duplicate", "DUPLICATE_CHECK", "REVIEW",
                 "Similar invoice number / amount / date from the same vendor - possible duplicate or revision."),
    "PO_REFERENCE": ("Purchase order identified", "PO_MATCHING", "REVIEW",
                     "Invoice must reference a valid PO, or a single PO must be identified unambiguously."),
    "PO_STATUS": ("PO open", "PO_MATCHING", "BLOCK", "Invoices against CLOSED or CANCELLED POs are rejected."),
    "PO_EXPIRY": ("PO valid on invoice date", "PO_MATCHING", "REVIEW", "Invoice date must be within the PO validity period."),
    "PO_VENDOR": ("PO belongs to vendor", "PO_MATCHING", "REVIEW", "The PO must have been issued to the invoicing vendor."),
    "PO_CURRENCY": ("Currency matches PO", "PO_MATCHING", "REVIEW", "Invoice currency must match the PO currency."),
    "LINE_MATCH": ("Lines match PO lines", "FINANCIAL_VALIDATION", "REVIEW", "Every invoice line must map to a PO line. One bundled line is accepted only "
                   "when it covers the whole remaining balance of a multi-line PO."),
    "LINE_PRICE": ("Unit prices within tolerance", "FINANCIAL_VALIDATION", "REVIEW",
                   "Unit price may exceed the PO price by at most the configured tolerance."),
    "LINE_QTY": ("Quantities within PO", "FINANCIAL_VALIDATION", "REVIEW",
                 "Cumulative invoiced quantity may not exceed the PO quantity (plus tolerance)."),
    "ITEM_VALUE": ("Total supported by ordered items", "FINANCIAL_VALIDATION", "REVIEW",
                   "Invoice total may not exceed the PO value (price + tax) of the items billed: catches extra charges and "
                   "higher tax rates that still fit inside the PO balance."),
    "PO_BALANCE": ("Within remaining PO authorisation", "FINANCIAL_VALIDATION", "REVIEW",
                   "Invoice total may not exceed the remaining (uncommitted) PO amount plus tolerance."),
    "HIGH_VALUE": ("Below auto-approval limit", "FINANCIAL_VALIDATION", "REVIEW",
                   "Invoices above the auto-approval limit need manager approval. No limit for a currency means no "
                   "automatic approval in that currency."),
    "CONTROLS_COMPLETE": ("All essential controls ran", "FINANCIAL_VALIDATION", "REVIEW",
                          "Fail-safe: an invoice is never approved automatically if an essential check could not be performed."),
}

# An automatic approval requires every one of these to have been evaluated (PASS or accepted FAIL), never NA.
ESSENTIAL_CONTROLS = {
    "DOC_TYPE", "REQ_INVOICE_NUMBER", "REQ_INVOICE_DATE", "REQ_TOTAL", "VENDOR_IDENTIFIED", "VENDOR_STATUS", "DUP_EXACT_FILE",
    "DUP_BUSINESS", "DUP_NEAR", "PO_REFERENCE", "PO_STATUS", "PO_VENDOR", "PO_CURRENCY", "LINE_MATCH", "PO_BALANCE", "HIGH_VALUE"}

# Severity of these can never be configured below REVIEW.
PROTECTED_CONTROLS = {"DUP_EXACT_FILE", "DUP_BUSINESS", "REQ_TOTAL", "VENDOR_IDENTIFIED", "VENDOR_STATUS", "VENDOR_BANK_DETAILS",
                      "PO_BALANCE", "CORRECTION_CONTROL", "CONTROLS_COMPLETE"}

DEFAULT_CONFIG: dict = {
    "tolerances": {
        "price_pct": 2.0,  # unit price may be up to 2% above PO price
        "qty_pct": 0.0,  # cumulative quantity may not exceed PO quantity
        "po_amount_pct": 1.0,  # PO balance tolerance: 1% of PO total ...
        "po_amount_abs_max": 1000.0,  # ... capped at 1,000 (PO currency)
        "rounding_abs": 1.0,  # arithmetic rounding tolerance
    },
    "thresholds": {
        "min_extraction_quality": 70,
        "auto_approve_limit": {"INR": 500000, "USD": 25000, "EUR": 20000, "GBP": 18000},
        "max_invoice_age_days": 365,
        "future_date_grace_days": 3,
        "near_duplicate_window_days": 45,
        "near_duplicate_amount_pct": 1.0,
        "candidate_min_score": 45,
        "candidate_ambiguity_margin": 15,
    },
    "policies": {
        "allow_auto_approve_inferred_po": False,
        "credit_notes_require_review": True,
        "vendor_currency_fallback": True,
    },
    "severity_overrides": {},
}


def merged_config(cfg: dict | None) -> dict:
    out = copy.deepcopy(DEFAULT_CONFIG)
    for k, v in (cfg or {}).items():
        if isinstance(v, dict) and isinstance(out.get(k), dict):
            out[k].update(v)
        else:
            out[k] = v
    return out


def severity_for(code: str, cfg: dict) -> str:
    return (cfg.get("severity_overrides") or {}).get(code) or RULES[code][2]
