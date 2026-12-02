# Independent Review and Verification Report

Date: 2026-12-02 · Windows 11, Python 3.13, Node 20.18 · no Claude API key, no mailbox credentials, no Docker on this machine.

Method: read the problem statement and all source first, ignored the README's claims, wrote each suspected defect as a failing test against the code **as received**, then fixed it. Raw "before" output: [evidence/audit_before_fix.txt](evidence/audit_before_fix.txt) (45 of 48 probes failed; the 3 that passed stay as guards). H16–H18 and M07–M10 were found by reading the code and have no recorded "before" run; their fixes were verified by `test_imap.py`, `live_check.py` or inspection.

## 1. Verdict

| Question | Answer |
|---|---|
| Does it solve PS-1? | Yes. Real inputs (PDF, scan, email file) run through real logic to an explained decision, with a live run view, a history dashboard and more than four deliberate edge cases. |
| Was it safe as received? | **No.** Its own 106 tests and 50/50 evaluation passed while the same invoice could be paid twice, a 45% overcharge was approved automatically, and a PO balance could be driven negative. |
| Is it safe now? | No known critical defect remains. 171 tests pass, and 1,000 randomised invoices gave 0 unsafe approvals and 0 ledger violations. |

Nothing was faked: no hardcoded decisions, no simulated progress (the live view streams stored events), no fabricated dashboard numbers. One metric was flattering (M02).

## 2. Issue register

### Critical: money could leave wrongly

| ID | Defect and evidence | Root cause | Business impact | Fix |
|---|---|---|---|---|
| C01 | The same invoice was **approved twice** when a slow scan was overtaken by a native copy, or when a failed invoice was re-processed after re-submission (`{1: APPROVED, 2: APPROVED}`) | The duplicate check only looked at lower invoice IDs | Duplicate payment, the most expensive AP error | Compare with any approved invoice; check again under a vendor lock at approval; unique database constraint per vendor + number (`payment_claims`) |
| C02 | A reviewer typed in the number of an already paid invoice and approved without re-validating: HTTP 200 | Approval trusted results from before the correction | Duplicate payment by a clerk | Approval refused until re-validation has run on the corrected data |
| C03 | While a re-validation was queued, a clerk could approve a **blocked duplicate** | The new run had no rule results, so "no failed rules" was assumed | The "un-overridable" control was overridable | No decision without a completed run; the invoice is locked while queued |
| C04 | One item of a multi-line PO billed **45% above** the PO price: approved, "passed all 26 checks" | Any single-line invoice against a multi-line PO counted as "bundled" and skipped price and quantity checks | Undetected overcharging on ordinary split invoices | Bundled only if the line matches no PO line *and* the total equals the whole remaining balance |
| C05 | "Executive retreat catering" billed against an office-chair PO: approved | Same bundling rule | Paying for goods never ordered | Unmatched line goes to review |
| C06 | 28% tax instead of 18%, or 25,000 unordered freight, on a partial invoice: approved | Only the PO balance limited the total | Overpayment hidden inside the PO balance | New rule `ITEM_VALUE`: total vs PO value of exactly the billed items |
| C07 | Negative or zero totals could be approved; a negative one increases the PO balance | Only "total present" was checked | Corrupt ledger | Total must be greater than zero, also enforced at commitment |
| C08 | An invoice with no readable lines: "All 0 lines matched", approved | Empty list passed | Unverified payment | No lines goes to review |
| C09 | An invoice with **no total** could be approved manually | A missing amount returned "no commitment required" | Approval of an unknown amount outside the ledger | Refused |
| C10 | A **credit note** could be released for payment and consumed PO balance | Document type ignored on manual approval | Paying money the vendor owes us | Refused for every role |
| C11 | Re-processing a rejected or reversed invoice consumed 40,120 of PO balance while it stayed "Rejected" | Re-run ignored the human decision | PO budget silently lost | Manager-only, audited re-open with clean state |
| C12 | 6 parallel approvals: **5 succeeded**. 6 parallel reversals: PO committed amount became **−160,480** | Read-then-write without a lock | Double click corrupts the ledger | Row lock before every state change + unique constraint |
| C13 | Crash after the decision was saved: on restart the approved invoice flipped to "Needs review" because of its own commitment | Run executed again from the start | Decision and ledger disagree | Decided runs only finish their bookkeeping |

### High

| ID | Defect | Fix |
|---|---|---|
| H01 | Server killed during processing and restarted within 5 minutes: the invoice stayed "Processing" for ever and demo reset was blocked. | Immediate recovery at start, heartbeat and periodic recovery |
| H02 | A document that crashes the worker was retried for ever | Fails after 3 attempts |
| H03 | A retry stored every rule result twice | Cleared at the start of each attempt |
| H04 | A clerk could edit the bank account to the one on file and the fraud check passed; the same person could correct an amount and approve it | `CORRECTION_CONTROL`: payment-critical corrections need a different AP manager |
| H05 | A currency without a configured limit had **no** limit | No limit means no automatic approval |
| H06 | Downgrading one rule let an invoice without a PO be approved outside the ledger | `CONTROLS_COMPLETE` fail-safe: essential checks must actually have run |
| H07 | Invalid rule settings (text, infinity) were activated and would break every later invoice | Strict validation; essential controls cannot be downgraded |
| H08 | An unknown seller that merely *mentioned* an approved vendor was treated as that vendor; one shared word gave a 100% "fuzzy" match | Stricter similarity; a body-text mention or a name/tax-ID conflict goes to review |
| H09 | A second, fraudulent bank account printed below the real one was ignored | Every printed account is compared (IBAN included) |
| H10 | If Claude and the layout parser disagreed on the **total**, the invoice was still approved | Uncertain payment-critical fields always go to review |
| H11 | Claude line values such as "1,000" would have crashed processing | Numbers normalised; unusable values dropped |
| H12 | Signature logos in real emails became "invoices" | Embedded images ignored, with the reason shown |
| H13 | Draft messages told vendors the PO's authorised, committed and remaining amounts, although the documentation said never | Vendor-safe wording |
| H14 | `start.ps1` ran with a **published JWT secret**: anybody could forge an admin token | A random secret is generated when none is set |
| H15 | Login tokens were accepted in the URL of every page, not just streams and files | Restricted |
| H16 | IMAP and SMTP did not verify the server's TLS certificate, so the mailbox password could be intercepted | Verified; tested to refuse *before* the login is sent |
| H17 | Correction form opened on an invoice that was still processing: saving would have **blanked every field** | Form reads current values when opened |
| H18 | One dropped connection froze the live run view for good | Falls back to polling the same stored events |

### Medium (all fixed)

M01 a PO picked by a reviewer was explained as "Invoice quotes PO…" · M02 human-corrected invoices counted as straight-through on the dashboard · M03 the rounding tolerance in Settings had no effect on totals · M04 bad corrections (31 February, NaN, negative) gave a server error or were accepted · M05 PO import accepted unknown statuses · M06 scans: "Bil1 No." and "3.042.00" misread · M07 vendor emails were sent before the decision was saved · M08 login limit was shared by everybody behind one proxy · M09 Claude would have been called for non-invoices and repeated files · M10 no way to reverse or re-open in the UI.

## 3. Coverage of the 22 review areas

| Areas | Result |
|---|---|
| 1 Problem statement · 2 Architecture | Meets PS-1. One process, one database and a job table is right for this scope. |
| 3 End to end · 4 Email | Working. The IMAP client is now tested against a real TLS socket server: login, search, fetch, flagging, lost connection, wrong certificate, wrong password. Not tested with a real provider. |
| 5 OCR and extraction | Native PDFs 149/149 fully correct on three random sets; scans 87/91. Synthetic documents only. |
| 6–11 Matching, finance, duplicates, balance, concurrency, precedence | C01–C13, H05, H06, H08. Verified by tests and the fuzzer. |
| 12 Explainability · 13 Human review · 14 Live events · 15 Dashboard | M01, H04, H17, H18, M02, M10. Verified in a browser. |
| 16 Security · 17 Prompt injection | H13–H16. Document text cannot decide anything; instruction-like text is held for review, now also when wrapped over two lines. |
| 18 Recovery · 19 Scale · 20 Deployment | H01, H02 verified by killing the real server. Single-node by design. All pinned packages resolve for Linux / Python 3.12; the **image itself has never been built**. |
| 21 UX · 22 Tests | The original tests were real but came from the same assumptions as the code. The new ones attack those assumptions. |

## 4. Commands run and results (final code)

| Command | Result |
|---|---|
| `cd backend && python -m pytest` | **171 passed**, 0 failed, 79 s (106 original + 65 new) |
| `python scripts/evaluate.py` | Decisions **50/50**, false auto-approvals 0, PO match 39/39, review rate 21/50 (unchanged by the stricter rules) |
| `python scripts/decision_fuzz.py --n 250 --seed 1` (also 2, 3, 4) | 1,000 invoices, 4 workers: **0 unsafe approvals** out of 458 injected billing errors, **0 ledger violations**, 1 of 494 correct invoices held (same vendor, amount and PO within 3 days). [evidence](evidence/decision_fuzz.txt) |
| `python scripts/live_check.py` | **9/9**: server killed during OCR and restarted, four-eyes, reversal, broken stream, no browser errors. [evidence](evidence/live_check.txt) |
| `python scripts/ui_smoke.py http://127.0.0.1:8012` | 20 screenshots, no browser errors, 0 server errors; started on a copy of the existing database (upgrade works) |
| `python scripts/robustness_eval.py --n 80 --seed 777` | All fields correct: native 50/50, scans 29/30. Seed 777 was not used while fixing |
| same, seeds 4242 and 2027 | Native 48/48 and 51/51; scans 31/32 and 27/29 (2027 was 23/29 before) |
| `npm run build` | Type check and build pass |
| `pip download -r backend/requirements.txt --python-version 3.12 --platform manylinux…` | All packages resolve |

Note on the fuzzer: its first run reported 9 "unsafe" cases. They were a mistake in the harness (that layout never prints the altered bank account), corrected before the runs above. Its errors are injected independently of the rules, but the documents still come from this project's templates.

## 5. Unresolved

| # | Item | Severity | Next step |
|---|---|---|---|
| 1 | Docker image never built; no cloud deployment yet | High | Build and deploy |
| 2 | Claude extraction never ran against the real API (request and parsing tested with the real SDK over a local transport) | Medium. The app works without it | Needs an API key |
| 3 | No real mailbox tried | Medium. | Needs an app password |
| 4 | Accuracy is measured on synthetic documents only | Medium | Test with real invoice layouts |
| 5 | Several invoices in one PDF go to review but are not split; ambiguous dates are read day-first; a vendor that reuses the same number every year is blocked as a duplicate | Low, all fail safe | Roadmap |
| 6 | Line items cannot be corrected in the UI; the reviewer approves as an exception or rejects | Low | Roadmap |
| 7 | SQLite, single node; PostgreSQL untested; no schema migrations | Low for this purpose | Roadmap |
| 8 | A public demo shows its admin login on the sign-in page by design, so visitors can reset data | Low | By design |

## 6. Deployment note

OCR needs about 1–2 GB of memory on the host. After deploying, process one scanned and one native invoice to confirm both paths.
