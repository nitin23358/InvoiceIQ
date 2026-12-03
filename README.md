# InvoiceIQ — Intelligent Accounts Payable Automation

**Zamp AI Solutions Analyst case study · PS-1: Invoice processing, from PDF to decision.**

InvoiceIQ takes a vendor invoice (upload, email or API), reads it (native text or OCR), matches it to purchase orders, applies deterministic financial controls, and returns an **explainable decision** (APPROVED, REVIEW_REQUIRED or REJECTED), with every stage visible live and every action audited.

> **AI reads, rules decide.** OCR and (optionally) Claude extract data *with source evidence*. A versioned, deterministic rules engine makes every financial decision. Explanations are composed only from recorded rule results.

![Invoice detail: cumulative PO overrun](docs/screenshots/06_detail_cumulative.png)

## Live demo
**https://invoiceiq-72ah.onrender.com** · sign in as **manager@invoiceiq.demo / Manager@123**

1. Open **Demo center** and run a scenario, or download a PDF from [`sample_invoice/`](sample_invoice) and drop it onto **Process invoices**.
2. Open the invoice to see the extracted data, the rule checks and the reason for the decision.

It runs on a free server: the first load can take about a minute, normal PDFs take a few seconds and scans 1–2 minutes. The server has no permanent storage, so it **starts empty** after every restart or idle period.

## The business problem
AP clerks open each PDF, find the PO in a spreadsheet, check the numbers and decide. Invoices vary by vendor (clean PDFs, scans, bundled lines, missing data), and errors are expensive: duplicate payments, over-billing across partial invoices, changed bank details. InvoiceIQ automates the clean majority and routes the risky minority to people, with the reason, the numbers and the evidence.

## Quick start (verified on Windows 11)
```powershell
.\start.ps1          # or ./start.sh on macOS/Linux/Git Bash
```
Open http://127.0.0.1:8000 and log in as **manager@invoiceiq.demo / Manager@123** (demo accounts are listed on the login page). Then go to the **Demo center** and run the scripted scenarios, or drag files from `data/invoices/` onto **Process invoices**.

Requirements: Python 3.12+ and Node 20+. No API keys are needed. Optional: `ANTHROPIC_API_KEY` (Claude extraction) and `IMAP_*` (real mailbox) in `.env`; see `.env.example`.

## What it does

| Stage (live view) | What happens |
|---|---|
| Received / Queued | Signature-based file validation, SHA-256, content-addressed storage, durable job |
| Document validation | Encryption, page count, integrity (corrupt/blank → technical failure, not a rejection) |
| Text extraction → OCR | Embedded text per page; OCR only for scanned pages, with 90/180/270° orientation detection, deskew and contrast |
| Classification | Invoice, credit note, purchase order, receipt or other |
| Structured extraction | 17 header fields + line items, each with page and bounding-box evidence; deterministic quality score; optional Claude cross-check |
| Field validation | Required fields, valid dates, line maths, tax components, total arithmetic, prompt-injection scan |
| Vendor verification | GSTIN → name/alias → fuzzy; approval status; **bank-account change detection** |
| Duplicate check | File hash · vendor + normalised number + amount · near-duplicates (OCR look-alikes, revisions) across channels |
| PO matching | Exact → normalised → **ranked, explainable candidates** (never auto-approved on similarity) |
| Financial validation | Unit price and quantity tolerances, **cumulative PO balance**, auto-approval limit |
| Decision | Precedence BLOCK > REVIEW > WARN; plain-English summary + next action; **atomic PO reservation** |

Around the pipeline: a review queue (correct data, select PO, notes, approve/reject with reason, manager-only audited exceptions), an email inbox, vendor message drafts with an approval gate (sandboxed), PO and vendor pages, an audit trail, versioned rule settings, a dashboard and a demo center.

## The four showcase edge cases

| # | Scenario | Outcome |
|---|---|---|
| 1 | Same invoice arrives by **email** and again by **upload** in a different PDF layout and number format | **REJECTED**: business duplicate linked to the original; un-overridable |
| 2 | Two **partial invoices**, each individually fine, together exceed the PO | **REVIEW**: "would exceed the authorisation on PO-2026-0115 by INR 7,522.50" |
| 3 | **No PO reference**, two open POs plausible | **REVIEW**: ranked candidates with point breakdowns; reviewer selects; rules re-run |
| 4 | **Skewed, noisy scan** whose printed total ≠ subtotal + tax | **REVIEW**: OCR + deskew, discrepancy INR 270 highlighted on the page |

Plus 27 automated regression scenarios: closed/expired PO, vendor/currency mismatch, price/quantity variance, wrong tax, rounding, tolerance, bundled lines, multi-page, rotated/mixed/JPEG scans, corrupt/encrypted/blank files, credit notes, bank change, prompt injection, near-duplicates, revisions, high value, email edge cases. See [docs/EDGE_CASES.md](docs/EDGE_CASES.md).

## Results (actual runs, 2026-12-02)
- **177 / 177** automated tests pass (`cd backend && python -m pytest`; GitHub Actions, 2026-12-03).
- **50 / 50** correct decisions on the 50-document ground-truth set, **0 false auto-approvals**, PO match 39/39, duplicate precision and recall 1.0 (`python scripts/evaluate.py`).
- Randomised decision test: 1,000 invoices with injected billing errors on 4 concurrent workers, **0 unsafe approvals, 0 ledger violations** (`python scripts/decision_fuzz.py`).
- Live check: server killed mid-run and restarted, four-eyes approval, reversal (`python scripts/live_check.py`).
- An independent review found 13 critical defects that the original tests missed; all are fixed. See [docs/INDEPENDENT_REVIEW.md](docs/INDEPENDENT_REVIEW.md).
- Honest generalisation check: hold-out layout **14/16** fields on first run; randomised unseen-label set: native **149/149**, scanned **87/91** fully correct over three seeds.
- Native invoice ~**190 ms**; scanned page ~**7.7 s** (CPU OCR); ~590 native invoices/min with 4 threads on this laptop.

Details and caveats: [docs/TEST_REPORT.md](docs/TEST_REPORT.md) · [docs/PERFORMANCE.md](docs/PERFORMANCE.md).

## Architecture
A modular monolith: FastAPI (API + SPA + worker threads) with a database-backed job queue and SSE over persisted events. SQLite WAL with fixed-point money. PyMuPDF, RapidOCR (ONNX), a layout-aware parser and optional Claude (`claude-opus-5-5`, schema-constrained, grounded). React + TypeScript + Tailwind frontend.

```
backend/app/
  ingestion/   intake (all channels), validation, email (IMAP + .eml)
  extraction/  text (native + OCR), heuristic layout parser, llm (Claude), analysis (classify, reconcile, quality, injection)
  engine/      pipeline (state machine), matching, rules, catalog, decision (explanations + atomic PO commit)
  api/         invoices, runs (SSE), master data, ops (dashboard, review, email, comms, audit, settings, demo, health)
  services/    storage, comms, audit
  worker.py    durable job queue worker (retries, backoff, stale-job recovery)
frontend/src/  pages (Overview, Process, Invoices, InvoiceDetail, Reviews, Emails, POs, Vendors, Messages, Audit, Settings, Demo)
data/          generate_dataset.py → invoices/, emails/, manifest.json (ground truth)
scripts/       evaluate.py, eval_extraction.py, robustness_eval.py, benchmark.py, ui_smoke.py
```

## Documentation
| Doc | Contents |
|---|---|
| [REQUIREMENTS](docs/REQUIREMENTS.md) | Problem, users, manual vs automated process, requirements, assumptions, acceptance criteria |
| [SYSTEM_DESIGN](docs/SYSTEM_DESIGN.md) | Architecture, sequence, state machine, email flow, failure handling, deployment, design review (Mermaid diagrams) |
| [ARCHITECTURE_DECISIONS](docs/ARCHITECTURE_DECISIONS.md) | 4 approaches compared, 10 ADRs |
| [DATABASE_DESIGN](docs/DATABASE_DESIGN.md) | ER diagram, money storage, idempotency, backup |
| [API_SPECIFICATION](docs/API_SPECIFICATION.md) | Endpoints, roles, examples (live OpenAPI at `/docs`) |
| [BUSINESS_RULES](docs/BUSINESS_RULES.md) | 31 rules, precedence, tolerances, review controls |
| [EDGE_CASES](docs/EDGE_CASES.md) | Showcase cases, regression matrix, unsupported cases |
| [INDEPENDENT_REVIEW](docs/INDEPENDENT_REVIEW.md) | Issue register, fixes, verification evidence, open items |
| [TEST_REPORT](docs/TEST_REPORT.md) · [PERFORMANCE](docs/PERFORMANCE.md) · [SECURITY](docs/SECURITY.md) | Actual results, scaling, security assessment |
| [DEPLOYMENT](docs/DEPLOYMENT.md) | Local, Docker, hosting, Gmail IMAP setup, operations |
| [LIMITATIONS_AND_ROADMAP](docs/LIMITATIONS_AND_ROADMAP.md) · [PROJECT_STATUS](PROJECT_STATUS.md) | What's not done or not verified, and what's next |

## Not verified (stated plainly)
A real IMAP provider (the client is tested against a local TLS server), live Claude API calls, PostgreSQL, live SMTP. Each is implemented or configured but untested here because credentials or tools were unavailable. All data is synthetic, and approval never executes a payment.

The Docker image is built and checked end to end in GitHub Actions with the free plan's limits (512 MB memory, 0.1 CPU), and the live demo runs from it on Render (`python scripts/deploy_check.py <url>`).
