"""Workflow runs and real-time event streaming (Server-Sent Events over persisted events)."""
from __future__ import annotations

import asyncio
import json

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session

from ..db import SessionLocal, get_db
from ..models import Invoice, ProcessingRun, WorkflowEvent
from ..security import require
from . import serializers as S

router = APIRouter(prefix="/api/runs", tags=["runs"])
TERMINAL = {"COMPLETED", "FAILED"}


@router.get("")
def list_runs(limit: int = 30, active: bool = False, user=Depends(require("read")), db: Session = Depends(get_db)):
    q = select(ProcessingRun).order_by(ProcessingRun.id.desc()).limit(min(limit, 200))
    if active:
        q = q.where(ProcessingRun.status.in_(["QUEUED", "RUNNING"]))
    runs = db.scalars(q).all()
    out = []
    for r in runs:
        inv = db.get(Invoice, r.invoice_id)
        out.append({**S.run_row(r), "invoice": S.invoice_row(inv)})
    return out


@router.get("/{run_id}")
def get_run(run_id: int, user=Depends(require("read")), db: Session = Depends(get_db)):
    run = db.get(ProcessingRun, run_id)
    if run is None:
        raise HTTPException(404, "Run not found")
    events = db.scalars(select(WorkflowEvent).where(WorkflowEvent.run_id == run_id).order_by(WorkflowEvent.seq)).all()
    inv = db.get(Invoice, run.invoice_id)
    return {**S.run_row(run), "events": [S.event_row(e) for e in events], "invoice": S.invoice_row(inv)}


@router.get("/{run_id}/stream")
async def stream_run(run_id: int, request: Request, user=Depends(require("read"))):
    """SSE stream of workflow events. Events come from the database (written by the worker as
    each stage actually starts/finishes); the stream ends when the run reaches a terminal state."""
    with SessionLocal() as db:
        if db.get(ProcessingRun, run_id) is None:
            raise HTTPException(404, "Run not found")

    async def gen():
        last_seq = int(h) if (h := request.headers.get("last-event-id") or "").isdigit() else 0
        idle = 0
        while True:
            if await request.is_disconnected():
                return
            with SessionLocal() as db:
                events = db.scalars(select(WorkflowEvent).where(WorkflowEvent.run_id == run_id, WorkflowEvent.seq > last_seq)
                                    .order_by(WorkflowEvent.seq)).all()
                run = db.get(ProcessingRun, run_id)
                if run is None:  # deleted by a demo reset
                    return
                status = run.status
                payload_run = S.run_row(run)
            for e in events:
                last_seq = e.seq
                yield f"id: {e.seq}\nevent: stage\ndata: {json.dumps(S.event_row(e), default=str)}\n\n"
            if events:
                idle = 0
                yield f"event: run\ndata: {json.dumps(payload_run, default=str)}\n\n"
            if status in TERMINAL and not events:
                yield f"event: done\ndata: {json.dumps(payload_run, default=str)}\n\n"
                return
            idle += 1
            if idle % 50 == 0:
                yield ": keep-alive\n\n"
            if idle > 3000:  # ~10 minutes safety cap
                return
            await asyncio.sleep(0.2)

    return StreamingResponse(gen(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no", "Connection": "keep-alive"})
