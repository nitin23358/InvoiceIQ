# Implementation Plan (and actuals)

Timeline: 7-day case study. Priorities: P0 (must-have) before P1 (differentiators); P2 only if it costs no reliability.

| Phase | Scope | Acceptance criteria | Status / evidence |
|---|---|---|---|
| 1. Requirements & architecture | Read problem statement, map process, compare 4 approaches, choose a modular monolith | Docs drafted; design review done | ✅ REQUIREMENTS, SYSTEM_DESIGN, ARCHITECTURE_DECISIONS |
| 2. Foundation | FastAPI, SQLAlchemy models, fixed-point money, seed data (12 vendors, 28 POs) | Schema created; seed idempotent | ✅ `models.py`, `seed_data.py`, `bootstrap.py` |
| 3. Ingestion & extraction | Upload validation, storage, native text, OCR (orientation/deskew), layout parser, optional Claude, quality score | Field accuracy measured on the dataset | ✅ 44/44 per field; hold-out 14/16 first run |
| 4. Matching, rules, duplicates, decision | Vendor/PO/line matching, 31 rules, precedence, explanations, atomic PO commitment | Unit + integration tests | ✅ `engine/*`, tests |
| 5. Happy path | End to end, no manual step | Invoice → APPROVED with live events | ✅ `test_happy_path…` |
| 6. Showcase edge cases | Duplicate, cumulative, ambiguous PO, bad scan | Designed outcome in tests and evaluation | ✅ 4/4 |
| 7. Live view & dashboard | SSE over persisted events; React UI | Browser smoke test, no console errors | ✅ 19 screenshots, 0 errors |
| 8. Email & review | IMAP poller + .eml path; review queue, corrections, PO selection, exceptions; vendor comms | Email and review tests | ✅ (IMAP not verified with a real mailbox) |
| 9. Regression & security | 27 regression cases, RBAC, upload hardening, injection defence, concurrency, recovery | 171 tests pass; audits clean | ✅ TEST_REPORT, SECURITY |
| 10. Deployment, performance, docs | Docker/compose/CI, benchmark, README, documentation | One-command start; demo data resettable | ✅ local, Docker image (CI) and live demo (Render) |

## Per-phase loop used
Define criteria → implement → run tests/evaluation → inspect actual outputs (screenshots, event logs) → fix defects → re-run → update docs. The evaluation-driven fixes are listed in TEST_REPORT §2.
