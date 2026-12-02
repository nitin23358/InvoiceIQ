"""Live check of the running application (real server process, real browser, isolated database).

1. hard-kills the server in the middle of an OCR run, restarts it and expects the invoice to finish
2. opens an invoice while it is still processing, then uses the correction form (fields must be filled in)
3. four-eyes: the person who corrected an amount cannot approve, a second manager can
4. reverse an approval in the UI and check that the PO balance is released
5. drops the event stream and expects the live view to finish anyway

Usage: python scripts/live_check.py            (needs playwright + chromium)
"""
from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

ROOT = Path(__file__).resolve().parent.parent
PORT = int(os.environ.get("PORT", "8011"))
BASE = f"http://127.0.0.1:{PORT}"
TMP = Path(tempfile.mkdtemp(prefix="invoiceiq-live-"))
ENV = {**os.environ, "DATABASE_URL": f"sqlite:///{(TMP / 'live.db').as_posix()}", "STORAGE_DIR": str(TMP / "storage"), "EMAIL_MODE": "sandbox",
       "IMAP_ENABLED": "false", "APP_ENV": "demo"}
results: list[tuple[str, bool, str]] = []


def check(name: str, ok: bool, detail: str = ""):
    results.append((name, bool(ok), detail))
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


def start() -> subprocess.Popen:
    log = open(TMP / "server.log", "a")
    p = subprocess.Popen([sys.executable, "-m", "uvicorn", "app.main:app", "--port", str(PORT)], cwd=ROOT / "backend", env=ENV, stdout=log, stderr=log)
    for _ in range(120):
        try:
            if httpx.get(f"{BASE}/api/health", timeout=2).status_code == 200:
                return p
        except httpx.HTTPError:
            time.sleep(0.5)
    raise SystemExit("server did not start: " + (TMP / "server.log").read_text()[-2000:])


def kill(p: subprocess.Popen):
    """Kill without any chance to clean up (the venv launcher on Windows has a child process)."""
    if os.name == "nt":
        subprocess.run(["taskkill", "/F", "/T", "/PID", str(p.pid)], capture_output=True)
    else:
        p.kill()
    p.wait()


class Api:
    def __init__(self, who: str, pw: str):
        self.h = {"Authorization": "Bearer " + httpx.post(f"{BASE}/api/auth/login", json={"email": f"{who}@invoiceiq.demo", "password": pw}).json()["token"]}

    def get(self, p):
        return httpx.get(BASE + p, headers=self.h, timeout=30).json()

    def demo(self, sid):
        return httpx.post(BASE + "/api/demo/run", headers=self.h, json={"id": sid}, timeout=30).json()

    def done(self, iid, timeout=120):
        t0 = time.time()
        while time.time() - t0 < timeout:
            inv = self.get(f"/api/invoices/{iid}")
            if inv["processing_status"] in ("DECIDED", "FAILED"):
                return inv
            time.sleep(0.3)
        return self.get(f"/api/invoices/{iid}")


def login(b, name: str):
    pg = b.new_context(viewport={"width": 1500, "height": 950}).new_page()
    pg.goto(BASE)
    pg.click(f"text={name}")
    pg.click("button:has-text('Sign in')")
    pg.wait_for_selector("text=Overview")
    return pg


def main():
    srv = start()
    try:
        api = Api("clerk", "Clerk@123")
        # ---- 1. crash recovery
        r = api.demo("07_metro_scanned_inconsistent")
        stage = ""
        for _ in range(200):
            stage = api.get(f"/api/runs/{r['run_id']}")["current_stage"]
            if stage == "OCR_PROCESSING":
                break
            time.sleep(0.05)
        kill(srv)
        srv = start()
        inv = api.done(r["invoice_id"])
        ev = api.get(f"/api/runs/{r['run_id']}")["events"]
        check("server killed mid-run: invoice finishes after restart", inv["decision"] == "REVIEW_REQUIRED" and any(e["status"] == "RETRYING" for e in ev),
              f"killed in {stage}; decision {inv['decision']}")

        with sync_playwright() as p:
            b = p.chromium.launch()
            errors: list[str] = []
            pg = login(b, "Vikram Mehta (AP Manager)")
            pg.on("pageerror", lambda e: errors.append(str(e)))

            # ---- 2. correction form opened on an invoice that was still processing when the page loaded
            r2 = api.demo("07_metro_scanned_inconsistent")  # same file again: slow (OCR), then rejected as duplicate
            pg.goto(f"{BASE}/invoices/{r2['invoice_id']}")
            pg.wait_for_selector("text=Live · streaming", timeout=10000)
            check("live run visible on invoice page while processing", True)
            pg.wait_for_selector("text=This exact file was already received", timeout=90000)
            pg.click("button:has-text('Correct data')")
            number = pg.locator("[role=dialog] label:has-text('Invoice number') input").first.input_value()
            check("correction form is filled although the page was opened during processing", number == inv["invoice_number"], number)
            check("duplicate cannot be approved", pg.locator("button:has-text('Approve')").first.is_disabled())
            pg.goto(f"{BASE}/invoices/{inv['id']}")
            pg.click("button:has-text('Correct data')")

            # ---- 3. four-eyes
            new_total = f"{float(inv['subtotal']) + float(inv['tax_amount']):.2f}"
            pg.locator("label:has-text('Total') input").last.fill(new_total)
            pg.fill("input[placeholder*='OCR misread']", "Total verified on the paper original")
            pg.locator("[role=dialog] button:has-text('re-validate')").click()
            time.sleep(1)
            after = api.done(inv["id"])
            pg.reload()
            pg.wait_for_selector("text=changed payment-critical data")
            approve = pg.locator("button:has-text('Approve')").first
            check("corrector cannot approve own change", approve.is_disabled() and after["decision"] == "REVIEW_REQUIRED", f"total {inv['total_amount']} -> {after['total_amount']}")
            pg.screenshot(path=str(ROOT / "docs" / "screenshots" / "19_four_eyes.png"))
            p2 = login(b, "Asha Rao (Admin)")
            p2.goto(f"{BASE}/invoices/{inv['id']}")
            p2.click("button:has-text('Approve')")
            p2.locator("[role=dialog] input[type=checkbox]").check()
            p2.locator("[role=dialog] textarea").fill("Second person check against the scan")
            p2.locator("[role=dialog] button:has-text('Approve')").click()
            p2.wait_for_selector("text=Approved by Asha Rao")
            final = api.get(f"/api/invoices/{inv['id']}")
            check("second manager approves; PO committed with corrected total", final["final_decision"] == "APPROVED" and final["po"]["committed_amount"] == new_total,
                  f"committed {final['po']['committed_amount']}")

            # ---- 4. reverse
            p2.reload()
            p2.click("button:has-text('Reverse approval')")
            p2.locator("[role=dialog] textarea").fill("Goods returned before payment")
            p2.click("button:has-text('Reverse and release')")
            p2.wait_for_selector("text=Approval reversed by")
            final = api.get(f"/api/invoices/{inv['id']}")
            check("reversal releases the PO amount", final["po"]["committed_amount"] == "0.00" and final["final_decision"] == "REJECTED")

            # ---- 5. stream interrupted
            pg.route("**/stream*", lambda route: route.abort())
            pg.goto(f"{BASE}/demo")
            pg.click("button:has-text('Happy path')")
            pg.wait_for_selector("text=Workflow completed", timeout=30000)
            check("live view completes when event streaming is unavailable", True)
            check("no browser errors", not errors, "; ".join(errors)[:300])
            b.close()
    finally:
        kill(srv)
    sys.exit(0 if all(ok for _, ok, _ in results) else 1)


if __name__ == "__main__":
    main()
