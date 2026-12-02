# API Specification

Base URL: `http://<host>:8000`. Interactive OpenAPI docs: **`/docs`** (Swagger) and `/openapi.json`, generated from the code.
Auth: `Authorization: Bearer <JWT>` from `POST /api/auth/login`. `GET` streaming/file routes also accept `?token=` because EventSource and `<img>` cannot set headers. Money values are **strings** (exact decimals). Times are UTC ISO-8601.

## Roles

| Permission | viewer | ap_clerk | ap_manager | admin |
|---|---|---|---|---|
| read | ✓ | ✓ | ✓ | ✓ |
| upload, review, approve (no control failures) | | ✓ | ✓ | ✓ |
| approve_exception, approve_high_value, send_comms, manage_master_data | | | ✓ | ✓ |
| manage_rules, demo_admin | | | | ✓ |

## Auth
| Method | Path | Body / notes |
|---|---|---|
| POST | `/api/auth/login` | `{email, password}` → `{token, user}`; rate-limited per IP; failures audited |
| GET | `/api/auth/me` | current user + permissions |
| GET | `/api/auth/demo-accounts` | demo credentials; empty in production or when demo tools are disabled |

## Ingestion (programmatic and UI)
| Method | Path | Notes |
|---|---|---|
| POST | `/api/invoices/upload` | multipart `files` (1–25). Header `X-Client: api` marks the source as `API`. **202** → `{results:[{filename, accepted, invoice_id, run_id, status_url, stream_url} \| {accepted:false, error_code, error}]}`. Error codes: `EMPTY_FILE`, `FILE_TOO_LARGE`, `UNSUPPORTED_TYPE` |
| POST | `/api/emails/ingest-eml` | multipart `files` (.eml). Same code path as IMAP → `[{status, email_id, message_id, invoices:[…], rejected_attachments}]`; status ∈ `PROCESSED`, `NO_ATTACHMENTS`, `NO_SUPPORTED_ATTACHMENTS`, `DUPLICATE_MESSAGE` |
| POST | `/api/emails/poll` | poll the IMAP mailbox now |

Example (batch submit and poll):
```bash
TOKEN=$(curl -s -X POST localhost:8000/api/auth/login -H 'Content-Type: application/json' \
  -d '{"email":"clerk@invoiceiq.demo","password":"Clerk@123"}' | jq -r .token)
curl -s -X POST localhost:8000/api/invoices/upload -H "Authorization: Bearer $TOKEN" -H "X-Client: api" \
  -F files=@data/invoices/01_happy_sharma_office.pdf -F files=@data/invoices/09_cloudpeak_usd.pdf
curl -s localhost:8000/api/invoices/1 -H "Authorization: Bearer $TOKEN" | jq '{decision, decision_summary, next_action}'
curl -N "localhost:8000/api/runs/1/stream?token=$TOKEN"     # live stage events (SSE)
```

## Invoices
| Method | Path | Notes |
|---|---|---|
| GET | `/api/invoices` | `search, decision (APPROVED\|REVIEW_REQUIRED\|REJECTED\|FAILED), status, source, vendor_id, po_id, page, page_size≤200, sort (created_at\|total_amount\|invoice_date\|vendor\|decision), order` |
| GET | `/api/invoices/{id}` | Full detail: fields, `extracted` (per-field value/confidence/method/evidence {page,bbox,text}), lines, vendor, PO + lines, `rules` (latest run), `candidates`, `runs`, review task, notes, communications, audit, related (duplicates), `decision_detail`, permissions |
| GET | `/api/invoices/{id}/document` | original file (inline) |
| GET | `/api/invoices/{id}/pages/{n}.png` | rendered page for the evidence viewer |
| POST | `/api/invoices/{id}/reprocess` | full re-processing (e.g. after a technical failure) → `{run_id}` |
| POST | `/api/invoices/{id}/revalidate` | re-run the rules on stored or corrected data → `{run_id}` |
| PATCH | `/api/invoices/{id}/fields` | `{changes:{field:value}, reason}`. Editable: invoice_number, invoice_date, due_date, vendor_name_raw, vendor_tax_id, po_number_raw, currency, subtotal, discount, shipping, tax_amount, total_amount, bank_account. Locked after a final decision. |
| POST | `/api/invoices/{id}/select-po` | `{po_id, reason}` → re-validation run |
| POST | `/api/invoices/{id}/decision` | `{decision: APPROVED\|REJECTED, reason (≥5), exception: bool}`. 403 for hard controls / missing permission; 422 if an exception is needed but not confirmed; 409 if the PO balance was consumed concurrently |
| POST | `/api/invoices/{id}/notes` | `{note}` |
| POST | `/api/invoices/{id}/clarification` | `{message}` → vendor draft (needs approval) |
| POST | `/api/invoices/{id}/reverse` | manager: reverse an approval (releases the PO commitment) |

Decision detail shape (abridged):
```json
{"decision":"REVIEW_REQUIRED","summary":"Needs review: Approving this invoice would exceed …","next_action":"Ask the requester …",
 "rule_version":1,"decided_at":"2026-12-02T09:40:42","counts":{"passed":26,"failed":2,"not_applicable":0},
 "checks":[{"code":"PO_BALANCE","stage":"FINANCIAL_VALIDATION","severity":"REVIEW","outcome":"FAIL","message":"…",
            "expected":"<= 40120.00","actual":"47642.50","discrepancy":"7522.50",
            "evidence":{"po_total":"100300.00","committed":"60180.00","remaining":"40120.00","excess":"7522.50","tolerance":"1000.00"}}],
 "po":{"po_number":"PO-2026-0115","method":"EXPLICIT","authorised":"100300.00","remaining_after":"40120.00"},
 "candidates":[],"amounts":{"subtotal":"40375.00","tax":"7267.50","total":"47642.50","currency":"INR"}}
```

## Runs / live execution
| Method | Path | Notes |
|---|---|---|
| GET | `/api/runs?limit&active` | recent runs with their invoice |
| GET | `/api/runs/{id}` | run + all persisted events |
| GET | `/api/runs/{id}/stream` | **SSE**: `event: stage` (one per persisted event, `id` = seq), `event: run`, `event: done`; supports `Last-Event-ID` |

## Review, master data, operations
| Method | Path | Notes |
|---|---|---|
| GET | `/api/reviews?status=OPEN\|RESOLVED` | priority, then oldest first |
| GET | `/api/pos`, `/api/pos/{id}` | authorised / committed / remaining / utilisation; lines; invoices; commitment ledger |
| POST | `/api/pos/import` | CSV (template: `GET /api/pos/template.csv`); all-or-nothing validation |
| GET | `/api/vendors`, `/api/vendors/{id}` | bank account masked |
| PATCH | `/api/vendors/{id}/status` | `{status, reason}`; audited |
| GET | `/api/emails`, `/api/emails/status` | inbox with attachment → invoice decisions; IMAP/SMTP status (no secrets) |
| GET | `/api/communications?status=` | vendor drafts |
| PATCH / POST | `/api/communications/{id}` · `/approve` · `/discard` | edit draft · approve & send (sandbox/allowlist) · discard |
| GET | `/api/audit?search&action&entity_type&entity_id&page` | append-only audit |
| GET / POST | `/api/settings/rules` | active config + catalogue + versions · activate a new version (admin) |
| GET | `/api/settings/integrations` | integration status, never secrets |
| GET | `/api/dashboard` | KPIs, decisions by day, failure reasons, vendors, recent, time-saved **estimate** with assumptions |
| GET / POST | `/api/demo/scenarios` · `/api/demo/run {id, channel?}` · `/api/demo/reset` | demo env only (disabled when `APP_ENV=production`) |
| GET | `/api/health` | DB, worker threads, queue depth, LLM/IMAP configured |

## Error format
`{"detail": "<human-readable message>"}` with HTTP 400/401/403/404/409/413/422/429. Unhandled errors: 500 `{"detail":"Internal server error","request_id":"…"}`. Every response carries `X-Request-ID`.
