# InvoiceIQ — System Design

## 1. High-level architecture

A **modular monolith**: one FastAPI process serves the React UI and the REST/SSE API, and runs worker threads that consume a durable, database-backed job queue. Every module sits behind a seam (storage, OCR, LLM, email) so it can be swapped or split out later. The worker can already run as a separate process (`python -m app.worker`).

```mermaid
flowchart TB
  subgraph Channels
    U[Browser upload<br/>drag & drop]:::ch
    E[Vendor email<br/>IMAP mailbox / .eml]:::ch
    A[External system<br/>REST API]:::ch
  end
  subgraph App["InvoiceIQ (FastAPI modular monolith)"]
    I[Intake<br/>validation · hashing · storage]
    Q[(Job queue<br/>jobs table)]
    W[Worker threads<br/>pipeline state machine]
    X[Extraction<br/>PyMuPDF · RapidOCR · layout parser · Claude*]
    R[Rules engine<br/>deterministic, versioned]
    M[Matching<br/>vendor · PO · lines]
    D[Decision + explanation<br/>atomic PO commitment]
    H[Review · comms · audit]
    S[SSE stream<br/>persisted events]
    UI[React SPA<br/>dashboard · live run · review]
  end
  DB[(SQLite WAL<br/>→ PostgreSQL)]
  FS[(Content-addressed<br/>document store)]
  LLM[[Anthropic API<br/>optional]]
  U --> I; E --> I; A --> I
  I --> FS; I --> Q
  Q --> W --> X --> R --> D
  X -. optional .-> LLM
  W --> M --> R
  D --> H
  W -- events --> DB --> S --> UI
  H --> DB; R --> DB; D --> DB
  classDef ch fill:#eef2ff,stroke:#6366f1
```
\* Claude extraction runs only when `ANTHROPIC_API_KEY` is set. Without it, the deterministic layout parser runs alone.

## 2. Component responsibilities

| Component | Module | Responsibility | Never does |
|---|---|---|---|
| Intake | `ingestion/intake.py`, `validation.py` | Signature-based type check, size limit, SHA-256, store, create invoice/run/job, emit RECEIVED/QUEUED | Trust filename or client MIME |
| Email ingestion | `ingestion/email_ingest.py` | Parse RFC 822, Message-ID idempotency, walk nested/forwarded parts, per-attachment validation, IMAP poller | Process a Message-ID twice |
| Worker | `worker.py` | Atomic job claim, retries with backoff, stale-job recovery, graceful shutdown | Make business decisions |
| Pipeline | `engine/pipeline.py` | Stage state machine; persists STARTED/COMPLETED/FAILED/SKIPPED events with timings and outputs | Fake progress |
| Text extraction | `extraction/text.py` | Native text layer per page; OCR only for image pages; orientation (90/180/270) + deskew + contrast; rows with bounding boxes | — |
| Structured extraction | `extraction/heuristic.py`, `llm.py`, `analysis.py` | Layout-aware parser (always), Claude (optional), field-level reconciliation, quality score, injection scan | Invent values (LLM values must quote verbatim source text) |
| Matching | `engine/matching.py` | Vendor (tax ID → name/alias → fuzzy → text scan), PO (exact → normalised → ranked candidates), line matching | Auto-approve on similarity |
| Rules | `engine/rules.py`, `catalog.py` | 29 deterministic rules returning expected/actual/discrepancy | Use AI |
| Decision | `engine/decision.py` | Precedence, explanation from recorded outcomes, atomic PO commitment | Override rule outcomes |
| Review & comms | `api/invoices.py`, `services/comms.py` | Corrections (with history), PO selection, manual decisions with exception policy, vendor drafts | Send without approval / outside allowlist |
| UI | `frontend/src` | Live run view, dashboard, workspace, detail with evidence overlays, review, inbox, settings, demo center | — |

## 3. Invoice processing sequence

```mermaid
sequenceDiagram
  autonumber
  actor Clerk
  participant UI as React UI
  participant API as FastAPI
  participant DB as Database
  participant W as Worker
  participant OCR as RapidOCR
  participant LLM as Claude (optional)
  Clerk->>UI: drop invoice.pdf
  UI->>API: POST /api/invoices/upload
  API->>API: sniff signature, size, SHA-256
  API->>DB: document, invoice, run, job, events RECEIVED+QUEUED
  API-->>UI: 202 {invoice_id, run_id}
  UI->>API: GET /api/runs/{id}/stream (SSE)
  W->>DB: claim job (conditional UPDATE)
  loop each stage
    W->>DB: event STARTED (commit)
    alt scanned page
      W->>OCR: orientation + deskew + OCR
    end
    opt API key configured
      W->>LLM: schema-constrained extraction (document as untrusted data)
      W->>W: grounding check + field reconciliation
    end
    W->>DB: results + event COMPLETED (duration, outputs)
    API-->>UI: SSE "stage" event (read from DB)
  end
  W->>DB: rule results, decision, explanation
  W->>DB: if APPROVED: conditional UPDATE reserves PO balance
  W->>DB: review task / vendor draft / audit
  API-->>UI: SSE "done"
```

## 4. Workflow state machine

```mermaid
stateDiagram-v2
  [*] --> RECEIVED
  RECEIVED --> QUEUED
  QUEUED --> DOCUMENT_VALIDATION: worker claims job
  DOCUMENT_VALIDATION --> TEXT_EXTRACTION
  DOCUMENT_VALIDATION --> FAILED: invalid document (corrupt / encrypted / empty)
  TEXT_EXTRACTION --> OCR_PROCESSING: image pages present
  TEXT_EXTRACTION --> CLASSIFICATION: all pages have text (OCR SKIPPED)
  OCR_PROCESSING --> CLASSIFICATION
  CLASSIFICATION --> STRUCTURED_EXTRACTION
  STRUCTURED_EXTRACTION --> FIELD_VALIDATION
  FIELD_VALIDATION --> VENDOR_VERIFICATION
  VENDOR_VERIFICATION --> DUPLICATE_CHECK
  DUPLICATE_CHECK --> PO_MATCHING
  PO_MATCHING --> FINANCIAL_VALIDATION
  FINANCIAL_VALIDATION --> DECISION_GENERATION
  DECISION_GENERATION --> COMPLETED
  COMPLETED --> [*]
  note right of DECISION_GENERATION
    APPROVED → PO commitment (atomic)
    REVIEW_REQUIRED → review task
    REJECTED → vendor draft
  end note
  state "transient error" as T
  OCR_PROCESSING --> T
  DECISION_GENERATION --> T
  T --> QUEUED: retry with backoff (attempt < max)
  T --> FAILED: attempts exhausted (technical failure)
  FAILED --> QUEUED: manual "Retry processing"
  COMPLETED --> FIELD_VALIDATION: re-validation run (RERUN) after correction / PO selection
```

Every validation stage always runs, even after a blocking failure, so the reviewer sees the complete picture. A stage that cannot run reports its rules as `NA` with the reason.

**Business decision vs technical outcome.** The invoice fields `decision` / `final_decision` hold APPROVED, REVIEW_REQUIRED or REJECTED. `processing_status = FAILED` holds INVALID_DOCUMENT or TECHNICAL_FAILURE. A technical failure is never a rejection.

## 5. Email ingestion workflow

```mermaid
flowchart TD
  P[IMAP poller every N s<br/>or .eml upload] --> F[Fetch UNSEEN with BODY.PEEK]
  F --> M{Message-ID seen?}
  M -- yes --> IG[Ignore + audit EMAIL_DUPLICATE_IGNORED] --> SEEN
  M -- no --> REC[Store email: sender, subject, date, body preview]
  REC --> WALK[Walk MIME tree incl. forwarded message/rfc822]
  WALK --> NONE{Any attachments?}
  NONE -- no --> NA[Status NO_ATTACHMENTS<br/>draft 'please attach invoice'] --> SEEN
  NONE -- yes --> EACH[For each attachment]
  EACH --> V{Signature PDF/PNG/JPEG<br/>and size OK?}
  V -- no --> REJ[Attachment REJECTED with reason]
  V -- yes --> INV[create_invoice — same path as upload<br/>→ job queued → pipeline]
  INV --> DUP[Duplicates handled by rules:<br/>file hash, vendor+number+amount, near-dup]
  REJ --> SEEN
  DUP --> SEEN[Mark \\Seen only after successful ingest]
```

Idempotency has three layers: (1) **Message-ID** (unique index), (2) **attachment SHA-256** (DUP_EXACT_FILE rule), (3) **business key**: vendor + normalised invoice number + amount (DUP_BUSINESS rule).

## 6. Real-time execution

- The worker writes `workflow_events` rows (`run_id`, `seq`, stage, status, message, data, duration) and **commits at each stage start and end**.
- `GET /api/runs/{id}/stream` is a Server-Sent Events endpoint that tails those rows (200 ms DB poll), resumes from `Last-Event-ID`, and closes on a terminal state. No progress is simulated: the UI shows only what the database contains.
- Historical runs replay from the same rows (`GET /api/runs/{id}`).

## 7. Failure handling and retries

| Failure | Classification | Handling |
|---|---|---|
| Corrupt / encrypted / empty / non-decodable file | `InvalidDocument` (permanent) | Run FAILED with code, "incorrect document" vendor draft, no retry |
| OCR engine error, DB lock, timeouts | transient | Job back to PENDING with exponential backoff (`JOB_BACKOFF_S · 2^(n-1)`), RETRYING event shown in the live view |
| Unknown exception | unexpected | Retried up to `JOB_MAX_ATTEMPTS`, then TECHNICAL_FAILURE with correlation id; "Retry processing" button |
| Worker crash mid-job | stale lock | `recover_stale_jobs()` at worker start re-queues RUNNING jobs older than `JOB_STALE_AFTER_S` |
| LLM timeout / invalid output / refusal | degraded | Continue with layout parser; warning on the extraction stage; **no fabricated values** |
| Concurrent approvals on one PO | race | Conditional UPDATE; the loser is re-evaluated → REVIEW (PO_BALANCE) |

Re-running a stage is idempotent: line items are replaced, rule results are scoped per run, and a PO commitment is created at most once per invoice.

## 8. Deployment architecture

```mermaid
flowchart LR
  subgraph Host["Container host (e.g. Render / Railway / Fly.io / VM)"]
    C[invoiceiq container<br/>uvicorn: API + SPA + worker threads<br/>OCR models baked in]
    V[(Volume /app/backend/data<br/>SQLite + documents)]
    C --- V
  end
  B[Browser] -- HTTPS --> LB[TLS proxy] --> C
  C -- IMAPS 993 --> MB[(Test mailbox)]
  C -- HTTPS --> AN[[Anthropic API]]
  C -. SMTP 587, live mode only .-> SM[(SMTP)]
```

Scale-out path (design target, not built): split `worker` into its own deployment, move to PostgreSQL (the claim query becomes `FOR UPDATE SKIP LOCKED`), and move documents to object storage. See PERFORMANCE.md.

## 9. Design review: weaknesses found and how they were addressed

| Weakness found during review | Revision |
|---|---|
| An LLM could hallucinate a total that "fixes" arithmetic | LLM values must quote verbatim source text, which is checked against the document; ungrounded values are dropped. Rules never consume LLM confidence. |
| Similarity-based PO match could auto-approve the wrong PO | Inferred POs always require review (policy flag, default off); candidates are ranked with reasons. |
| Two invoices against one PO processed at once could both pass the balance check | Check-and-reserve made atomic with a conditional UPDATE; tested with 20 threads. |
| Sequential vendor invoice numbers ("…1490" vs "…1462") flagged as near-duplicates | Generic string similarity removed; only OCR look-alikes and revision suffixes count, plus same-amount/PO/date corroboration. Found by evaluation (3 false positives → 0). |
| A line containing "freight" was read as a shipping charge | Amount-label scan skips rows already parsed as line items. Found by evaluation. |
| A rotated scan reads confidently with the per-line angle classifier, hiding the page orientation | Orientation detected by OCR *without* the line classifier plus box geometry. |
| Explanation led with a secondary issue (quantity) instead of the business-critical one (PO overrun) | Code priority within a severity. |
| Reviewer edits could silently overwrite extracted data | Corrections are append-only history (from, to, by, at, reason) plus an audit row; locked after the final decision. |
| A reviewer could approve around controls | Hard controls (duplicates, blocked vendor) can never be approved; control failures need an AP-manager authorised exception, explicitly confirmed and audited. |
