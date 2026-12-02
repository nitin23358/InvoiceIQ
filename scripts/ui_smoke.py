"""Browser smoke test + screenshots of the running app (python scripts/ui_smoke.py [base_url]).

Logs in through the UI, runs the demo scenarios through the Demo center buttons (real
ingestion), waits for real completion and captures screenshots into docs/screenshots.
"""
from __future__ import annotations

import sys
import time
from pathlib import Path

import httpx
from playwright.sync_api import sync_playwright

BASE = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8000"
OUT = Path(__file__).resolve().parent.parent / "docs" / "screenshots"
OUT.mkdir(parents=True, exist_ok=True)


def api_token() -> str:
    return httpx.post(f"{BASE}/api/auth/login", json={"email": "admin@invoiceiq.demo", "password": "Admin@123"}).json()["token"]


def wait_idle(tok: str, timeout=180):
    t0 = time.time()
    while time.time() - t0 < timeout:
        h = httpx.get(f"{BASE}/api/health").json()
        if h["jobs_pending"] == 0 and h["jobs_running"] == 0:
            return
        time.sleep(0.5)


def invoice_id_by_file(tok: str, needle: str) -> int:
    r = httpx.get(f"{BASE}/api/invoices?page_size=200", headers={"Authorization": f"Bearer {tok}"}).json()
    return next(i["id"] for i in r["items"] if i["filename"] and needle in i["filename"])


def main():
    tok = api_token()
    httpx.post(f"{BASE}/api/demo/reset", headers={"Authorization": f"Bearer {tok}"})
    errors: list[str] = []
    with sync_playwright() as p:
        b = p.chromium.launch()
        pg = b.new_page(viewport={"width": 1500, "height": 950}, device_scale_factor=1)
        pg.on("pageerror", lambda e: errors.append(f"pageerror: {e}"))
        pg.on("console", lambda m: m.type == "error" and errors.append(f"console: {m.text}"))
        pg.goto(BASE)
        pg.screenshot(path=str(OUT / "00_login.png"))
        pg.click("text=Vikram Mehta (AP Manager)")
        pg.click("button:has-text('Sign in')")
        pg.wait_for_selector("text=Overview")
        # Run the guided scenarios through the Demo center buttons
        pg.goto(f"{BASE}/demo")
        pg.wait_for_selector("text=Guided scenarios")
        pg.click("button:has-text('Happy path')")
        pg.wait_for_selector("text=Live · streaming", timeout=15000)
        time.sleep(0.4)
        pg.screenshot(path=str(OUT / "01_demo_live_run_streaming.png"))
        pg.wait_for_selector("text=Workflow completed", timeout=60000)
        pg.screenshot(path=str(OUT / "02_demo_live_run_done.png"))
        pg.click("button:has-text('Email E1')")
        wait_idle(tok)
        # remaining script steps through the same endpoint the Demo-center buttons call
        for sid in ["03_technova_amc_duplicate_upload", "04_precision_cnc_partial_1", "05_precision_cnc_partial_2_exceeds",
                    "06_bluewave_no_po_ambiguous", "07_metro_scanned_inconsistent", "E2", "E4", "E5", "E3"]:
            r = httpx.post(f"{BASE}/api/demo/run", json={"id": sid}, headers={"Authorization": f"Bearer {tok}"})
            if r.status_code != 200:
                errors.append(f"demo run {sid}: {r.status_code} {r.text[:200]}")
            wait_idle(tok)
        pg.screenshot(path=str(OUT / "03_demo_after_script.png"))
        pg.goto(BASE)
        pg.wait_for_selector("text=Recent activity")
        time.sleep(0.6)
        pg.screenshot(path=str(OUT / "04_overview.png"), full_page=True)
        pg.goto(f"{BASE}/invoices")
        pg.wait_for_selector("table")
        pg.screenshot(path=str(OUT / "05_invoices.png"))
        for name, needle in [("06_detail_cumulative.png", "05_precision"), ("07_detail_ambiguous_po.png", "06_bluewave"),
                             ("08_detail_scanned.png", "07_metro"), ("09_detail_duplicate.png", "03_technova"), ("10_detail_happy.png", "01_happy")]:
            iid = invoice_id_by_file(tok, needle)
            pg.goto(f"{BASE}/invoices/{iid}")
            pg.wait_for_selector("text=Decision & checks")
            time.sleep(1.2)
            if "scanned" in name:
                pg.hover("text=Total >> nth=0")
                time.sleep(0.3)
            pg.screenshot(path=str(OUT / name))
        iid = invoice_id_by_file(tok, "05_precision")
        pg.goto(f"{BASE}/invoices/{iid}")
        pg.click("text=Workflow runs")
        time.sleep(1.5)
        pg.screenshot(path=str(OUT / "11_detail_workflow_tab.png"))
        for name, path in [("12_review_queue.png", "/reviews"), ("13_email_inbox.png", "/emails"), ("14_pos.png", "/pos"),
                           ("15_messages.png", "/communications"), ("16_audit.png", "/audit"), ("17_settings.png", "/settings"),
                           ("18_process.png", "/process")]:
            pg.goto(BASE + path)
            time.sleep(1.2)
            pg.screenshot(path=str(OUT / name))
        b.close()
    print("screenshots:", len(list(OUT.glob("*.png"))))
    print("browser errors:", errors or "none")


if __name__ == "__main__":
    main()
