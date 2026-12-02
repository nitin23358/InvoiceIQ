"""Throughput benchmark on an isolated DB: N native + M scanned invoices processed by the
real worker with T threads. Prints measured wall-clock throughput (this machine only).

Usage: python scripts/benchmark.py [--native 60] [--scanned 6] [--threads 2]
"""
from __future__ import annotations

import argparse
import os
import shutil
import sys
import tempfile
import time
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
ROOT = Path(__file__).resolve().parent.parent
TMP = Path(tempfile.mkdtemp(prefix="invoiceiq-bench-"))
os.environ["DATABASE_URL"] = f"sqlite:///{(TMP / 'b.db').as_posix()}"
os.environ["STORAGE_DIR"] = str(TMP / "s")
sys.path.insert(0, str(ROOT / "backend"))
sys.path.insert(0, str(ROOT / "data"))

from sqlalchemy import func, select  # noqa: E402

import generate_dataset as gd  # noqa: E402
from app.bootstrap import init_db  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.ingestion.intake import create_invoice  # noqa: E402
from app.models import Invoice, Job  # noqa: E402
from app.worker import Worker  # noqa: E402


def main():
    ap = argparse.ArgumentParser()
    ap.add_argument("--native", type=int, default=60)
    ap.add_argument("--scanned", type=int, default=6)
    ap.add_argument("--threads", type=int, default=2)
    a = ap.parse_args()
    init_db()
    docs = []
    for i in range(a.native):
        inv = gd.Inv(template=["classic", "modern", "bundled"][i % 3], vendor="V001", number=f"BENCH/{i:05d}", date=gd.D(2026, 11, 20),
                     due=None, po="PO-2026-0101", lines=[gd.L("PO-2026-0101", "SOS-A4-75", qty=1)])
        docs.append((f"n{i}.pdf", gd.render_pdf(inv)))
    for i in range(a.scanned):
        inv = gd.Inv(template="classic", vendor="V001", number=f"BSCAN/{i:04d}", date=gd.D(2026, 11, 20), due=None, po="PO-2026-0101",
                     lines=[gd.L("PO-2026-0101", "SOS-PN-10", qty=1)])
        pdf, _ = gd.scanned(gd.render_pdf(inv), dict(angle=1.0, noise=8, blur=0.3, quality=65, dpi=150))
        docs.append((f"s{i}.pdf", pdf))
    with SessionLocal() as db:
        for name, data in docs:
            create_invoice(db, name, data, "API", "bench")
        db.commit()
    w = Worker(threads=a.threads)
    t0 = time.perf_counter()
    w.start()
    while True:
        with SessionLocal() as db:
            left = db.scalar(select(func.count(Job.id)).where(Job.status.in_(["PENDING", "RUNNING"])))
        if not left:
            break
        time.sleep(0.25)
    wall = time.perf_counter() - t0
    w.shutdown()
    with SessionLocal() as db:
        ms_native = [i.processing_ms for i in db.scalars(select(Invoice).where(Invoice.ocr_used.is_(False))).all() if i.processing_ms]
        ms_ocr = [i.processing_ms for i in db.scalars(select(Invoice).where(Invoice.ocr_used.is_(True))).all() if i.processing_ms]
        failed = db.scalar(select(func.count(Invoice.id)).where(Invoice.processing_status == "FAILED"))
    n = len(docs)
    print(f"documents={n} (native {a.native}, scanned {a.scanned}) threads={a.threads}")
    print(f"wall clock {wall:.1f}s  ->  {n / wall * 60:.0f} invoices/min  ({n / wall * 3600 * 8:.0f} per 8h day, this mix)")
    if ms_native:
        print(f"native per-invoice: mean {sum(ms_native) / len(ms_native):.0f} ms, max {max(ms_native)} ms")
    if ms_ocr:
        print(f"scanned per-invoice: mean {sum(ms_ocr) / len(ms_ocr):.0f} ms, max {max(ms_ocr)} ms")
    print(f"technical failures: {failed}")
    shutil.rmtree(TMP, ignore_errors=True)


if __name__ == "__main__":
    main()
