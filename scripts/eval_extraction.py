"""Field-level extraction accuracy against data/manifest.json (extraction only, no DB).

Usage: python scripts/eval_extraction.py [--holdout-only] [--verbose] [--json out.json]
"""
from __future__ import annotations

import argparse
import json
import sys
import time
import warnings
from decimal import Decimal
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))

from app.extraction.heuristic import extract_heuristic  # noqa: E402
from app.extraction.parsing import norm_invoice_number, norm_token  # noqa: E402
from app.extraction.text import TextExtractionError, extract_text  # noqa: E402

FIELDS = ["invoice_number", "invoice_date", "po_number", "currency", "subtotal", "tax_amount", "total_amount", "vendor_name"]
MIME = {"pdf": "application/pdf", "png": "image/png", "jpg": "image/jpeg"}


def same(field, exp, got):
    if exp is None:
        return got in (None, "")
    if got in (None, ""):
        return False
    if field in ("subtotal", "tax_amount", "total_amount"):
        return Decimal(str(exp)) == Decimal(str(got))
    if field == "invoice_number":
        return norm_invoice_number(exp) == norm_invoice_number(got)
    if field == "vendor_name":
        return norm_token(exp) in norm_token(got) or norm_token(got) in norm_token(exp)
    return norm_token(str(exp)) == norm_token(str(got))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--holdout-only", action="store_true")
    ap.add_argument("--verbose", action="store_true")
    ap.add_argument("--json")
    args = ap.parse_args()
    manifest = json.loads((ROOT / "data" / "manifest.json").read_text())
    per_field = {f: [0, 0] for f in FIELDS}
    line_count_ok = [0, 0]
    rows = []
    for d in manifest["documents"]:
        if args.holdout_only and not d["holdout"]:
            continue
        ext = d["file"].rsplit(".", 1)[-1]
        exp = d["expected"]
        if ext not in MIME or exp["decision"] in ("FAILED_INVALID_DOCUMENT", "UPLOAD_REJECTED"):
            continue
        if any(r == "DOC_TYPE" for r in exp.get("rules", [])) and exp["decision"] == "REJECTED":
            continue  # non-invoices: field accuracy not meaningful
        data = (ROOT / "data" / d["file"]).read_bytes()
        t = time.perf_counter()
        try:
            doc = extract_text(data, MIME[ext])
        except TextExtractionError as e:
            print(d["id"], "TEXT ERROR", e)
            continue
        res = extract_heuristic(doc)
        ms = int((time.perf_counter() - t) * 1000)
        misses = []
        for f in FIELDS:
            got = res.value(f)
            ok = same(f, exp["fields"].get(f), got)
            per_field[f][0] += ok
            per_field[f][1] += 1
            if not ok:
                misses.append(f"{f}: expected={exp['fields'].get(f)!r} got={got!r}")
        lc_ok = len(res.lines) == exp["fields"]["line_count"]
        line_count_ok[0] += lc_ok
        line_count_ok[1] += 1
        if not lc_ok:
            misses.append(f"line_count: expected={exp['fields']['line_count']} got={len(res.lines)}")
        rows.append({"id": d["id"], "ms": ms, "ocr": doc.ocr_used, "holdout": d["holdout"], "misses": misses})
        flag = "OK " if not misses else "ERR"
        print(f"{flag} {d['id']:<40} {ms:>6} ms  ocr={doc.ocr_used!s:<5} misses={len(misses)}")
        if misses and args.verbose:
            for m in misses:
                print("      -", m)
    print("\nField accuracy:")
    for f, (ok, n) in per_field.items():
        print(f"  {f:<16} {ok}/{n}  {100 * ok / max(n, 1):.1f}%")
    print(f"  {'line_count':<16} {line_count_ok[0]}/{line_count_ok[1]}")
    if args.json:
        Path(args.json).write_text(json.dumps({"per_field": per_field, "line_count": line_count_ok, "docs": rows}, indent=2))


if __name__ == "__main__":
    main()
