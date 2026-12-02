"""Test fixtures: isolated SQLite DB + storage in a temp dir, synchronous job draining."""
from __future__ import annotations

import os
import shutil
import sys
import tempfile
import warnings
from pathlib import Path

warnings.filterwarnings("ignore")
_TMP = Path(tempfile.mkdtemp(prefix="invoiceiq-test-"))
os.environ.update({
    "DATABASE_URL": f"sqlite:///{(_TMP / 'test.db').as_posix()}",
    "STORAGE_DIR": str(_TMP / "storage"),
    "WORKER_IN_PROCESS": "false",
    "EMAIL_MODE": "sandbox",
    "JOB_BACKOFF_S": "0",
    "JOB_MAX_ATTEMPTS": "3",
    "LOGIN_RATE_PER_MINUTE": "1000",
    "UPLOAD_RATE_PER_MINUTE": "100000",
    "EXTRACTION_MODE": "auto",
    "ANTHROPIC_API_KEY": "",
    "IMAP_ENABLED": "false",
})
os.environ.pop("ANTHROPIC_API_KEY", None)

ROOT = Path(__file__).resolve().parents[2]
DATA = ROOT / "data"
sys.path.insert(0, str(ROOT / "backend"))

import pytest  # noqa: E402
from fastapi.testclient import TestClient  # noqa: E402

from app.bootstrap import init_db, reset_demo  # noqa: E402
from app.db import SessionLocal  # noqa: E402
from app.main import app  # noqa: E402
from app.worker import drain  # noqa: E402

PASSWORDS = {"admin": "Admin@123", "ap_manager": "Manager@123", "ap_clerk": "Clerk@123", "viewer": "Viewer@123"}
EMAILS = {"admin": "admin@invoiceiq.demo", "ap_manager": "manager@invoiceiq.demo", "ap_clerk": "clerk@invoiceiq.demo",
          "viewer": "viewer@invoiceiq.demo"}


def pytest_sessionfinish(session, exitstatus):
    shutil.rmtree(_TMP, ignore_errors=True)


@pytest.fixture(scope="session")
def client():
    init_db()
    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session")
def tokens(client):
    out = {}
    for role in PASSWORDS:
        r = client.post("/api/auth/login", json={"email": EMAILS[role], "password": PASSWORDS[role]})
        assert r.status_code == 200, r.text
        out[role] = {"Authorization": f"Bearer {r.json()['token']}"}
    return out


@pytest.fixture()
def fresh(client):
    """Reset transactional data + master data before a test."""
    with SessionLocal() as db:
        reset_demo(db)
    yield


class Helper:
    def __init__(self, client, tokens):
        self.c = client
        self.t = tokens

    def upload(self, name: str, role: str = "ap_clerk", process: bool = True) -> dict:
        path = DATA / "invoices" / name
        r = self.c.post("/api/invoices/upload", headers=self.t[role], files=[("files", (path.name, path.read_bytes(), "application/octet-stream"))])
        assert r.status_code == 202, r.text
        res = r.json()["results"][0]
        if not res["accepted"]:
            return res
        if process:
            drain()
        return self.invoice(res["invoice_id"])

    def upload_bytes(self, filename: str, data: bytes, role: str = "ap_clerk") -> dict:
        r = self.c.post("/api/invoices/upload", headers=self.t[role], files=[("files", (filename, data, "application/octet-stream"))])
        return r.json()["results"][0]

    def eml(self, name: str) -> dict:
        path = DATA / "emails" / name
        r = self.c.post("/api/emails/ingest-eml", headers=self.t["ap_clerk"], files=[("files", (path.name, path.read_bytes(), "message/rfc822"))])
        assert r.status_code == 200, r.text
        drain()
        return r.json()[0]

    def invoice(self, iid: int) -> dict:
        r = self.c.get(f"/api/invoices/{iid}", headers=self.t["viewer"])
        assert r.status_code == 200
        return r.json()

    @staticmethod
    def failed(inv: dict) -> set[str]:
        return {r["code"] for r in inv["rules"] if r["outcome"] == "FAIL"}


@pytest.fixture()
def h(client, tokens, fresh):
    return Helper(client, tokens)
