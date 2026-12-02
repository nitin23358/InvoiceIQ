# Database Design

ORM: SQLAlchemy 2 (`backend/app/models.py`). Default engine: SQLite in WAL mode with foreign keys on and a 30 s busy timeout. Monetary columns are `Money` (BIGINT holding value × 100) and quantities are `Quantity` (BIGINT holding value × 1000). Both are exposed to Python as `Decimal`.

## ER diagram

```mermaid
erDiagram
  VENDORS ||--o{ VENDOR_ALIASES : "known as"
  VENDORS ||--o{ PURCHASE_ORDERS : "issued to"
  PURCHASE_ORDERS ||--o{ PO_LINES : contains
  PURCHASE_ORDERS ||--o{ PO_COMMITMENTS : "consumed by"
  INVOICES ||--o{ PO_COMMITMENTS : reserves
  EMAIL_MESSAGES ||--o{ EMAIL_ATTACHMENTS : has
  EMAIL_ATTACHMENTS }o--|| DOCUMENTS : "stored as"
  DOCUMENTS ||--o{ INVOICES : "parsed into"
  VENDORS ||--o{ INVOICES : bills
  PURCHASE_ORDERS ||--o{ INVOICES : "matched to"
  INVOICES ||--o{ INVOICE_LINES : contains
  PO_LINES ||--o{ INVOICE_LINES : "matched line"
  INVOICES ||--o{ PROCESSING_RUNS : "processed by"
  PROCESSING_RUNS ||--o{ WORKFLOW_EVENTS : emits
  PROCESSING_RUNS ||--|| JOBS : "queued as"
  PROCESSING_RUNS ||--o{ RULE_RESULTS : produces
  PROCESSING_RUNS ||--o{ MATCH_CANDIDATES : ranks
  INVOICES ||--o{ REVIEW_TASKS : "needs"
  INVOICES ||--o{ REVIEW_NOTES : has
  INVOICES ||--o{ VENDOR_COMMUNICATIONS : triggers
  INVOICES |o--o| INVOICES : "duplicate_of"
  RULE_SETS ||--o{ PROCESSING_RUNS : "version used"

  VENDORS { int id PK; string vendor_code UK; string name; string tax_id; string status; string bank_account; string bank_ifsc; int payment_terms_days; string default_currency }
  PURCHASE_ORDERS { int id PK; string po_number UK; string po_number_norm; int vendor_id FK; string currency; string status; date issue_date; date expiry_date; money total_amount; money committed_amount }
  PO_LINES { int id PK; int po_id FK; int line_no; string item_code; string description; qty quantity; money unit_price; money tax_rate; qty invoiced_quantity }
  PO_COMMITMENTS { int id PK; int po_id FK; int invoice_id FK; money amount; string status; string created_by }
  DOCUMENTS { int id PK; string sha256; string filename; string mime_type; int size; string storage_key; int page_count; string source }
  INVOICES { int id PK; int document_id FK; string processing_status; string decision; string final_decision; string doc_type; int vendor_id FK; string invoice_number; string invoice_number_norm; date invoice_date; int po_id FK; string currency; money subtotal; money tax_amount; money total_amount; json extracted; json decision_detail; int rule_version; int duplicate_of_id FK }
  PROCESSING_RUNS { int id PK; int invoice_id FK; string trigger; string status; string current_stage; int attempt; string correlation_id; int rule_version; string decision }
  WORKFLOW_EVENTS { int id PK; int run_id FK; int seq; string stage; string status; string message; json data; int duration_ms }
  JOBS { int id PK; int run_id FK; string status; int attempts; int max_attempts; datetime available_at; string locked_by; datetime locked_at }
  RULE_RESULTS { int id PK; int invoice_id FK; int run_id FK; string code; string severity; string outcome; string message; string expected; string actual; string discrepancy; json evidence }
  EMAIL_MESSAGES { int id PK; string message_id UK; string from_address; string subject; datetime received_at; string status }
  AUDIT_LOGS { int id PK; datetime at; string actor; string action; string entity_type; string entity_id; json before; json after; string reason; string correlation_id }
  RULE_SETS { int id PK; int version UK; json config; bool active }
```

Also present: `users` (role, scrypt hash), `match_candidates` (rank, score, reasons), `review_tasks`, `review_notes`, `vendor_communications`, `email_attachments`.

## Key design points

| Concern | Design |
|---|---|
| Exact money | `FixedDecimal(scale)` TypeDecorator stores BIGINT; `ROUND_HALF_UP` on bind; no floats anywhere in financial paths |
| Cumulative balance | `purchase_orders.committed_amount` is updated only by an atomic conditional UPDATE; `po_commitments` is the auditable ledger (ACTIVE/RELEASED) |
| One live approval | `payment_claims` has one row per approved invoice, unique on `invoice_id` and on `vendor_id + invoice_number_norm`; deleted on reversal. State changes lock the invoice row, approvals also the vendor row |
| Cumulative quantity | `po_lines.invoiced_quantity` is incremented in the same transaction as the commitment |
| History, not overwrite | Rule results and candidates are scoped by `run_id`; every run keeps its events; manual corrections go to `invoices.corrections` (append-only) plus `audit_logs` |
| System vs human decision | `decision` (system, immutable after a run) vs `final_decision` (human); effective = final ∨ system |
| Idempotency | `email_messages.message_id` unique; `documents.sha256` indexed (exact duplicates); `(vendor_id, invoice_number_norm)` index for business duplicates |
| Rule versioning | `rule_sets` versions are immutable; one is active; each run and invoice stores the version used |
| Indexes | invoices: processing_status, decision, final_decision, vendor_id, po_id, created_at, (vendor_id, invoice_number_norm); jobs: status, available_at; events: run_id + unique (run_id, seq) |
| Referential integrity | FKs everywhere; SQLite `PRAGMA foreign_keys=ON`; cascades only for child rows of an invoice/run |

## Migrations

The schema is created by `Base.metadata.create_all()` at startup (`bootstrap.init_db`) and seeded idempotently. **Alembic migrations are not yet set up.** This is a known gap (see LIMITATIONS). For a schema change today: back up the DB, then reset in demo or apply SQL manually.

## Seed data (`backend/app/seed_data.py`)

12 vendors (10 approved, 1 PENDING, 1 BLOCKED; INR and USD) and **28 purchase orders** (1 CLOSED, 1 expired, blanket and itemised, 2 USD), each designed for a scenario in EDGE_CASES.md. CSV import: `POST /api/pos/import` (template at `/api/pos/template.csv`); validation is all-or-nothing.

## Backup and recovery

- SQLite: `sqlite3 invoiceiq.db ".backup backup.db"` (safe while running in WAL mode), plus a copy of `data/storage/`.
- Restore: stop the app, replace both, start. Jobs left RUNNING are re-queued automatically (stale-lock recovery).
- PostgreSQL target: `pg_dump` plus object-storage versioning.
