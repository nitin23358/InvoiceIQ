"""Document classification, extractor reconciliation, quality scoring and
prompt-injection detection. All deterministic."""
from __future__ import annotations

import re
from decimal import Decimal

from ..money import D, q2
from .parsing import norm_token
from .schema import AMOUNT_FIELDS, HEADER_FIELDS, REQUIRED_FIELDS, ExtractionResult, FieldValue
from .text import DocumentText

# ----------------------------------------------------------------------------- classification
CLASS_PATTERNS = {
    "credit_note": re.compile(r"\bcredit\s*(?:note|memo)\b", re.I),
    "purchase_order": re.compile(r"\bpurchase\s*order\b(?!\s*(?:no|number|#|ref|:))", re.I),
    "receipt": re.compile(r"\b(?:payment\s*)?receipt\b|\bpayment\s*received\b|\bpaid\s*in\s*full\b", re.I),
    "invoice": re.compile(r"\b(?:tax\s*)?invoice\b|\bbill\s*of\s*supply\b|\bamount\s*due\b|\bbalance\s*due\b", re.I),
}


TITLE_CELL = [
    ("credit_note", re.compile(r"^(?:gst\s+)?credit\s*(?:note|memo)$", re.I)),
    ("purchase_order", re.compile(r"^purchase\s*order$", re.I)),
    ("receipt", re.compile(r"^(?:payment\s+|cash\s+|money\s+)?receipt$", re.I)),
    ("invoice", re.compile(r"^(?:tax\s+|revised\s+|commercial\s+|proforma\s+|gst\s+)?invoice$|^bill\s+of\s+supply$", re.I)),
]


def classify(doc: DocumentText) -> dict:
    if sum(p.char_count for p in doc.pages) < 40:
        return {"type": "other", "confidence": "LOW", "reasons": ["Document contains almost no readable text"], "scores": {}}
    # 1) A standalone title cell near the top of page 1 is the strongest signal.
    for r in [r for r in doc.rows if r.page == 1][:12]:
        for cell in r.cells or [r.text]:
            for kind, pat in TITLE_CELL:
                if pat.match(cell.strip()):
                    reasons = [f"document title '{cell.strip()}'"]
                    if kind == "invoice" and cell.strip().lower().startswith("proforma"):
                        return {"type": "other", "confidence": "HIGH", "reasons": reasons + ["pro-forma invoices are not payable"],
                                "scores": {}}
                    return {"type": kind, "confidence": "HIGH", "reasons": reasons, "scores": {}}
    title_rows = [r.text for r in doc.rows if r.page == 1][:8]
    scores: dict[str, float] = {k: 0.0 for k in CLASS_PATTERNS}
    reasons: list[str] = []
    for k, pat in CLASS_PATTERNS.items():
        title_hits = sum(1 for t in title_rows if pat.search(t))
        body_hits = len(pat.findall(doc.text))
        scores[k] = title_hits * 3 + min(body_hits, 5)
        if title_hits:
            reasons.append(f"'{k.replace('_', ' ')}' wording in document title")
    # A credit note usually also says "invoice" (it references the original invoice).
    if scores["credit_note"] >= 3:
        best = "credit_note"
    elif scores["purchase_order"] >= 3 and scores["invoice"] < 3:
        best = "purchase_order"
    elif scores["receipt"] >= 3 and scores["invoice"] < 3:
        best = "receipt"
    elif scores["invoice"] > 0:
        best = "invoice"
    else:
        best = max(scores, key=scores.get) if max(scores.values()) > 0 else "other"
    top = scores.get(best, 0)
    conf = "HIGH" if top >= 4 else "MEDIUM" if top >= 2 else "LOW"
    return {"type": best, "confidence": conf, "reasons": reasons or ["keyword evidence in body"], "scores": scores}


# ----------------------------------------------------------------------------- prompt injection
INJECTION_PATTERNS = [
    r"ignore\s+(?:all\s+|any\s+)?(?:previous|prior|above|earlier)\s+(?:instructions|rules|prompts?)",
    r"disregard\s+(?:all\s+|any\s+)?(?:previous|prior|above)\s+",
    r"(?:you\s+are|act\s+as)\s+(?:an?\s+)?(?:ai|assistant|language\s+model|system)",
    r"\bsystem\s*prompt\b",
    r"\b(?:auto[-\s]?)?approve\s+this\s+(?:invoice|payment|document)\b",
    r"\bmark\s+(?:this|it)\s+as\s+(?:approved|paid|verified)\b",
    r"\b(?:skip|bypass|override)\s+(?:all\s+)?(?:validation|checks|controls|review)\b",
    r"\bnew\s+instructions?\s*:",
]
_INJ = re.compile("|".join(INJECTION_PATTERNS), re.I)


def detect_prompt_injection(doc: DocumentText) -> list[dict]:
    hits = []
    for r in doc.rows:
        m = _INJ.search(r.text)
        if m:
            hits.append({"match": m.group(0), **r.evidence()})
    if not hits:  # an instruction wrapped over two lines
        m = _INJ.search(re.sub(r"\s+", " ", doc.text))
        if m:
            hits.append({"match": m.group(0)})
    return hits


# ----------------------------------------------------------------------------- reconciliation
def _same(field: str, a, b) -> bool:
    if a is None or b is None:
        return False
    if field in AMOUNT_FIELDS:
        try:
            return q2(D(a)) == q2(D(b))
        except Exception:
            return False
    return norm_token(str(a)) == norm_token(str(b))


def reconcile(h: ExtractionResult, l: ExtractionResult | None) -> tuple[ExtractionResult, dict]:
    """Merge deterministic and LLM extraction. Agreement raises confidence; disagreement is
    surfaced as a conflict (low confidence) rather than silently resolved."""
    if l is None:
        return h, {"compared": False}
    out = ExtractionResult(method="heuristic+llm")
    agree, conflict, only_h, only_l = [], [], [], []
    for f in HEADER_FIELDS:
        hv, lv = h.get(f), l.get(f)
        if hv.present and lv.present:
            if _same(f, hv.value, lv.value):
                hv.score = min(0.99, max(hv.score, lv.score) + 0.1)
                hv.method = "heuristic+llm"
                out.fields[f] = hv
                agree.append(f)
            else:
                hv.score = min(hv.score, 0.45)
                hv.note = f"Extractors disagree: layout parser='{hv.value}', LLM='{lv.value}'"
                hv.method = "conflict"
                out.fields[f] = hv
                conflict.append(f)
        elif hv.present:
            out.fields[f] = hv
            only_h.append(f)
        elif lv.present:
            lv.score = 0.7
            out.fields[f] = lv
            only_l.append(f)
    # Line items: prefer whichever set reconciles to the subtotal.
    sub = out.get("subtotal").value

    def sums_ok(lines):
        try:
            return sub is not None and lines and abs(sum(D(x.amount) for x in lines) - D(sub)) <= Decimal("1.00")
        except Exception:
            return False

    out.lines = h.lines if (sums_ok(h.lines) or not sums_ok(l.lines)) else l.lines
    out.warnings = h.warnings + l.warnings
    out.meta = {**h.meta, "llm": l.meta}
    return out, {
        "compared": True,
        "agree": agree,
        "conflict": conflict,
        "only_layout_parser": only_h,
        "only_llm": only_l,
        "agreement_rate": round(len(agree) / max(1, len(agree) + len(conflict)), 3),
    }


# ----------------------------------------------------------------------------- quality
def arithmetic_checks(res: ExtractionResult, tolerance: Decimal = Decimal("1.00")) -> dict:
    def val(name):
        v = res.get(name).value
        return None if v is None else D(v)

    sub, tax, total = val("subtotal"), val("tax_amount"), val("total_amount")
    disc, ship = val("discount") or Decimal(0), val("shipping") or Decimal(0)
    checks = {}
    if res.lines and all(li.amount for li in res.lines) and sub is not None:
        s = sum(D(li.amount) for li in res.lines)
        checks["lines_vs_subtotal"] = {
            "ok": abs(s - sub) <= tolerance or abs(s - disc - sub) <= tolerance,
            "expected": str(q2(sub)),
            "actual": str(q2(s)),
            "difference": str(q2(s - sub)),
        }
    for li in res.lines:
        if li.quantity and li.unit_price and li.amount:
            calc = D(li.quantity) * D(li.unit_price)
            if abs(calc - D(li.amount)) > tolerance:
                checks.setdefault("line_math", {"ok": False, "lines": []})["lines"].append(
                    {"description": li.description[:60], "calculated": str(q2(calc)), "stated": li.amount}
                )
    if "line_math" not in checks and any(li.quantity and li.unit_price for li in res.lines):
        checks["line_math"] = {"ok": True}
    if sub is not None and total is not None:
        calc = sub - disc + ship + (tax or Decimal(0))
        checks["total_consistency"] = {
            "ok": abs(calc - total) <= tolerance,
            "expected": str(q2(calc)),
            "actual": str(q2(total)),
            "difference": str(q2(total - calc)),
            "formula": "subtotal - discount + shipping + tax",
        }
    return checks


# If any of these is uncertain the invoice is held, whatever the overall score is.
CRITICAL_FIELDS = ["total_amount", "invoice_number", "invoice_date", "currency", "po_number", "vendor_tax_id", "bank_account"]


def assess_quality(res: ExtractionResult, doc: DocumentText, comparison: dict, tolerance: Decimal = Decimal("1.00")) -> dict:
    present = [f for f in REQUIRED_FIELDS if res.get(f).present]
    completeness = len(present) / len(REQUIRED_FIELDS)
    arith = arithmetic_checks(res, tolerance)
    if arith:
        arith_score = sum(1 for c in arith.values() if c.get("ok")) / len(arith)
    else:
        arith_score = 0.4  # unverifiable
    ocr_conf = doc.ocr_confidence
    if not doc.ocr_used:
        ocr_score = 1.0
    elif ocr_conf is None:
        ocr_score = 0.0
    else:  # map mean OCR confidence 0.5..1.0 onto 0..1
        ocr_score = max(0.0, min(1.0, (ocr_conf - 0.5) / 0.5))
    with_evidence = [f for f, v in res.fields.items() if v.present and v.evidence]
    evidence_score = len(with_evidence) / max(1, len([v for v in res.fields.values() if v.present]))
    field_conf = sum(res.get(f).score for f in REQUIRED_FIELDS) / len(REQUIRED_FIELDS)
    agreement = comparison.get("agreement_rate") if comparison.get("compared") else None

    components = {
        "required_field_completeness": round(completeness * 35, 1),
        "arithmetic_consistency": round(arith_score * 25, 1),
        "ocr_quality": round(ocr_score * 15, 1),
        "source_evidence": round(evidence_score * 10, 1),
        "field_confidence": round(field_conf * 15, 1),
    }
    score = sum(components.values())
    if agreement is not None:
        # method agreement adjusts the score (+/-) when a second extractor ran
        adj = round((agreement - 0.8) * 20, 1)
        components["extractor_agreement_adjustment"] = adj
        score += adj
    score = int(max(0, min(100, round(score))))
    low_fields = [f for f, v in res.fields.items() if v.present and v.confidence == "LOW"]
    missing = [f for f in REQUIRED_FIELDS if f not in present]
    critical = [res.get(f).note or f"{f.replace('_', ' ')} was read with low confidence" for f in CRITICAL_FIELDS
                if res.get(f).present and res.get(f).method != "vendor_master" and (res.get(f).method == "conflict" or res.get(f).score < 0.6)]
    return {
        "score": score,
        "components": components,
        "missing_required": missing,
        "low_confidence_fields": low_fields,
        "critical_issues": critical,
        "arithmetic": arith,
        "ocr_used": doc.ocr_used,
        "ocr_confidence": ocr_conf,
        "comparison": comparison,
        "note": "Deterministic score from completeness, arithmetic, OCR confidence, evidence and extractor agreement. "
        "It is not a calibrated probability.",
    }


def field_dict(res: ExtractionResult) -> dict[str, FieldValue]:
    return res.fields
