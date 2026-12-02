# Performance Evaluation and Scaling

## Measured results (this machine)

Environment: Windows 11, 12 logical CPUs, Python 3.13, SQLite WAL, CPU-only OCR (RapidOCR / ONNX Runtime), no LLM. Script: `scripts/benchmark.py` (isolated DB, real worker threads). Measured 2026-12-02.

| Run | Documents | Threads | Wall clock | Throughput | Per invoice |
|---|---|---|---|---|---|
| Mixed | 60 native + 6 scanned | 2 | 31.5 s | **126 / min** | native mean 190 ms (max 297); scanned mean **7.7 s** (max 11.2 s) |
| Native only | 60 native | 4 | 6.1 s | **587 / min** | mean 343 ms (max 1.27 s; SQLite write contention) |

From the 50-document evaluation (`scripts/evaluate.py`, 2 workers, sequential submission): end-to-end processing time p50 **70 ms**, p90 **3.1 s**, max **10.9 s** (rotated scan: four orientation passes). Technical failures: 0.

Interpretation:
- Native PDFs are dominated by DB writes (events and rule results), not parsing (~10–25 ms).
- **OCR is the bottleneck**: ~3–8 s per scanned page on CPU. The OCR engine is serialised by a process-level lock (thread-safety of the ONNX session was not verified), so OCR throughput is about 8–20 pages/min per process regardless of thread count.
- With Claude configured, add one API round-trip per invoice (typically several seconds; not measured here, since no key was available).

## Capacity: design targets (estimates, not load-tested)

| Volume | Peak (assume 3× average in 4 business hours) | Expected bottleneck | Architecture |
|---|---|---|---|
| **100 / day** | ~1 / min | none | Current single container, SQLite. Measured headroom > 100×. |
| **1,000 / day** | ~12 / min; if 30% scanned → ~4 OCR pages/min | OCR within one process (OK); SQLite writes (OK) | Current container with 2–4 worker threads. Back up SQLite. |
| **10,000 / day** | ~125 / min; 30% scanned → ~40 OCR pages/min | OCR CPU; SQLite single-writer; in-process rate limiter | PostgreSQL (`FOR UPDATE SKIP LOCKED` job claim), worker processes split out (4–8 × 2 vCPU for OCR), object storage, Redis rate limiting, LLM concurrency limits/batching |

These targets are architectural reasoning from the measured unit costs above. Only the rows in "Measured results" have been tested.

## Scaling strategy (roadmap)

1. **Split roles**: `uvicorn app.main:app` with `WORKER_IN_PROCESS=false` for the API, and N × `python -m app.worker` processes. Already supported.
2. **PostgreSQL**: change `DATABASE_URL`; add Alembic migrations; switch the claim to `SKIP LOCKED`; use a connection pool (SQLAlchemy QueuePool).
3. **OCR pool**: one OCR process per core (or GPU inference); route only image pages; cache OCR results by page hash.
4. **Object storage** (S3/GCS) behind `LocalStorage`; signed URLs for the document viewer.
5. **LLM cost/latency**: call Claude only when the layout parser's quality score is below threshold or fields conflict; use prompt caching for the system prompt and the Batches API for back-office re-processing.
6. **Observability**: JSON logs with request/correlation IDs exist now; add Prometheus metrics (stage durations, queue depth, decision mix) and OpenTelemetry traces per run.

## Cost per invoice

- Without LLM: CPU only (~0.2 s native, ~8 s per scanned page).
- With Claude Opus 5.5 ($4 / $20 per M input/output tokens): a typical one-page invoice is ~1.5–3k input and ~1k output tokens, so **~$0.03 per invoice (estimate)**. The actual per-invoice cost is computed from API `usage` and stored in `invoices.llm_cost_usd` (shown on the dashboard).
