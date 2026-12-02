"""Robustness evaluation on RANDOMISED invoices the parser was not developed against.

Each invoice randomly varies: label wording (synonyms not used in the dev templates),
fonts, date formats, block positions, number formatting and (for ~35%) scan degradation.
Measures field-level extraction accuracy only. Seeded, reproducible.

Usage: python scripts/robustness_eval.py [--n 40] [--seed 7]
"""
from __future__ import annotations

import argparse
import io
import json
import random
import sys
import warnings
from decimal import Decimal
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "data"))

from reportlab.lib.pagesizes import A4  # noqa: E402
from reportlab.pdfgen import canvas  # noqa: E402

import generate_dataset as gd  # noqa: E402
from app.extraction.heuristic import extract_heuristic  # noqa: E402
from app.extraction.parsing import norm_invoice_number, norm_token  # noqa: E402
from app.extraction.text import extract_text  # noqa: E402
from app.seed_data import BUYER, PURCHASE_ORDERS, VENDORS  # noqa: E402

W, H = A4
NO_LABELS = ["Invoice No.", "Invoice #", "Bill No.", "Inv No:", "Invoice Number", "Tax Invoice No."]
DATE_LABELS = ["Invoice Date", "Date", "Dated", "Bill Date", "Date of Issue"]
PO_LABELS = ["PO Number", "P.O. No.", "Purchase Order", "Your Order Ref", "Buyer's PO", "PO #"]
TOTAL_LABELS = ["Grand Total", "Total Amount Due", "Amount Payable", "Invoice Total", "Balance Due", "Total Payable"]
SUB_LABELS = ["Sub Total", "Subtotal", "Taxable Value", "Total before tax", "Net Amount"]
FONTS = [("Helvetica", "Helvetica-Bold"), ("Times-Roman", "Times-Bold"), ("Courier", "Courier-Bold")]
DATE_FMTS = ["%d/%m/%Y", "%d-%b-%Y", "%d %B %Y", "%Y-%m-%d", "%d.%m.%Y", "%b %d, %Y"]
HEADS = [["Description", "Qty", "Rate", "Amount"], ["Particulars", "Quantity", "Unit Price", "Total"],
         ["Item", "Qty", "Price", "Line Total"], ["Description of Services", "Units", "Rate", "Value"]]


def money(x: Decimal, style: int) -> str:
    return gd.inr(x) if style == 0 else f"{x:,.2f}"


def make(rng: random.Random, i: int):
    po = rng.choice([p for p in PURCHASE_ORDERS if p.get("currency", "INR") == "INR" and len(p["lines"]) <= 3])
    v = next(x for x in VENDORS if x["code"] == po["vendor"])
    lines = [(ln["description"], int(max(1, ln["quantity"] * Decimal(rng.choice(["0.25", "0.5", "1"])))), ln["unit_price"], ln["tax_rate"]) for ln in po["lines"]]
    sub = sum((Decimal(q) * p for _, q, p, _ in lines), Decimal(0)).quantize(Decimal("0.01"))
    rate = lines[0][3]
    tax = (sub * rate / 100).quantize(Decimal("0.01"))
    total = sub + tax
    number = f"{v['code'][1:]}{rng.choice(['/', '-', ''])}{rng.randint(100, 9999)}{rng.choice(['', '/26', '-A'])}"
    d = gd.D(2026, 11, rng.randint(1, 28))
    font, bold = rng.choice(FONTS)
    mstyle = rng.randint(0, 1)
    buf = io.BytesIO()
    c = canvas.Canvas(buf, pagesize=A4)
    dx, dy = rng.randint(-15, 25), rng.randint(-20, 20)
    left = rng.random() < 0.5
    c.setFont(bold, rng.choice([13, 15, 17]))
    (c.drawString(40 + dx, H - 50 + dy, v["name"]) if left else c.drawRightString(W - 40, H - 50 + dy, v["name"]))
    c.setFont(font, 8)
    for k, a in enumerate(v["address"] + [f"GSTIN: {v['tax_id']}"]):
        (c.drawString(40 + dx, H - 64 + dy - k * 10, a) if left else c.drawRightString(W - 40, H - 64 + dy - k * 10, a))
    c.setFont(bold, 16)
    (c.drawRightString(W - 40, H - 50 + dy, rng.choice(["TAX INVOICE", "INVOICE"])) if left else c.drawString(40 + dx, H - 50 + dy, rng.choice(["TAX INVOICE", "INVOICE"])))
    c.setFont(font, 9)
    kv = [(rng.choice(NO_LABELS), number), (rng.choice(DATE_LABELS), d.strftime(rng.choice(DATE_FMTS))), (rng.choice(PO_LABELS), po["po"])]
    rng.shuffle(kv)
    y = H - 130 + dy
    for lab, val in kv:
        c.drawString(40 + dx if not left else 330, y, f"{lab}{rng.choice([':', ' :', ''])} {val}")
        y -= 13
    c.setFont(bold, 9)
    c.drawString(40 + dx, H - 190, rng.choice(["Bill To:", "Billed To", "Customer:"]))
    c.setFont(font, 9)
    c.drawString(40 + dx, H - 202, BUYER["name"])
    c.drawString(40 + dx, H - 213, f"GSTIN: {BUYER['tax_id']}")
    head = rng.choice(HEADS)
    xs = [40, 330, 420, W - 40]
    y = H - 250
    c.setFont(bold, 9)
    for (hd, x), al in zip(zip(head, xs), "lrrr"):
        (c.drawString if al == "l" else c.drawRightString)(x, y, hd)
    c.setFont(font, 9)
    y -= 16
    for desc, q, p, _ in lines:
        c.drawString(40, y, desc[:48])
        c.drawRightString(330, y, str(q))
        c.drawRightString(420, y, money(p, mstyle))
        c.drawRightString(W - 40, y, money(Decimal(q) * p, mstyle))
        y -= 14
    y -= 10
    intra = v["tax_id"][:2] == BUYER["tax_id"][:2]
    rows = [(rng.choice(SUB_LABELS), sub)]
    if intra:
        half = (tax / 2).quantize(Decimal("0.01"))
        rows += [(f"CGST @ {(rate / 2).normalize()}%", half), (f"SGST @ {(rate / 2).normalize()}%", tax - half)]
    else:
        rows += [(f"IGST @ {rate.normalize()}%", tax)]
    for lab, amt in rows:
        c.drawString(360, y, lab)
        c.drawRightString(W - 40, y, money(amt, mstyle))
        y -= 13
    c.setFont(bold, 10)
    c.drawString(360, y - 3, rng.choice(TOTAL_LABELS))
    c.drawRightString(W - 40, y - 3, f"{rng.choice(['INR ', 'Rs. ', ''])}{money(total, mstyle)}")
    c.showPage()
    c.save()
    pdf = buf.getvalue()
    scanned = rng.random() < 0.35
    if scanned:
        pdf, _ = gd.scanned(pdf, dict(angle=rng.uniform(-2.5, 2.5), noise=rng.uniform(6, 16), blur=rng.uniform(0.2, 0.8),
                                      quality=rng.randint(45, 75), dpi=rng.choice([130, 150, 170])))
    exp = {"invoice_number": number, "invoice_date": d.isoformat(), "po_number": po["po"], "subtotal": str(sub),
           "tax_amount": str(tax), "total_amount": str(total), "vendor_name": v["name"]}
    return pdf, exp, scanned


def ok(f, e, g):
    if g in (None, ""):
        return False
    if f in ("subtotal", "tax_amount", "total_amount"):
        return Decimal(str(e)) == Decimal(str(g))
    if f == "invoice_number":
        return norm_invoice_number(e) == norm_invoice_number(g)
    if f == "vendor_name":
        return norm_token(e) in norm_token(g) or norm_token(g) in norm_token(e)
    return norm_token(e) == norm_token(g)


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--n", type=int, default=40)
    ap.add_argument("--seed", type=int, default=7)
    args = ap.parse_args()
    rng = random.Random(args.seed)
    fields = ["invoice_number", "invoice_date", "po_number", "subtotal", "tax_amount", "total_amount", "vendor_name"]
    hits = {f: {"native": [0, 0], "scanned": [0, 0]} for f in fields}
    perfect = {"native": [0, 0], "scanned": [0, 0]}
    misses = []
    for i in range(args.n):
        pdf, exp, scanned = make(rng, i)
        kind = "scanned" if scanned else "native"
        r = extract_heuristic(extract_text(pdf, "application/pdf"))
        allok = True
        for f in fields:
            good = ok(f, exp[f], r.value(f))
            hits[f][kind][0] += good
            hits[f][kind][1] += 1
            if not good:
                allok = False
                misses.append({"doc": i, "kind": kind, "field": f, "expected": exp[f], "got": r.value(f)})
        perfect[kind][0] += allok
        perfect[kind][1] += 1
    print(f"Randomised robustness set: n={args.n}, seed={args.seed}")
    for f in fields:
        n, s = hits[f]["native"], hits[f]["scanned"]
        tot = n[0] + s[0], n[1] + s[1]
        print(f"  {f:<15} {tot[0]}/{tot[1]} ({100 * tot[0] / tot[1]:.0f}%)   native {n[0]}/{n[1]}   scanned {s[0]}/{s[1]}")
    print(f"  all fields correct: native {perfect['native'][0]}/{perfect['native'][1]}, scanned {perfect['scanned'][0]}/{perfect['scanned'][1]}")
    out = ROOT / "docs" / "robustness_results.json"
    out.write_text(json.dumps({"n": args.n, "seed": args.seed, "fields": hits, "perfect": perfect, "misses": misses}, indent=2))
    for m in misses[:25]:
        print("   miss:", m)


if __name__ == "__main__":
    main()
