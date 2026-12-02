# Security Assessment

Scope: the InvoiceIQ application as delivered (single-tenant, demo-grade deployment). Invoice documents, email bodies, attachments and extracted text are all treated as **untrusted input**.

## Controls implemented

| Area | Control | Where | Verified by |
|---|---|---|---|
| Authentication | JWT (HS256, 8 h expiry); scrypt password hashing (n=2¹⁴, r=8, p=1, per-user salt); constant-time compare | `security.py` | `test_endpoints_require_authentication`, `test_bad_login…` |
| Authorization | RBAC with 4 roles; permission dependency on **every** API route; UI hides actions but the server enforces them | `security.require` | `test_rbac`, `test_exception_requires_manager…` |
| Financial controls | Duplicates and blocked vendors can never be approved; control failures need a manager "authorised exception", explicitly confirmed and audited; duplicate rules cannot be downgraded below REVIEW | `api/invoices.py`, `api/ops.py` | `test_duplicate_cannot_be_approved_even_by_admin`, `test_duplicate_control_cannot_be_downgraded` |
| Upload hardening | Type decided by **file signature** (not extension or client MIME); size limit; page limit; decompression-bomb pixel limit; min image size; encrypted PDFs refused | `ingestion/validation.py` | `test_validation_rejects_bad_files` |
| Path traversal | Content-addressed storage keys derived from SHA-256; resolved paths must stay inside the storage root; SPA static route checks containment | `services/storage.py`, `main.spa` | `test_spa_route_blocks_path_traversal` |
| Injection | SQLAlchemy parameterised queries only; no raw SQL with user input | all | `test_search_input_is_parameterised` |
| XSS | React escapes output; no `dangerouslySetInnerHTML`; CSP `default-src 'self'; script-src 'self'; frame-ancestors 'self'` | `main.py` | `test_security_headers` |
| CSRF | Bearer tokens in an `Authorization` header (not cookies), so cross-site requests carry no credentials | — | design |
| CORS | Explicit origin allowlist (`CORS_ORIGINS`); no wildcard; credentials disabled | `main.py` | config |
| Rate limiting | Sliding window on login (per IP and account) and upload (per user) | `security.RateLimiter` | `test_rate_limiter_blocks_bursts` |
| Secrets | Environment only (`.env` git-ignored); never returned by any API; Settings shows configured/not configured; production refuses a default/short `JWT_SECRET`, other environments replace it with a random one; no demo accounts in production | `config.py`, `bootstrap.py` | `test_bad_login_and_no_secrets_exposed` |
| Prompt injection | (1) Document passed to Claude inside `<document>` tags with a system prompt declaring it untrusted data; (2) model has **no tools**; (3) schema-constrained output; (4) every value must quote verbatim source text, else discarded; (5) rules make all decisions; (6) instruction-like text is detected and forces human review | `extraction/llm.py`, `analysis.py` | `test_prompt_injection_cannot_approve`, `test_llm_hallucinated_values_are_discarded` |
| Outbound email | Templates fill only verified fields; bank details and internal balances never included; sensitive messages need manager approval; sandbox by default; live mode sends only to allowlisted recipients | `services/comms.py` | `test_sensitive_communication…` |
| Email inbound | IMAP over TLS (993) with certificate verification and app password from env; Message-ID idempotency; messages marked `\Seen` only after successful ingestion | `email_ingest.py` | email tests (fixtures) |
| Logging | Structured JSON logs; query strings (may contain tokens) never logged; bank accounts masked in API and messages | `main.py` | review |
| Audit | Append-only `audit_logs` for decisions, corrections (before/after), exceptions, comms, logins, rule changes, vendor status | `services/audit.py` | review tests |
| Container | Non-root user (uid 10001); OCR models baked in (no runtime download); healthcheck; resource limits in compose | `Dockerfile` | build config |
| Dependencies | `pip-audit -r backend/requirements.txt` → **No known vulnerabilities found**; `npm audit --omit=dev` → **0 vulnerabilities** (run 2026-12-02) | — | command output |

## Remaining limitations / risks (honest list)

1. **JWT in sessionStorage**: readable by injected script if an XSS were found (mitigated by CSP and React escaping). Production: HttpOnly SameSite cookies plus a CSRF token.
2. **No token revocation / refresh**: tokens are valid until expiry (8 h). No MFA, no SSO.
3. **In-process rate limiter**: per-instance only; use Redis or a gateway when scaling out.
4. **Data at rest not encrypted** by the app (SQLite file and document store). Use disk/volume encryption or managed DB/object-storage encryption.
5. **No malware/AV scan** of uploads; PDFs are parsed by PyMuPDF (a C library). Production: sandboxed parsing worker plus ClamAV/ICAP.
6. **Retention**: no automatic purge. Policy recommendation: keep invoices and audit for the statutory period (e.g. 8 years under the Indian GST Act), purge email bodies after 90 days, and restrict document download to roles that need it.
7. **Single tenant**: no tenant isolation model.
8. **Prompt-injection detector** is pattern-based. It is a review trigger, not the primary defence (the primary defence is that AI cannot decide).
9. **Four-eyes principle** is enforced for payment-critical corrections (amount, currency, vendor, bank account): the corrector cannot approve. Other exceptions need one AP manager.
10. **Demo endpoints** (`/api/demo/*`, demo accounts) are disabled only when `APP_ENV=production` or `DEMO_TOOLS_ENABLED=false`, so they must be set correctly in any shared deployment.
