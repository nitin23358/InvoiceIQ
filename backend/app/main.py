"""InvoiceIQ FastAPI application."""
from __future__ import annotations

import json
import logging
import time
import uuid
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import FileResponse, JSONResponse

from .bootstrap import init_db
from .config import get_settings
from .worker import Worker


class JsonFormatter(logging.Formatter):
    def format(self, record):
        d = {"ts": self.formatTime(record), "level": record.levelname, "logger": record.name, "msg": record.getMessage()}
        for k in ("request_id", "path", "status", "ms"):
            if hasattr(record, k):
                d[k] = getattr(record, k)
        return json.dumps(d)


def _setup_logging():
    h = logging.StreamHandler()
    h.setFormatter(JsonFormatter())
    root = logging.getLogger()
    root.handlers = [h]
    root.setLevel(logging.INFO)
    for noisy in ("RapidOCR", "uvicorn.access", "httpx"):
        logging.getLogger(noisy).setLevel(logging.WARNING)


worker: Worker | None = None


@asynccontextmanager
async def lifespan(app: FastAPI):
    global worker
    _setup_logging()
    s = get_settings()
    init_db()
    if s.ocr_preload:
        from .extraction.text import preload_ocr

        preload_ocr()
    if s.worker_in_process:
        worker = Worker()
        worker.start()
    if s.imap_enabled and s.imap_configured:
        from .ingestion.email_ingest import poller

        poller.start()
    yield
    if worker:
        worker.shutdown(timeout=20)


app = FastAPI(title="InvoiceIQ API", version="1.0.0", lifespan=lifespan,
              description="Intelligent accounts-payable automation: invoice ingestion, extraction, PO matching, "
                          "deterministic validation and explainable decisions.")
settings = get_settings()
app.add_middleware(CORSMiddleware, allow_origins=settings.cors_list, allow_credentials=False,
                   allow_methods=["GET", "POST", "PATCH", "DELETE"], allow_headers=["Authorization", "Content-Type", "X-Client"])
log = logging.getLogger("invoiceiq.http")


@app.middleware("http")
async def request_context(request: Request, call_next):
    rid = request.headers.get("x-request-id") or uuid.uuid4().hex[:12]
    t0 = time.perf_counter()
    try:
        response = await call_next(request)
    except Exception:
        log.exception("unhandled error", extra={"request_id": rid, "path": request.url.path})
        response = JSONResponse({"detail": "Internal server error", "request_id": rid}, status_code=500)
    ms = int((time.perf_counter() - t0) * 1000)
    response.headers["X-Request-ID"] = rid
    response.headers["X-Content-Type-Options"] = "nosniff"
    response.headers["X-Frame-Options"] = "SAMEORIGIN"
    response.headers["Referrer-Policy"] = "no-referrer"
    response.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data: blob:; style-src 'self' 'unsafe-inline'; script-src 'self'; "
        "frame-src 'self' blob:; object-src 'self'; connect-src 'self'; frame-ancestors 'self'")
    if request.url.path.startswith("/api") and "stream" not in request.url.path:
        # never log query strings (may contain tokens)
        log.info("request", extra={"request_id": rid, "path": f"{request.method} {request.url.path}",
                                   "status": response.status_code, "ms": ms})
    return response


from .api import invoices, master, ops, runs  # noqa: E402

app.include_router(master.auth)
app.include_router(master.router)
app.include_router(invoices.router)
app.include_router(runs.router)
app.include_router(ops.router)

# ----------------------------------------------------------------------------- SPA
DIST = Path(settings.frontend_dist)


@app.get("/{full_path:path}", include_in_schema=False)
def spa(full_path: str):
    if full_path.startswith("api/"):
        return JSONResponse({"detail": "Not found"}, status_code=404)
    if not DIST.exists():
        return JSONResponse({"detail": "Frontend not built. Run: cd frontend && npm run build"}, status_code=404)
    candidate = (DIST / full_path).resolve()
    if full_path and DIST.resolve() in candidate.parents and candidate.is_file():
        return FileResponse(candidate)
    return FileResponse(DIST / "index.html")
