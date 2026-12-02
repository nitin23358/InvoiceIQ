"""End-to-end evaluation against the ground-truth manifest.

Runs every document through the real intake -> job queue -> pipeline (no HTTP) on a
fresh, isolated SQLite database and compares outcomes with data/manifest.json.

Usage: python scripts/evaluate.py [--out docs/evaluation_results.json] [--keep-db]
"""
from __future__ import annotations

import argparse
import json
import os
import shutil
import sys
import tempfile
import time
import warnings
from decimal import Decimal
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="invoiceiq-eval-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TMP / 'eval.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(TMP / "storage")
os.environ["EMAIL_MODE"] = "sandbox"
sys.path.insert(0, str(ROOT / "backend"))

from sqlalchemy import select  # noqa: E402

from app.bootstrap import init_db  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.extraction.parsing import norm_invoice_number, norm_token  # noqa: E402
from app.ingestion.email_ingest import ingest_email_bytes  # noqa: E402
from app.ingestion.intake import create_invoice  # noqa: E402
from app.ingestion.validation import UploadRejected  # noqa: E402
from app.models import Document, EmailMessage, Invoice, RuleResult  # noqa: E402
from app.worker import drain  # noqa: E402

FIELDS = ["invoice_number", "invoice_date", "po_number", "currency", "subtotal", "tax_amount", "total_amount"]


def field_ok(f, exp, inv):
    got = {"invoice_number": inv.invoice_number, "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
           "po_number": inv.po_number_raw, "currency": inv.currency, "subtotal": inv.subtotal, "tax_amount": inv.tax_amount,
           "total_amount": inv.total_amount}[f]
    if exp is None:
        return got in (None, "")
    if got is None:
        return False
    if f in ("subtotal", "tax_amount", "total_amount"):
        return Decimal(str(exp)) == Decimal(str(got))
    if f == "invoice_number":
        return norm_invoice_number(exp) == norm_invoice_number(got)
    return norm_token(str(exp)) == norm_token(str(got))


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--out", default=str(ROOT / "docs" / "evaluation_results.json"))
    ap.add_argument("--keep-db", action="store_true")
    args = ap.parse_args()
    init_db()
    manifest = json.loads((ROOT / "data" / "manifest.json").read_text())
    emails = {e["id"]: e for e in manifest["emails"]}
    ingested_emails = set()
    doc_invoice: dict[str, int | None] = {}
    upload_rejected: set[str] = set()
    t_all = time.perf_counter()

    for d in manifest["documents"]:
        path = ROOT / "data" / d["file"]
        if d["channel"] == "email":
            eid = d["email"]
            if eid not in ingested_emails:
                with SessionLocal() as db:
                    res = ingest_email_bytes(db, (ROOT / "data" / emails[eid]["file"]).read_bytes(), actor="evaluation")
                ingested_emails.add(eid)
                drain()
            with SessionLocal() as db:
                inv = db.scalars(select(Invoice).join(Document, Document.id == Invoice.document_id)
                                 .where(Document.filename == path.name)).first()
                doc_invoice[d["id"]] = inv.id if inv else None
            continue
        with SessionLocal() as db:
            try:
                inv, _ = create_invoice(db, path.name, path.read_bytes(), "UPLOAD", "evaluation")
                db.commit()
                doc_invoice[d["id"]] = inv.id
            except UploadRejected:
                db.rollback()
                upload_rejected.add(d["id"])
                doc_invoice[d["id"]] = None
        drain()
    # remaining email fixtures (re-delivery, no attachment)
    email_results = {}
    for eid in ("E3", "E4"):
        with SessionLocal() as db:
            email_results[eid] = ingest_email_bytes(db, (ROOT / "data" / emails[eid]["file"]).read_bytes(), actor="evaluation")
        drain()
    total_s = time.perf_counter() - t_all

    rows, latencies = [], []
    dec_ok = rules_ok = po_ok = po_n = 0
    field_hits = {f: [0, 0] for f in FIELDS}
    false_auto_approve, false_reject, review_count = [], [], 0
    dup_tp = dup_fp = dup_fn = 0
    with SessionLocal() as db:
        for d in manifest["documents"]:
            exp = d["expected"]
            iid = doc_invoice.get(d["id"])
            inv = db.get(Invoice, iid) if iid else None
            if d["id"] in upload_rejected:
                actual = "UPLOAD_REJECTED"
                failed = []
            elif inv is None:
                actual, failed = "MISSING", []
            elif inv.processing_status == "FAILED":
                cat = (inv.decision_detail or {}).get("category")
                actual = "FAILED_INVALID_DOCUMENT" if cat == "INVALID_DOCUMENT" else "FAILED_TECHNICAL"
                failed = []
            else:
                actual = inv.decision
                failed = sorted({r.code for r in db.scalars(select(RuleResult).where(
                    RuleResult.invoice_id == inv.id, RuleResult.run_id == inv.latest_run_id, RuleResult.outcome == "FAIL"))})
            d_ok = actual == exp["decision"]
            dec_ok += d_ok
            r_ok = set(exp.get("rules", [])) <= set(failed)
            rules_ok += r_ok
            if actual == "APPROVED" and exp["decision"] != "APPROVED":
                false_auto_approve.append(d["id"])
            if actual == "REJECTED" and exp["decision"] != "REJECTED":
                false_reject.append(d["id"])
            if actual == "REVIEW_REQUIRED":
                review_count += 1
            exp_dup = any(r.startswith("DUP_") for r in exp.get("rules", []))
            got_dup = any(r.startswith("DUP_") for r in failed)
            dup_tp += exp_dup and got_dup
            dup_fp += got_dup and not exp_dup
            dup_fn += exp_dup and not got_dup
            p_ok = None
            if exp.get("po") and inv is not None:
                po_n += 1
                p_ok = bool(inv.po and inv.po.po_number == exp["po"])
                po_ok += p_ok
            f_miss = []
            if inv is not None and inv.processing_status == "DECIDED" and inv.doc_type in ("invoice", "credit_note"):
                for f in FIELDS:
                    ok = field_ok(f, exp["fields"].get(f), inv)
                    field_hits[f][0] += ok
                    field_hits[f][1] += 1
                    if not ok:
                        f_miss.append(f)
            if inv is not None and inv.processing_ms:
                latencies.append(inv.processing_ms)
            rows.append({"seq": d["seq"], "id": d["id"], "channel": d["channel"], "expected": exp["decision"], "actual": actual,
                         "decision_ok": d_ok, "expected_rules": exp.get("rules", []), "failed_rules": failed, "rules_ok": r_ok,
                         "po_ok": p_ok, "field_misses": f_miss, "processing_ms": inv.processing_ms if inv else None,
                         "summary": inv.decision_summary if inv else None, "holdout": d["holdout"], "scanned": d["scanned"]})
        emails_db = db.scalars(select(EmailMessage)).all()
        email_summary = [{"subject": e.subject, "status": e.status, "attachments": len(e.attachments),
                          "accepted": sum(1 for a in e.attachments if a.status == "ACCEPTED")} for e in emails_db]

    n = len(rows)
    lat = sorted(latencies)
    pct = lambda p: lat[min(len(lat) - 1, int(p * len(lat)))] if lat else None  # noqa: E731
    result = {
        "documents": n,
        "decision_accuracy": f"{dec_ok}/{n}",
        "expected_rule_coverage": f"{rules_ok}/{n}",
        "po_match_accuracy": f"{po_ok}/{po_n}",
        "false_auto_approvals": false_auto_approve,
        "false_rejections": false_reject,
        "manual_review_rate": f"{review_count}/{n}",
        "duplicate_detection": {"true_positive": dup_tp, "false_positive": dup_fp, "false_negative": dup_fn,
                                "precision": round(dup_tp / max(1, dup_tp + dup_fp), 3),
                                "recall": round(dup_tp / max(1, dup_tp + dup_fn), 3)},
        "field_accuracy": {f: f"{a}/{b}" for f, (a, b) in field_hits.items()},
        "latency_ms": {"p50": pct(0.5), "p90": pct(0.9), "max": lat[-1] if lat else None, "samples": len(lat)},
        "total_wall_clock_s": round(total_s, 1),
        "email_fixtures": {"E3_redelivery": email_results["E3"]["status"], "E4_no_attachment": email_results["E4"]["status"],
                           "messages": email_summary},
        "rows": rows,
    }
    Path(args.out).write_text(json.dumps(result, indent=2, default=str))
    print(f"\nDecision accuracy: {result['decision_accuracy']}   rule coverage: {result['expected_rule_coverage']}   "
          f"PO match: {result['po_match_accuracy']}")
    print(f"False auto-approvals: {false_auto_approve}   false rejections: {false_reject}   review rate: {result['manual_review_rate']}")
    print(f"Duplicates: {result['duplicate_detection']}")
    print(f"Fields: {result['field_accuracy']}")
    print(f"Latency ms: {result['latency_ms']}   total {result['total_wall_clock_s']}s")
    print(f"Email: {result['email_fixtures']['E3_redelivery']}, {result['email_fixtures']['E4_no_attachment']}")
    for r in rows:
        mark = "OK " if r["decision_ok"] and r["rules_ok"] and r["po_ok"] is not False else "XX "
        print(f"{mark}{r['seq']:>2} {r['id']:<38} exp={r['expected']:<24} got={r['actual']:<24} failed={','.join(r['failed_rules'])}")
    if not args.keep_db:
        shutil.rmtree(TMP, ignore_errors=True)
    else:
        print("DB kept at", TMP)


if __name__ == "__main__":
    main()
