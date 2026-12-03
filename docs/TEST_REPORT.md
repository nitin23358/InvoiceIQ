# Test Execution Report

> **Superseded in part.** This is the report before the independent review. Current results (171 tests, decision fuzzer, live check) and the defects these tests missed are in [INDEPENDENT_REVIEW.md](INDEPENDENT_REVIEW.md).

Run date: 2026-12-02 · Windows 11, Python 3.13.1, Node 20.18 · no LLM key configured (layout parser + OCR only).
All numbers below come from actual runs. Raw outputs: `docs/evaluation_results.json`, `docs/robustness_results.json`, `docs/evidence/`.

## 1. Automated test suite: `cd backend && python -m pytest`

**106 passed, 0 failed** (≈ 60 s).

| File | Tests | Covers |
|---|---|---|
| `test_units.py` | 24 | amount/date parsing (incl. invalid dates), normalisation, OCR look-alike keys, fixed-point round trip, INR formatting, decision precedence, explanation priority |
| `test_extraction.py` | 12 | native fields + bounding-box evidence, label-above-value layout, hold-out layout, 24-line multi-page, explicit "missing", rotated OCR, classification (invoice/credit note/PO/receipt), injection detection, file validation |
| `test_workflow.py` | 42 | happy path + stage events, **4 showcase cases**, exact-file duplicate, 27 parametrised regressions, rounding/tolerance notes, near-duplicate, revision, sequential-not-duplicate, invalid documents (corrupt/encrypted/blank), unsupported upload |
| `test_email_security_review.py` | 18 | email re-delivery idempotency, multi-attachment + unsupported, no-attachment reply, forwarded mail; 401 on all protected routes, RBAC, secrets not exposed, parameterised search, path traversal, security headers, rule downgrade guard, rate limiter; duplicate never approvable, manager-only audited exception, correction + re-validate, PO selection, reason required, comms approval + sandbox |
| `test_reliability.py` | 10 | **atomic PO reservation (20 threads → exactly 10)**, **two workers on one PO → one approved, one review**, worker crash recovery, transient OCR retry, persistent DB failure → technical failure → manual retry, LLM timeout degradation, invalid LLM JSON, hallucinated LLM value discarded, injection cannot approve, SSE stream |

## 2. End-to-end evaluation: `python scripts/evaluate.py`

Every document in `data/manifest.json` (50 documents + 5 email fixtures) goes through the real intake → queue → pipeline on a fresh database, in manifest order. Email documents are delivered via their `.eml` fixture.

| Metric | Result |
|---|---|
| Final decision accuracy | **50 / 50** |
| Expected failed rules present | **50 / 50** |
| PO matching accuracy (documents with an expected PO) | **39 / 39** |
| **False automatic approvals** | **0** |
| False rejections | 0 |
| Manual review rate | 21 / 50 (by design: 30 of the 50 documents are edge cases) |
| Duplicate detection (DUP_*) | precision 1.00, recall 1.00 (TP 3, FP 0, FN 0) |
| Field accuracy: invoice no., date, PO, currency, subtotal, tax, total | 44 / 44 each |
| Processing success (non-intentional failures) | 46 / 46 processable documents decided; 3 intentionally invalid → FAILED_INVALID_DOCUMENT; 1 refused at upload |
| Latency (end-to-end per invoice) | p50 70 ms · p90 3.1 s · max 10.9 s (n = 46) |
| Email fixtures | E3 re-delivery → DUPLICATE_MESSAGE; E4 → NO_ATTACHMENTS |

**Defects found by this evaluation and fixed** (first full run scored 39/50):
1. `float32` from OCR boxes broke JSON persistence for all scans → cast to float (5 docs).
2. "Unit Price" header matched the quantity pattern (`units?`) → price checked before quantity (3 false LINE_QTY).
3. A line item containing "freight" was read as a shipping charge → item rows excluded from the amount-label scan.
4. Generic number similarity flagged sequential invoice numbers as near-duplicates (3 false positives) → removed; only OCR look-alikes and revision suffixes count.
5. A receipt mentioning "our invoice" was classified as an invoice → standalone title-cell classification.

## 3. How independent is that 50/50? (read this)

The parser was developed against the same template family that generated most of these documents, and the expected decisions were written by the same author who wrote the rules. **This shows the logic does what the spec says. It is not evidence of accuracy on real-world invoices.** Two checks give a more honest view:

**Hold-out layout (first run, before any tuning on it)** — `docs/evidence/holdout_first_run.txt`: 2 documents (Tally-style boxed layout, one scanned): **14 / 16 field checks correct**. Both misses were the same generic bug (the `PO` label regex matched inside the value `PO-2026-…`), which was then fixed.

**Randomised robustness set** — `scripts/robustness_eval.py`: random label synonyms not used in the dev templates ("Bill No.", "Amount Payable", "Buyer's PO", "Dated"…), 3 font families, 6 date formats, layout jitter, and 35% scanned with random skew/noise/blur/JPEG quality. Not tuned on.

| Run | Native: all fields correct | Scanned: all fields correct | Field-level misses |
|---|---|---|---|
| seed 7, n = 40 | 28 / 28 | 12 / 12 | 0 / 280 |
| seed 2027, n = 80 | 51 / 51 | **23 / 29 (79%)** | 6 / 560: 2 invoice numbers, 1 date, 3 tax amounts, all on scans |

Each scan miss falls under a control that forces review (a missing number or date fails a required-field rule; a wrong tax breaks the total arithmetic), so none of these could auto-approve. Real vendor invoices will be messier than either set. Configuring Claude extraction (ADR-2) is the intended mitigation for long-tail layouts.

## 4. Browser smoke test: `python scripts/ui_smoke.py`

Playwright (Chromium) against the running server: login through the UI, run the happy path from the Demo center button, wait for real completion, deliver email E1, run the remaining scenarios, then visit every page. **19 screenshots captured, 0 browser console errors or page errors.** Screenshots: `docs/screenshots/`.

## 5. Other checks

| Check | Result |
|---|---|
| Frontend type-check + production build (`npm run build`, TS strict) | ✅ |
| `pip-audit -r backend/requirements.txt` | No known vulnerabilities |
| `npm audit --omit=dev` | 0 vulnerabilities |
| Throughput benchmark | see PERFORMANCE.md |

## 6. Not verified (explicitly)

- **Real IMAP mailbox**: no credentials available. The IMAP poller code is written, but only the shared ingestion function was exercised (through `.eml` fixtures).
- **Live Claude API**: no key available. Request construction, response parsing, grounding and degradation are tested with a mocked client only.
- **docker-compose**: Docker is not installed on the development machine, so the compose file is untested. The Docker image itself is built and checked end to end in GitHub Actions, and it runs the live demo on Render.
- **PostgreSQL**: design target only.
- **SMTP live sending**: sandbox mode only.
