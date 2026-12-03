"""Settings used by the hosted demo (Dockerfile, render.yaml)."""
from __future__ import annotations

import fitz
import pytest

from app.bootstrap import init_db
from app.config import get_settings
from app.db import SessionLocal
from app.extraction import text as T
from app.models import User
from app.security import hash_password


def _login(client, pw):
    return client.post("/api/auth/login", json={"email": "admin@invoiceiq.demo", "password": pw}).status_code


def test_private_admin_password_replaces_and_hides_the_published_one(client, monkeypatch):
    assert any(a["role"] == "admin" for a in client.get("/api/auth/demo-accounts").json())
    monkeypatch.setattr(get_settings(), "admin_password", "a-private-password")
    try:
        init_db()  # also applies to a database that already exists
        assert _login(client, "Admin@123") == 401
        assert _login(client, "a-private-password") == 200
        assert {a["role"] for a in client.get("/api/auth/demo-accounts").json()} == {"ap_manager", "ap_clerk", "viewer"}
    finally:
        with SessionLocal() as db:
            db.query(User).filter_by(email="admin@invoiceiq.demo").one().password_hash = hash_password("Admin@123")
            db.commit()


def test_oversized_pdf_page_is_rendered_at_a_bounded_size():
    doc = fitz.open()
    doc.new_page(width=595, height=842)
    doc.new_page(width=14000, height=9000)
    assert T.render_page(doc[0], 200).height == doc[0].get_pixmap(dpi=200).height  # normal pages keep their full resolution
    assert max(T.render_page(doc[1], 200).width, T.render_page(doc[1], 110).width) <= T.MAX_RENDER_SIDE


@pytest.mark.parametrize("threads,side,expected", [(0, 0, None), (1, 1280, {
    "EngineConfig.onnxruntime.intra_op_num_threads": 1, "EngineConfig.onnxruntime.inter_op_num_threads": 1,
    "Det.limit_type": "max", "Det.limit_side_len": 1280})])
def test_ocr_memory_settings_reach_the_engine(monkeypatch, threads, side, expected):
    import rapidocr

    seen = []
    monkeypatch.setattr(rapidocr, "RapidOCR", lambda params=None: seen.append(params) or object())
    monkeypatch.setattr(T, "_ocr_engine", None)
    monkeypatch.setattr(get_settings(), "ocr_threads", threads)
    monkeypatch.setattr(get_settings(), "ocr_det_max_side", side)
    T._get_ocr()
    assert seen == [expected]


def test_pages_are_split_between_text_lines():
    import numpy as np

    page = np.full((1200, 400), 255, np.uint8)
    for y in range(20, 1180, 40):  # 24-pixel text lines with 16-pixel gaps
        page[y:y + 24, 50:350] = 0
    cuts = T._split_rows(page, 3)
    assert cuts[0] == 0 and cuts[-1] == 1200 and len(cuts) == 4
    for c in cuts[1:-1]:
        assert (page[c - 2:c + 2] == 255).all()


def test_scan_read_in_strips_gives_the_same_decision_data(monkeypatch):
    from .conftest import DATA

    monkeypatch.setattr(get_settings(), "ocr_det_max_side", 1280)
    monkeypatch.setattr(get_settings(), "ocr_strips", 3)
    monkeypatch.setattr(T, "_ocr_engine", None)
    doc = T.extract_text((DATA / "invoices" / "07_metro_scanned_inconsistent.pdf").read_bytes(), "application/pdf")
    T._ocr_engine = None
    for expected in ("MEC/1187/26", "PO-2026-0117", "1,54,850.00"):
        assert expected in doc.text
    ys = [r.bbox[1] for r in doc.rows]
    assert ys == sorted(ys) and max(ys) <= 1  # positions are page positions, not strip positions
