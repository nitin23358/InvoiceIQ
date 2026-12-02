"""Randomised end-to-end DECISION test with an independent oracle.

Creates random purchase orders, bills them with random layouts, and injects a known billing error into about
half of the invoices. The oracle is the injected error, not the rules engine. Everything goes through the real
intake -> queue -> concurrent workers. Afterwards the PO ledger is checked for consistency.

Reports:  unsafe approvals (an injected error was approved automatically - must be 0)
          unnecessary holds (a correct invoice was not approved)
          ledger violations (must be 0)

Usage: python scripts/decision_fuzz.py [--n 200] [--seed 1] [--threads 4]
"""
from __future__ import annotations

import argparse
import os
import random
import shutil
import sys
import tempfile
import time
import warnings
from collections import Counter
from datetime import date, timedelta
from decimal import Decimal
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="invoiceiq-fuzz-"))
os.environ.update(DATABASE_URL=f"sqlite:///{(TMP / 'fuzz.db').as_posix()}", STORAGE_DIR=str(TMP / "storage"), EMAIL_MODE="sandbox",
                  JOB_BACKOFF_S="0", EXTRACTION_MODE="heuristic")
sys.path[:0] = [str(ROOT / "backend"), str(ROOT / "data")]

import generate_dataset as gd  # noqa: E402
from sqlalchemy import func, select  # noqa: E402

from app.bootstrap import init_db  # noqa: E402
from app.db import SessionLocal, engine  # noqa: E402
from app.extraction.parsing import norm_token  # noqa: E402
from app.ingestion.intake import create_invoice  # noqa: E402
from app.models import Invoice, Job, POCommitment, POLine, PurchaseOrder, RuleResult, Vendor  # noqa: E402
from app.worker import Worker  # noqa: E402

GOODS = ["Steel bracket 40mm", "Nitrile gloves box", "Industrial adhesive 500ml", "LED tube light 20W", "Safety goggles clear",
         "Pallet wrap roll", "Hydraulic hose 2m", "Office desk lamp", "Network cable Cat6 10m", "Paint thinner 5 litre", "Drill bit set",
         "Whiteboard marker pack", "Wall clock analog", "Extension board 6 way", "Packing tape brown", "Air filter element"]
TAX = ["0", "5", "12", "18"]
ERRORS = ["price", "quantity", "tax_rate", "freight", "wrong_item", "bank", "total_up", "duplicate", "other_vendors_po", "over_balance"]


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=200)
    ap.add_argument("--seed", type=int, default=1)
    ap.add_argument("--threads", type=int, default=4)
    a = ap.parse_args()
    rnd = random.Random(a.seed)
    init_db()
    vendors = [c for c in gd.VEND if gd.VEND[c]["status"] == "APPROVED" and gd.VEND[c]["currency"] == "INR"]
    pos = []
    with SessionLocal() as db:
        vid = dict(db.execute(select(Vendor.vendor_code, Vendor.id)).all())
        for i in range(max(a.n // 2, 10)):
            v = rnd.choice(vendors)
            rate = rnd.choice(TAX)
            lines = [dict(code=f"FZ-{i:03d}{k}", desc=d, qty=rnd.randint(10, 200), price=Decimal(rnd.randint(500, 50000)) / 100, tax=rate)
                     for k, d in enumerate(rnd.sample(GOODS, rnd.randint(1, 4)))]
            total = gd.q2(sum(l["qty"] * l["price"] * (1 + Decimal(l["tax"]) / 100) for l in lines))
            no = f"PO-2026-{5000 + i}"
            po = PurchaseOrder(po_number=no, po_number_norm=norm_token(no), vendor_id=vid[v], currency="INR", status="OPEN", description="fuzz",
                               issue_date=date(2026, 9, 1), expiry_date=date(2027, 6, 30), total_amount=total, committed_amount=Decimal(0))
            po.lines = [POLine(line_no=k + 1, item_code=l["code"], description=l["desc"], quantity=Decimal(l["qty"]), unit_price=l["price"],
                               tax_rate=Decimal(l["tax"]), invoiced_quantity=Decimal(0)) for k, l in enumerate(lines)]
            db.add(po)
            pos.append(dict(no=no, vendor=v, lines=lines, left=[l["qty"] for l in lines]))
        db.commit()

    cases, good = [], []
    for i in range(a.n):
        p = rnd.choice(pos)
        err = rnd.choice(ERRORS) if rnd.random() < 0.5 else None
        number = f"{rnd.choice(['INV', 'B', 'FZ'])}/{26000 + i * 37}"
        tpl = rnd.choice(["classic", "modern", "holdout"])
        kw = dict(template=tpl, vendor=p["vendor"], number=number, date=date(2026, 10, 1) + timedelta(days=rnd.randint(0, 60)), due=None, po=p["no"])
        picks = [k for k in range(len(p["lines"])) if p["left"][k] >= 4]
        if not picks:
            continue
        picks = rnd.sample(picks, rnd.randint(1, len(picks)))
        qty = {k: rnd.randint(1, max(1, p["left"][k] // 2)) for k in picks}
        ls = [dict(code=p["lines"][k]["code"], desc=p["lines"][k]["desc"], qty=qty[k], price=p["lines"][k]["price"], tax=p["lines"][k]["tax"]) for k in picks]
        if err == "duplicate" and not good:
            err = None
        if err == "price":
            ls[0]["price"] = gd.q2(ls[0]["price"] * Decimal(str(rnd.uniform(1.05, 1.6))))
        elif err == "quantity":
            ls[0]["qty"] = p["lines"][picks[0]]["qty"] + rnd.randint(1, 20)
        elif err == "tax_rate":
            if max(Decimal(l["qty"]) * l["price"] for l in ls) < 500:
                err = None
            else:
                for l in ls:
                    l["tax"] = str(int(l["tax"]) + 10)
        elif err == "freight":
            kw["shipping"] = str(max(500, int(sum(l["qty"] * l["price"] for l in ls) / 5)))
        elif err == "wrong_item":
            ls = [dict(code="", desc="Annual club membership and hospitality", qty=1, price=gd.q2(sum(l["qty"] * l["price"] for l in ls)), tax=ls[0]["tax"])]
        elif err == "bank":
            kw["template"] = rnd.choice(["classic", "modern"])  # the holdout layout always prints the account on file
            kw["bank_override"] = str(rnd.randint(10**11, 10**12 - 1))
        elif err == "total_up":
            probe = gd.Inv(lines=ls, **kw)
            kw["total_printed"] = probe.total + rnd.randint(50, 900)
        elif err == "over_balance":
            ls = [dict(code=l["code"], desc=l["desc"], qty=l["qty"] + 1, price=l["price"], tax=l["tax"]) for l in p["lines"]]
        elif err == "other_vendors_po":
            kw["vendor"] = rnd.choice([v for v in vendors if v != p["vendor"]])
        if err == "duplicate":  # same bill again: new layout, different number punctuation
            g = rnd.choice(good)
            kw = dict(g["kw"], template=rnd.choice(["classic", "modern", "holdout"]), number=g["kw"]["number"].replace("/", rnd.choice(["-", "", " / "])))
            ls = g["lines"]
        pdf = gd.render_pdf(gd.Inv(lines=ls, **kw))
        cases.append(dict(err=err, pdf=pdf, number=number, tpl=kw["template"]))
        if err is None:
            for k in picks:
                p["left"][k] -= qty[k]
            good.append(dict(kw=kw, lines=ls))

    t0 = time.perf_counter()
    with SessionLocal() as db:
        for c in cases:
            inv, _ = create_invoice(db, f"{c['number'].replace('/', '_')}_{c['err']}.pdf", c["pdf"], "API", "fuzz")
            db.commit()
            c["id"] = inv.id
    w = Worker(threads=a.threads)
    w.start()
    while True:
        with SessionLocal() as db:
            if not db.scalar(select(func.count(Job.id)).where(Job.status.in_(["PENDING", "RUNNING"]))):
                break
        time.sleep(0.3)
    w.shutdown()

    unsafe, holds, caught, violations = [], [], Counter(), []
    with SessionLocal() as db:
        for c in cases:
            inv = db.get(Invoice, c["id"])
            codes = sorted(db.scalars(select(RuleResult.code).where(RuleResult.run_id == inv.latest_run_id, RuleResult.outcome == "FAIL")).all())
            row = (inv.id, c["err"], c["tpl"], inv.decision or inv.processing_status, codes, (inv.decision_summary or "")[:170])
            if c["err"] and c["err"] != "duplicate":
                (unsafe.append(row) if inv.decision == "APPROVED" else caught.update([c["err"]]))
            elif c["err"] is None and inv.decision != "APPROVED":
                holds.append(row)
        # duplicates: which copy is approved depends on scheduling; only one live approval per vendor + number may exist
        seen = Counter()
        for inv in db.scalars(select(Invoice)).all():
            if inv.effective_decision == "APPROVED":
                seen[(inv.vendor_id, inv.invoice_number_norm)] += 1
        violations += [f"paid twice: {k}" for k, n in seen.items() if n > 1]
        for po in db.scalars(select(PurchaseOrder)).all():
            if po.status != "OPEN":
                continue
            led = sum(db.scalars(select(POCommitment.amount).where(POCommitment.po_id == po.id, POCommitment.status == "ACTIVE")).all(), Decimal(0))
            if led != po.committed_amount:
                violations.append(f"{po.po_number}: ledger {led} != committed {po.committed_amount}")
            if po.committed_amount > po.total_amount + min(po.total_amount / 100, Decimal(1000)) + Decimal("0.01"):
                violations.append(f"{po.po_number}: over-committed {po.committed_amount} > {po.total_amount}")
            violations += [f"{po.po_number} line {l.line_no}: invoiced {l.invoiced_quantity} > {l.quantity}" for l in po.lines
                           if l.invoiced_quantity > l.quantity]
    clean = sum(1 for c in cases if c["err"] is None)
    bad = sum(1 for c in cases if c["err"] and c["err"] != "duplicate")
    print(f"seed {a.seed}: {len(cases)} invoices, {a.threads} workers, {time.perf_counter() - t0:.0f}s")
    print(f"injected errors: {bad} + {sum(1 for c in cases if c['err'] == 'duplicate')} duplicates   caught by type: {dict(caught)}")
    print(f"UNSAFE APPROVALS: {len(unsafe)}   UNNECESSARY HOLDS: {len(holds)}/{clean}   LEDGER VIOLATIONS: {len(violations)}")
    for label, rows in (("unsafe", unsafe), ("hold", holds[:12]), ("violation", violations)):
        for r in rows:
            print(f"  {label}: {r}")
    engine.dispose()
    shutil.rmtree(TMP, ignore_errors=True)
    sys.exit(1 if unsafe or violations else 0)


if __name__ == "__main__":
    main()
