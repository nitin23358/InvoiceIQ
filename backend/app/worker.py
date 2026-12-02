"""Durable DB-backed job queue worker.

* Jobs are claimed atomically (conditional UPDATE), so several worker threads or
  processes can run safely against the same database.
* Failures are retried with exponential backoff up to ``max_attempts``.
* Running jobs are heart-beaten. Jobs whose worker died are recovered: immediately at start-up on SQLite
  (single-node, so nobody else can own them), otherwise once the heartbeat is ``job_stale_after_s`` old.
  A document that kills its worker ``max_attempts`` times is failed instead of being retried for ever.

Run standalone with:  python -m app.worker
"""
from __future__ import annotations

import logging
import os
import socket
import threading
import time
import traceback
from datetime import timedelta

from sqlalchemy import or_, select, update
from sqlalchemy.exc import OperationalError

from .config import get_settings
from .db import SessionLocal
from .engine.pipeline import TransientError, run_pipeline
from .ingestion.intake import emit
from .models import Invoice, Job, ProcessingRun, utcnow

log = logging.getLogger("invoiceiq.worker")


def recover_stale_jobs(include_fresh: bool = False) -> int:
    cond = [Job.status == "RUNNING"]
    if not include_fresh:
        cond.append(Job.locked_at < utcnow() - timedelta(seconds=get_settings().job_stale_after_s))
    n = 0
    with SessionLocal() as db:
        for job in db.scalars(select(Job).where(*cond)).all():
            res = db.execute(update(Job).where(Job.id == job.id, Job.status == "RUNNING", Job.locked_at == job.locked_at)
                             .values(status="PENDING", locked_by=None, locked_at=None, last_error="Recovered after worker interruption"))
            if res.rowcount != 1:  # another worker recovered or finished it
                db.rollback()
                continue
            db.refresh(job)
            run = db.get(ProcessingRun, job.run_id)
            if job.attempts >= job.max_attempts:
                _fail(db, job, run, "The worker process stopped unexpectedly every time it processed this document")
            else:
                run.status = "QUEUED"
                emit(db, run, run.current_stage or "QUEUED", "RETRYING", "The worker was interrupted; processing restarts", None, "warn")
            db.commit()
            n += 1
    return n


def _fail(db, job: Job, run: ProcessingRun, err: str, trace: str = "") -> None:
    """Final technical failure: never a business rejection."""
    inv = db.get(Invoice, run.invoice_id)
    job.status = "FAILED"
    job.last_error = err[:2000]
    run.status = "FAILED"
    run.error = err[:2000]
    run.finished_at = utcnow()
    inv.processing_status = "FAILED"
    inv.decision_summary = f"Technical processing failure after {job.attempts} attempt(s): {err.split(':')[0]}"
    inv.next_action = f"Retry processing from the invoice page; if it fails again, check the logs (correlation id {run.correlation_id})."
    inv.decision_detail = {"category": "TECHNICAL_FAILURE", "error": err[:500], "trace": trace[-1500:]}
    emit(db, run, "FAILED", "FAILED", f"Processing failed after {job.attempts} attempt(s): {err[:300]}",
         {"error": err[:500], "category": "TECHNICAL_FAILURE", "retryable": True}, "error")


def claim_job(worker_id: str) -> int | None:
    with SessionLocal() as db:
        now = utcnow()
        candidates = db.scalars(select(Job.id).where(Job.status == "PENDING", Job.available_at <= now)
                                .order_by(Job.available_at, Job.id).limit(5)).all()
        for jid in candidates:
            res = db.execute(update(Job).where(Job.id == jid, Job.status == "PENDING")
                             .values(status="RUNNING", locked_by=worker_id, locked_at=now, attempts=Job.attempts + 1))
            db.commit()
            if res.rowcount == 1:
                return jid
    return None


def process_job(job_id: int, worker_id: str) -> None:
    with SessionLocal() as db:
        job = db.get(Job, job_id)
        run_id = job.run_id
        try:
            run_pipeline(db, run_id)
            job = db.get(Job, job_id)
            job.status = "DONE"
            job.locked_by = None
            db.commit()
        except Exception as exc:  # retry / fail
            db.rollback()
            job = db.get(Job, job_id)
            run = db.get(ProcessingRun, run_id)
            transient = isinstance(exc, (TransientError, OperationalError, TimeoutError, ConnectionError))
            err = f"{type(exc).__name__}: {exc}"
            job.last_error = err[:2000]
            log.warning("job %s run %s failed (attempt %s/%s): %s", job_id, run_id, job.attempts, job.max_attempts, err)
            if job.attempts < job.max_attempts:
                delay = get_settings().job_backoff_s * 2 ** (job.attempts - 1) * (1 if transient else 2)
                job.status = "PENDING"
                job.available_at = utcnow() + timedelta(seconds=delay)
                job.locked_by = None
                run.status = "QUEUED"
                emit(db, run, run.current_stage or "QUEUED", "RETRYING",
                     f"Attempt {job.attempts} failed ({type(exc).__name__}); retrying in {delay:.0f}s",
                     {"error": err[:500], "attempt": job.attempts, "max_attempts": job.max_attempts, "transient": transient}, "warn")
            else:
                _fail(db, job, run, err, traceback.format_exc())
            db.commit()


class Worker:
    def __init__(self, threads: int | None = None):
        self.threads = threads or get_settings().worker_threads
        self.stop = threading.Event()
        self._threads: list[threading.Thread] = []
        self.active: set[int] = set()
        self.host = f"{socket.gethostname()}:{os.getpid()}"

    def _loop(self, n: int):
        wid = f"{self.host}:t{n}"
        while not self.stop.is_set():
            try:
                jid = claim_job(wid)
            except OperationalError:
                jid = None
            if jid is None:
                self.stop.wait(0.5)
                continue
            self.active.add(jid)
            try:
                process_job(jid, wid)
            except Exception:  # never let a worker thread die
                log.exception("worker loop error")
            finally:
                self.active.discard(jid)

    def _maintain(self):
        """Heartbeat for running jobs + recovery of jobs whose worker died."""
        while not self.stop.wait(max(1.0, min(30.0, get_settings().job_stale_after_s / 4))):
            try:
                if ids := list(self.active):
                    with SessionLocal() as db:
                        db.execute(update(Job).where(Job.id.in_(ids), Job.status == "RUNNING").values(locked_at=utcnow()))
                        db.commit()
                recover_stale_jobs()
            except Exception:
                log.exception("worker maintenance error")

    def start(self):
        recover_stale_jobs(include_fresh=get_settings().is_sqlite)
        threading.Thread(target=self._maintain, name="invoiceiq-maintenance", daemon=True).start()
        for n in range(self.threads):
            t = threading.Thread(target=self._loop, args=(n,), name=f"invoiceiq-worker-{n}", daemon=True)
            t.start()
            self._threads.append(t)
        log.info("worker started with %s thread(s)", self.threads)

    def shutdown(self, timeout: float = 30):
        """Graceful shutdown: stop claiming new jobs; let running jobs finish."""
        self.stop.set()
        for t in self._threads:
            t.join(timeout=timeout)


def drain(max_seconds: float = 600) -> None:
    """Process all pending jobs synchronously (tests / scripts)."""
    deadline = time.time() + max_seconds
    while time.time() < deadline:
        jid = claim_job("drain")
        if jid is None:
            with SessionLocal() as db:
                pending = db.scalar(select(Job.id).where(or_(Job.status == "PENDING", Job.status == "RUNNING")).limit(1))
            if pending is None:
                return
            time.sleep(0.2)
            continue
        process_job(jid, "drain")


if __name__ == "__main__":  # pragma: no cover
    logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s %(message)s")
    from .bootstrap import init_db

    init_db()
    w = Worker()
    w.start()
    try:
        while True:
            time.sleep(1)
    except KeyboardInterrupt:
        w.shutdown()
