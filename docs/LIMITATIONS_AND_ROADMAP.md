# Known Limitations and Roadmap

## Limitations (as delivered)

| # | Limitation | Impact | Mitigation in place |
|---|---|---|---|
| 1 | Accuracy evidence is on **synthetic** documents; most come from the templates the parser was built against | Real invoices will be messier | Hold-out and randomised evaluations reported separately; arithmetic and required-field rules route misses to review |
| 2 | **Claude extraction not exercised against the live API** (no key) | LLM path unproven in production | Mock-tested (request shape, grounding, invalid output, timeout degradation); app works fully without it |
| 3 | **No real mailbox provider tried** (no credentials) | Provider specifics (Gmail app password, folders) unproven | Client tested end to end against a local TLS IMAP server |
| 4 | **Live demo runs on a free server** (512 MB, 0.1 CPU, no disk) | Data is erased on every restart or idle period; scans take 1–2 minutes | Docker image checked under the same limits in CI; a paid plan with a disk keeps data (DEPLOYMENT.md) |
| 5 | No Alembic migrations; PostgreSQL untested | Schema changes need a manual migration | Portable schema (scaled integers); documented |
| 6 | OCR serialised per process (~8–20 pages/min) | Scanned-heavy volume needs more processes | Worker can run as separate processes; scaling plan |
| 7 | Two-way match only (no goods receipt) | Can't confirm delivery | Quantity checks against cumulative invoiced quantities |
| 8 | One invoice per document; no splitting of multi-invoice PDFs | Manual handling | Tested: such a PDF goes to review |
| 9 | No currency conversion | Cross-currency invoices go to review | PO_CURRENCY rule |
| 10 | Four-eyes enforced for payment-critical corrections, not for every exception; JWT in sessionStorage; no MFA/SSO; in-process rate limiter | Security hardening needed for production | See SECURITY.md |
| 11 | Credit notes routed to review, not netted automatically | Manual matching | DOC_TYPE rule + next-action guidance |
| 12 | Evidence boxes not drawn on pages that were rotated 90/180/270° | Viewer shows the page without highlights | Field values and OCR confidence still shown |
| 13 | Time-saved metric is an estimate | Not a measured ROI | Labelled "Estimate" with assumptions in the UI and API |

## Roadmap

**Next 2 weeks**
- Enable Claude extraction, gated by quality: call only when layout-parser quality < threshold or fields conflict; prompt caching.
- Alembic migrations + PostgreSQL + `SKIP LOCKED` job claims; separate worker deployment.
- Verify IMAP against a real test mailbox; move the live demo to a plan with a persistent volume.

**Next quarter**
- Three-way match (goods receipt notes) and service-entry sheets.
- ERP connectors: PO master sync (Tally, SAP, NetSuite) and approved-invoice export for payment runs.
- Credit-note netting against original invoices; multi-invoice PDF splitting.
- Vendor portal / reply parsing for clarification requests.
- Learned per-vendor layout profiles from reviewer corrections (closing the human-in-the-loop feedback loop).
- Observability: Prometheus metrics, OpenTelemetry traces per run, SLOs on time-to-decision.
- Analytics: vendor discrepancy rates, price drift vs PO, review cycle time.
