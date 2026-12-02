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
