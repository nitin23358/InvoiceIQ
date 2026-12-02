# Project Status

_Last updated: 2026-12-02_

**Current phase:** 10 (deployment, evaluation, documentation). P0 complete and verified; P1 complete except external verifications that need credentials or tools.

## Completed features
- **Ingestion:** multi-file drag & drop upload; REST/batch API; email ingestion (IMAP poller + .eml path) with Message-ID idempotency, forwarded mail, multiple/unsupported attachments.
- **Document processing:** signature validation, encryption/corruption/blank detection, native text, OCR for image pages with orientation and deskew, classification, layout-aware extraction with bbox evidence, optional Claude extraction with grounding and reconciliation, deterministic quality score, prompt-injection detection.
- **Procurement:** 12 vendors, 28 POs seeded; vendor aliases; PO commitment ledger; CSV import.
- **Matching:** vendor (tax ID / alias / fuzzy / scan), PO (exact / normalised / ranked candidates), line matching, bundled-invoice handling, partial invoicing.
- **Rules:** 31 deterministic rules, severity precedence, versioned rule sets editable in Settings, duplicate-control downgrade guard.
- **Decisions:** explanations from rule results, next actions, atomic PO reservation, technical failure ≠ rejection.
- **Human-in-the-loop:** review queue, corrections with history, PO selection, notes, approve/reject with reason, manager-only audited exceptions, hard controls, approval reversal.
- **Communications:** drafts from rule results, approval gate, sandbox/allowlist.
- **UI:** overview dashboard, live run view (SSE), process page, invoice workspace, invoice detail with evidence overlays, review queue, email inbox, POs, vendors, messages, audit trail, settings, demo center.
- **Reliability:** DB job queue, retries with backoff, stale-job recovery, graceful shutdown, health endpoint, structured logs with correlation IDs.
- **Quality:** 171 tests; randomised decision fuzzer; live crash/browser check; 50-document evaluation; hold-out and randomised robustness evaluations; Playwright UI smoke test; benchmark; dependency audits.
- **DevOps:** pinned requirements, Dockerfile, compose, CI workflow, `.env.example`, one-command start scripts.

## Test results (latest)
| Suite | Result |
|---|---|
| pytest | 171 passed / 0 failed |
| Evaluation (50 docs) | 50/50 decisions, 0 false auto-approvals, PO 39/39, duplicates P = R = 1.0 |
| Hold-out (first run) | 14/16 fields |
| Randomised (seeds 777, 2027, 4242; n = 80 each) | native 149/149, scanned 87/91 fully correct |
| Decision fuzzer (4 × 250) | 0 unsafe approvals, 0 ledger violations |
| UI smoke | 20 screenshots, 0 console errors |
| pip-audit / npm audit | 0 known vulnerabilities |

## Pending / not verified
| Item | Blocker | Next step |
|---|---|---|
| Real IMAP mailbox | No test-mailbox credentials (client tested against a local TLS IMAP server) | Create a Gmail test account + app password; set `IMAP_*` (DEPLOYMENT.md) |
| Live Claude extraction | No `ANTHROPIC_API_KEY` | Set the key; run `scripts/evaluate.py` and compare |
| Live URL | Docker not installed locally; no hosting account | Deploy the Dockerfile to Render/Fly with a volume |
| Alembic migrations / PostgreSQL | Out of time-box | Roadmap |

## Known issues
- Vite warns that Node 20.18 is below its recommended 20.19 (the build succeeds).
- Evidence boxes are not drawn on pages that OCR rotated by 90/180/270°.
- The first scanned document after a start pays a ~1–2 s OCR model load.

## Key architecture decisions
Modular monolith · AI extracts / rules decide · layout parser always + Claude optional · RapidOCR · DB job queue · SQLite with fixed-point money · SSE over persisted events · atomic conditional PO reservation · inferred POs never auto-approve · two-way match. (ARCHITECTURE_DECISIONS.md)

## External dependencies
PyMuPDF, RapidOCR + ONNX Runtime + OpenCV (headless), RapidFuzz, FastAPI/Starlette/Uvicorn, SQLAlchemy, Pydantic, PyJWT, Anthropic SDK (optional at runtime), ReportLab (dataset), React, React Router, Tailwind, lucide-react, Vite.

## Remaining deployment requirements
`JWT_SECRET` (long, random), `APP_ENV=demo|production`, `CORS_ORIGINS`, persistent volume for `backend/data`, optional `ANTHROPIC_API_KEY`, optional `IMAP_*` / `SMTP_*` + `EMAIL_ALLOWLIST`.
