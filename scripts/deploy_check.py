"""Check a running deployment end to end over HTTP (standard library only).

Usage: python scripts/deploy_check.py https://your-app.onrender.com [--admin-password ...] [--quick]

Creates a few demo invoices, so start from a freshly started or reset demo. With --admin-password the demo is reset
before and after the check. --quick skips the scanned documents.
"""
from __future__ import annotations

import argparse
import json
import sys
import threading
import time
import urllib.error
import urllib.request

ap = argparse.ArgumentParser()
ap.add_argument("url")
ap.add_argument("--admin-password")
ap.add_argument("--quick", action="store_true")
args = ap.parse_args()
BASE = args.url.rstrip("/")
failures = 0


def call(method: str, path: str, body=None, token: str | None = None, timeout: float = 60):
    req = urllib.request.Request(BASE + path, method=method, data=None if body is None else json.dumps(body).encode())
    req.add_header("Content-Type", "application/json")
    if token:
        req.add_header("Authorization", "Bearer " + token)
    try:
        with urllib.request.urlopen(req, timeout=timeout) as r:
            raw, code, ctype = r.read(), r.status, r.headers.get("Content-Type", "")
    except urllib.error.HTTPError as e:
        raw, code, ctype = e.read(), e.code, e.headers.get("Content-Type", "")
    return code, json.loads(raw) if "json" in ctype else raw


def check(name: str, ok: bool, detail=""):
    global failures
    failures += not ok
    print(f"{'PASS' if ok else 'FAIL'}  {name}  {detail}", flush=True)


def login(who: str, password: str):
    return call("POST", "/api/auth/login", {"email": f"{who}@invoiceiq.demo", "password": password})


t0 = time.time()
health = None
while time.time() - t0 < 300:  # a sleeping free instance needs a minute or more
    try:
        code, health = call("GET", "/api/health", timeout=90)
        if code == 200:
            break
    except OSError:
        pass
    time.sleep(1)
if not isinstance(health, dict):
    sys.exit("FAIL  the server did not answer")
check("healthy", health["status"] == "ok" and health["env"] != "development", f"{time.time() - t0:.0f}s, env={health['env']}")

code, page = call("GET", "/process")
check("web app is served", code == 200 and b"<div id=\"root\">" in page)
code, _ = call("GET", "/api/invoices")
check("API needs a login", code == 401)

_, accounts = call("GET", "/api/auth/demo-accounts")
check("admin is not shown on the sign-in page", all(a["role"] != "admin" for a in accounts))
check("published admin password does not work", login("admin", "Admin@123")[0] == 401)
code, r = login("manager", "Manager@123")
check("manager can sign in", code == 200)
token = r["token"]
check("manager cannot reset the demo", call("POST", "/api/demo/reset", token=token)[0] == 403)

admin = None
if args.admin_password:
    code, r = login("admin", args.admin_password)
    check("private admin password works", code == 200)
    admin = r.get("token")
    check("admin can reset the demo", call("POST", "/api/demo/reset", token=admin)[0] == 200)

# Render counts a health check as failed after 5 seconds and restarts the app once they have failed for 60 seconds in a
# row. One slow answer on 0.1 CPU is harmless, so measure the longest unbroken slow period while documents are processed.
SLOW_CHECK, RESTART_AFTER = 5, 60
checks: list[tuple[float, float, bool]] = []  # started, finished, answered in time


def longest_slow_period(results: list[tuple[float, float, bool]]) -> float:
    longest, since = 0.0, None
    for started, finished, in_time in results:
        if in_time:
            since = None
            continue
        since = started if since is None else since
        longest = max(longest, finished - since)
    return longest


watching = threading.Event()


def watch():
    while not watching.wait(5):
        t = time.time()
        try:
            ok = call("GET", "/api/health", timeout=30)[0] == 200
        except OSError:
            ok = False
        checks.append((t, time.time(), ok and time.time() - t < SLOW_CHECK))


watcher = threading.Thread(target=watch, daemon=True)
watcher.start()

SCENARIOS = [("01_happy_sharma_office", "APPROVED"), ("E1", "APPROVED"), ("03_technova_amc_duplicate_upload", "REJECTED"),
             ("04_precision_cnc_partial_1", "APPROVED"), ("05_precision_cnc_partial_2_exceeds", "REVIEW_REQUIRED"),
             ("06_bluewave_no_po_ambiguous", "REVIEW_REQUIRED")]
if not args.quick:  # scans: skewed page, then a page rotated by 90 degrees (the most memory and CPU)
    SCENARIOS += [("07_metro_scanned_inconsistent", "REVIEW_REQUIRED"), ("31_sunrise_rotated_scan", "APPROVED")]
for sid, expected in SCENARIOS:
    t = time.time()
    code, r = call("POST", "/api/demo/run", {"id": sid}, token)
    iid = r.get("invoice_id") or (r.get("invoices") or [{}])[0].get("invoice_id")
    inv: dict = {}
    while iid and time.time() - t < 600:
        try:
            _, inv = call("GET", f"/api/invoices/{iid}", token=token)
        except OSError:
            inv = {}
        if inv.get("processing_status") in ("DECIDED", "FAILED"):
            break
        time.sleep(0.5)
    check(f"{sid} -> {expected}", inv.get("decision") == expected, f"{inv.get('decision')} in {time.time() - t:.1f}s")

watching.set()
watcher.join(35)  # let a health check that is still waiting be counted
if checks:
    slow = longest_slow_period(checks)
    check(f"health checks never fail for {RESTART_AFTER} s in a row", slow < RESTART_AFTER,
          f"slowest {max(f - s for s, f, _ in checks):.1f}s, {sum(not ok for *_, ok in checks)} of {len(checks)} over "
          f"{SLOW_CHECK}s, longest slow period {slow:.0f}s")

_, inv_list = call("GET", "/api/runs?limit=1", token=token)
code, stream = call("GET", f"/api/runs/{inv_list[0]['id']}/stream?token={token}")
check("live event stream", code == 200 and b"event: done" in stream)
code, png = call("GET", f"/api/invoices/{inv_list[0]['invoice']['id']}/pages/1.png?token={token}")
check("document preview", code == 200 and png[:4] == b"\x89PNG")
if admin:
    check("demo reset afterwards", call("POST", "/api/demo/reset", token=admin)[0] == 200)
print(f"\n{failures} failure(s)")
sys.exit(1 if failures else 0)
