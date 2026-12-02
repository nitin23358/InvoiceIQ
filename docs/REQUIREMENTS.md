# InvoiceIQ — Requirements

Source: Zamp AI Solutions Analyst case study, problem statement **PS-1: Invoice processing — from PDF to decision**.

## 1. Problem (restated)

A mid-size company receives hundreds of vendor invoices a month, by email, as PDFs. An AP clerk opens each one, finds the PO in a spreadsheet, checks the numbers and decides. Invoices are messy: different layouts, clean PDFs and scans, itemised or bundled lines, embedded or separate tax, explicit or implied PO references, and sometimes missing data. The procurement side has its own rules: approved vendors, PO amounts, tolerances and duplicate rules. A vendor may split one PO across several invoices, and amounts may be close but not exact.

**Required output:** a process that takes an invoice in and produces a *clear, reasoned decision*, with *everything that happened in between visible*. The solution also needs a **live run view** (each stage as it executes) and a **dashboard** (history, status, outputs), plus **2–4 non-trivial edge cases** that run live.

## 2. Stakeholders and users

| Role | Needs | In InvoiceIQ |
|---|---|---|
| AP clerk | Fewer manual checks, clear reasons, quick corrections | Review queue, invoice workspace, correct data, re-validate |
| AP manager | Control exceptions, approve sensitive actions | Authorised exceptions, approves vendor messages, high-value approvals |
| Controller / auditor | Evidence for every decision | Audit trail, rule versions, before/after values, read-only role |
| Procurement | Correct PO consumption | PO balances, commitment ledger, CSV import |
| Vendor | Fast acknowledgement, clear queries | Drafted, approved messages (sandboxed in the demo) |

## 3. Current (manual) process

```mermaid
flowchart LR
  A[Vendor emails PDF] --> B[Clerk opens mailbox]
  B --> C[Reads invoice, types data]
  C --> D[Searches PO spreadsheet]
  D --> E{Numbers line up?}
  E -- yes --> F[Approve for payment]
  E -- no --> G[Email requester / vendor]
  G --> C
  F --> H[(No structured audit trail)]
```

Pain points: re-keying, no duplicate memory across channels, cumulative PO usage tracked by hand, Friday-afternoon errors, and no evidence of *why* a decision was made.

## 4. Functional requirements

| ID | Requirement | Priority | Status |
|---|---|---|---|
| F1 | Upload PDF (native, scanned, mixed, multi-page), PNG, JPEG; multi-file drag & drop | P0 | Done |
| F2 | Validate signature/size/pages/encryption/integrity, with clear errors | P0 | Done |
| F3 | Classify: invoice, credit note, PO, receipt, other | P0 | Done |
| F4 | Native text first; OCR only for image pages; rotation and deskew | P0 | Done |
| F5 | Structured extraction (17 header fields + line items) with source evidence; missing values explicit | P0 | Done |
| F6 | Extraction quality score (completeness, arithmetic, OCR, evidence, agreement) | P0 | Done |
| F7 | Procurement DB: vendors, aliases, POs, lines, commitments; CSV import | P0/P1 | Done |
| F8 | PO matching: exact → normalised → ranked candidates; partial invoicing; cumulative balance | P0 | Done |
| F9 | Deterministic, versioned, configurable rules engine with precedence | P0 | Done |
| F10 | Duplicate detection: file hash, business key, near-duplicate (OCR look-alikes, revisions) | P0/P1 | Done |
| F11 | Explainable decisions: APPROVED / REVIEW_REQUIRED / REJECTED, separate from technical failures | P0 | Done |
| F12 | Live run view driven by persisted backend events (SSE) | P0 | Done |
| F13 | Dashboard and history: KPIs, recent activity, failure reasons, analytics | P0 | Done |
| F14 | Email ingestion (IMAP) with Message-ID idempotency, attachments, forwarded mail | P1 | Implemented; real mailbox **not verified** (no credentials); identical path verified with .eml fixtures |
| F15 | Human review: correct, select PO, notes, approve/reject with reason, authorised exceptions | P1 | Done |
| F16 | Vendor communications: drafted from rule results, approval gate, sandbox/allowlist | P1 | Done |
| F17 | REST API for programmatic/batch submission | P1 | Done (`POST /api/invoices/upload`, up to 25 files) |
| F18 | Demo tooling: scripted scenarios, reset (demo env only) | P1 | Done |

## 5. Non-functional requirements

| Area | Requirement | How met / evidence |
|---|---|---|
| Correctness | No float maths for money | Scaled-integer columns + `Decimal` everywhere (`db.FixedDecimal`) |
| Safety | False auto-approval ≈ 0 | Evaluation: **0 false auto-approvals / 50**; inferred POs never auto-approve |
| Explainability | Every decision traceable to rule results | `rule_results` per run; summaries built only from recorded outcomes |
| Reliability | Retries, recovery, idempotency | DB job queue, backoff, stale-job recovery, conditional PO reservation — tested |
| Concurrency | No PO over-allocation | Atomic conditional UPDATE — contention test (20 threads) |
| Security | AuthN/Z, upload hardening, prompt-injection defence | JWT + RBAC, signature sniffing, content-addressed storage, CSP; see SECURITY.md |
| Performance | Native invoice < 1 s; scanned < 15 s | Measured: native ~190 ms, scanned ~7.7 s (PERFORMANCE.md) |
| Demo reliability | Runs offline, no external dependency needed | Layout parser + local OCR; LLM optional |

## 6. Assumptions

1. **Two-way match** (invoice ↔ PO). There is no goods-receipt data, so this is not a three-way match.
2. PO `total_amount` is the authorised amount **including tax**. Commitments reserve the invoice total.
3. Only **approved** invoices consume PO balance. Invoices in review are shown as "pending" but not committed.
4. Indian GST context (INR, CGST/SGST/IGST, GSTIN), with USD supported. Day-first dates (`dd/mm/yyyy`). Ambiguous dates are flagged.
5. A PO found only by similarity is a **suggestion**: policy `allow_auto_approve_inferred_po = false`.
6. Credit notes go to review (they must be matched to the original invoice), never auto-processed.
7. "Approval" means approved within this workflow. No payment is executed.
8. All vendors, POs, tax IDs and bank accounts are **synthetic**.

## 7. Acceptance criteria (measurable)

| # | Criterion | Result |
|---|---|---|
| A1 | Happy-path invoice → APPROVED with no manual step, all stages visible live | ✅ |
| A2 | All 4 showcase edge cases produce the designed outcome | ✅ (tests + evaluation) |
| A3 | Decision accuracy on the 50-document ground-truth set ≥ 95%, with 0 false auto-approvals | ✅ 50/50, 0 |
| A4 | Critical automated tests pass | ✅ 171/171 |
| A5 | App starts with one command; demo resettable | ✅ `start.ps1` / `start.sh`, Demo center reset |
| A6 | Limitations documented honestly | ✅ LIMITATIONS_AND_ROADMAP.md |
