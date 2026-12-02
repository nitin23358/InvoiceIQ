# Business Rules

All rules are deterministic Python functions (`backend/app/engine/rules.py`) that return `PASS`, `FAIL` or `NA` (not applicable), with a plain-English message, `expected`, `actual`, `discrepancy` and evidence. The catalogue and defaults are in `engine/catalog.py`. Configuration is a **versioned rule set** (Settings page → "Activate as vN"). Every decision records the version it used.

## Precedence

| Severity | Effect of a FAIL | Example |
|---|---|---|
| **BLOCK** | Invoice **REJECTED**: must not be paid | duplicate invoice, blocked vendor, closed PO, not an invoice |
| **REVIEW** | **REVIEW_REQUIRED**: a human decides | over PO balance, price above tolerance, bank change |
| **WARN** | Noted on the decision; does not stop approval | currency assumed from vendor master |
| **INFO** | Observation | — |

`decision = REJECTED if any BLOCK failed, else REVIEW_REQUIRED if any REVIEW failed, else APPROVED.`
All stages always run, so a rejected invoice still shows every other finding. Within a severity, the explanation leads with the most business-critical finding (duplicates → vendor status → document type → PO status → bank change → injection → near-duplicate → PO balance → …).

Technical outcomes are **separate** from business decisions. Unreadable documents become `FAILED / INVALID_DOCUMENT` and exhausted retries become `FAILED / TECHNICAL_FAILURE`. Neither is a rejection.

## Rule catalogue (rule set v1)

| Stage | Code | Rule | Default | Notes |
|---|---|---|---|---|
| Field validation | DOC_TYPE | Document is an invoice | BLOCK | Credit notes are downgraded to REVIEW (policy `credit_notes_require_review`) |
| | PROMPT_INJECTION | No embedded instructions | REVIEW | Detected text is ignored by extraction; the invoice is still held for a human |
| | EXTRACTION_QUALITY | Quality score ≥ 70 | REVIEW | Also fails if a payment-critical field is uncertain or the two extractors disagree on it. Score = completeness 35 + arithmetic 25 + OCR 15 + evidence 10 + field confidence 15 (± extractor agreement) |
| | REQ_INVOICE_NUMBER | Invoice number present | REVIEW | Needed for duplicate control |
| | REQ_INVOICE_DATE | Valid date present | REVIEW | Impossible dates (31/02) are detected, not guessed |
| | INVOICE_DATE_RANGE | Not in the future (+3 d grace), not > 365 d old | REVIEW | |
| | REQ_TOTAL | Total present and greater than zero | REVIEW | |
| | CORRECTION_CONTROL | Amount, currency, vendor and bank account not changed by a reviewer | REVIEW | Otherwise a *different* AP manager must approve |
| | ARITH_LINE_MATH | qty × unit price = line amount (± 1.00) | REVIEW | |
| | ARITH_LINES_SUBTOTAL | Σ lines = subtotal (± 1.00) | REVIEW | |
| | ARITH_TAX | Each printed tax component (e.g. "SGST @ 9%") = rate × taxable value (± 1.00) | REVIEW | Falls back to line tax rates |
| | ARITH_TOTAL | subtotal − discount + shipping + tax = total (± 1.00 rounding) | REVIEW | Rounding within tolerance passes with an explicit note |
| Vendor | VENDOR_IDENTIFIED | Vendor in master (tax ID → name/alias → fuzzy ≥ 90 → header scan) | REVIEW | Tax-ID or name conflict also fails; a vendor found only in the document text fails |
| | VENDOR_STATUS | Vendor APPROVED | REVIEW | **BLOCK** if the vendor is BLOCKED |
| | VENDOR_BANK_DETAILS | Invoice bank account = master | REVIEW | Fraud signal; message advises call-back on known contact details |
| | REQ_CURRENCY | Currency stated | WARN | Vendor default assumed and flagged |
| Duplicates | DUP_EXACT_FILE | SHA-256 not seen before | BLOCK | |
| | DUP_BUSINESS | vendor + normalised number + amount (± 1.00) unique | BLOCK | Compared with earlier invoices and with *any* approved one; repeated under lock at approval and enforced by a unique database constraint. Same number with a different amount → REVIEW (revision or reuse); prior rejected → REVIEW (resubmission) |
| | DUP_NEAR | No near-duplicate | REVIEW | Signals: OCR look-alike numbers (O/0, I/1, S/5…), revision suffix (…-R1), corroborated by same amount (±1%), date within 45 d or same PO; or same amount + PO within 3 d. Sequential numbers are **not** signals. |
| PO matching | PO_REFERENCE | PO identified | REVIEW | Explicit → normalised → candidates. Ambiguous (top-2 within 15 points) or inferred → review (`allow_auto_approve_inferred_po=false`) |
| | PO_STATUS | PO OPEN | BLOCK | CLOSED / CANCELLED |
| | PO_EXPIRY | Invoice date within PO validity | REVIEW | |
| | PO_VENDOR | PO issued to this vendor | REVIEW | |
| | PO_CURRENCY | Currency = PO currency | REVIEW | Price/quantity/balance checks become NA |
| Financial | LINE_MATCH | Each invoice line maps to a PO line (item code, or description ≥ 70% similar) | REVIEW | A single line that matches no line of a multi-line PO is accepted as bundled only if its total equals the remaining PO balance. No readable lines → review |
| | LINE_PRICE | Unit price ≤ PO price × (1 + 2%) | REVIEW | Over-charge amount computed; increases within tolerance are noted |
| | LINE_QTY | Already invoiced + this ≤ PO qty × (1 + 0%) | REVIEW | Cumulative across approved invoices |
| | ITEM_VALUE | Total ≤ PO value (price + tax) of exactly the billed items, + 2% | REVIEW | Catches unordered charges and higher tax rates inside the PO balance |
| | PO_BALANCE | Invoice total ≤ remaining + min(1% of PO, 1,000) | REVIEW | Remaining = authorised − committed (approved invoices) |
| | HIGH_VALUE | Total ≤ auto-approval limit (INR 5,00,000 / USD 25,000) | REVIEW | Needs AP manager. No limit for a currency = never automatic |
| | CONTROLS_COMPLETE | Every essential check was actually performed | REVIEW | Fail-safe against skipped (NA) checks |

## Worked example: cumulative authorisation (Showcase 2)

```
PO-2026-0115 authorised            INR 1,00,300.00
Invoice PCI/INV/2611 approved       INR   60,180.00   → committed 60,180.00
Remaining authorisation             INR   40,120.00
Invoice PCI/INV/2648                INR   47,642.50
Excess                              INR    7,522.50 (> tolerance 1,000.00)
Decision: REVIEW_REQUIRED
"Approving this invoice would exceed the authorisation on PO-2026-0115 by INR 7,522.50.
 PO authorised INR 1,00,300.00; previously committed INR 60,180.00; remaining INR 40,120.00;
 this invoice INR 47,642.50."
```

## Human review controls

| Action | Who | Control |
|---|---|---|
| Correct extracted fields | clerk+ | Reason required; original value, user and time kept; re-validation re-runs all rules |
| Select PO | clerk+ | Reason required; all rules re-run against the selected PO |
| Reject | clerk+ | Reason required |
| Approve with only data-quality findings (e.g. arithmetic after verification) | clerk+ | Reason required; PO commitment still atomic |
| Approve despite a control failure (PO_BALANCE, ITEM_VALUE, LINE_MATCH, LINE_PRICE, LINE_QTY, HIGH_VALUE, CORRECTION_CONTROL, REQ_INVOICE_NUMBER, DUP_NEAR, VENDOR_BANK_DETAILS, PROMPT_INJECTION, VENDOR_STATUS, PO_*, DOC_TYPE) | **AP manager / admin only** | Must tick "authorised exception"; audited as `AUTHORISED_EXCEPTION` |
| Approve a duplicate (DUP_EXACT_FILE / DUP_BUSINESS), a BLOCKED or unknown vendor, a credit note, or an invoice without PO or positive total | **nobody** | Hard control (HTTP 403 / 422) |
| Approve after correcting payment-critical data yourself | **nobody** | A second AP manager must approve |
| Reverse an approval / re-open a final decision | AP manager | Reason or audit entry; PO amount released |
| Change rule set | admin | New immutable version; essential controls cannot be downgraded below REVIEW; values are validated |
| Send vendor message | AP manager | Sandbox by default; live mode only to allowlisted recipients |
