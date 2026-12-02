"""Invoice processing workflow: a deterministic state machine whose every stage emits
persisted events (STARTED / COMPLETED / FAILED / SKIPPED) with real timings and outputs."""
from __future__ import annotations

import logging
import time
from contextlib import contextmanager
from datetime import date
from decimal import Decimal

from sqlalchemy import delete, select
from sqlalchemy.orm.attributes import flag_modified
from sqlalchemy.orm import Session

from ..extraction.analysis import arithmetic_checks, assess_quality, classify, detect_prompt_injection, reconcile
from ..extraction.heuristic import extract_heuristic
from ..extraction.llm import LLMInvalidOutput, LLMTransientError, LLMUnavailable, extract_llm, llm_configured
from ..extraction.parsing import norm_invoice_number
from ..extraction.schema import ExtractionResult, FieldValue, LineItem
from ..extraction.text import (
    OCRUnavailableError,
    TextExtractionError,
    assemble,
    image_ocr_pass,
    pdf_native_pass,
    pdf_ocr_pass,
)
from ..ingestion.intake import emit
from ..ingestion.validation import InvalidDocument, validate_document
from ..models import (
    Document,
    Invoice,
    InvoiceLine,
    MatchCandidate,
    ProcessingRun,
    ReviewTask,
    RuleResult,
    utcnow,
)
from ..money import D, fmt_money, q2
from ..services import comms
from ..services.audit import audit
from ..services.storage import storage
from .controls import lock_invoice, recheck
from .decision import aggregate, commit_po, load_rule_set, summarize
from .matching import match_lines, resolve_po, resolve_vendor
from .rules import Ctx, Outcome, controls_complete, duplicate_rules, field_rules, financial_rules, mk, po_rules, set_bundled, vendor_rules

log = logging.getLogger("invoiceiq.pipeline")


class TransientError(Exception):
    """Retryable failure (OCR engine, database lock, ...)."""


def today() -> date:
    return date.today()


class Pipeline:
    def __init__(self, db: Session, run_id: int):
        self.db = db
        self.run = db.get(ProcessingRun, run_id)
        self.inv = db.get(Invoice, self.run.invoice_id)
        self.doc = db.get(Document, self.inv.document_id)
        self.outcomes: list[Outcome] = []
        self.text = None

    # ------------------------------------------------------------------ stage helper
    @contextmanager
    def stage(self, name: str):
        run, db = self.run, self.db
        run.current_stage = name
        emit(db, run, name, "STARTED", f"{name.replace('_', ' ').title()} started")
        db.commit()
        t0 = time.perf_counter()
        out = {"message": "", "data": None, "level": "info"}
        try:
            yield out
        except Exception as exc:
            db.rollback()
            ms = int((time.perf_counter() - t0) * 1000)
            msg = getattr(exc, "message", None) or str(exc)
            emit(db, run, name, "FAILED", msg[:1000], {"error_type": type(exc).__name__}, "error", ms)
            db.commit()
            raise
        ms = int((time.perf_counter() - t0) * 1000)
        emit(db, run, name, "COMPLETED", out["message"], out["data"], out["level"], ms)
        db.commit()

    def skipped(self, name: str, message: str):
        emit(self.db, self.run, name, "SKIPPED", message)
        self.db.commit()

    def record(self, outcomes: list[Outcome]) -> dict:
        self.outcomes.extend(outcomes)
        for o in outcomes:
            self.db.add(RuleResult(invoice_id=self.inv.id, run_id=self.run.id, code=o.code, name=o.name, stage=o.stage,
                                   severity=o.severity, outcome=o.outcome, message=o.message, expected=o.expected,
                                   actual=o.actual, discrepancy=o.discrepancy, evidence=o.evidence))
        failed = [o for o in outcomes if o.failed]
        return {
            "checks": [{"code": o.code, "name": o.name, "outcome": o.outcome, "severity": o.severity, "message": o.message,
                        "expected": o.expected, "actual": o.actual, "discrepancy": o.discrepancy} for o in outcomes],
            "passed": sum(1 for o in outcomes if o.outcome == "PASS"),
            "failed": len(failed),
        }

    @staticmethod
    def _level(outcomes: list[Outcome]) -> str:
        sev = {o.severity for o in outcomes if o.failed}
        return "error" if "BLOCK" in sev else "warn" if sev else "info"

    @staticmethod
    def _msg(outcomes: list[Outcome], ok: str) -> str:
        failed = [o for o in outcomes if o.failed]
        if not failed:
            return ok
        return f"{len(failed)} issue(s): " + " | ".join(o.message for o in failed[:2])

    # ------------------------------------------------------------------ main
    def execute(self):
        db, run, inv = self.db, self.run, self.inv
        if run.decision is not None:  # interrupted after the decision was committed: just finish the bookkeeping
            self._finish(None)
            return
        if inv.final_decision or inv.effective_decision == "APPROVED":
            run.status, run.finished_at = "COMPLETED", utcnow()
            emit(db, run, "COMPLETED", "COMPLETED", f"Nothing to do - the invoice was already {inv.effective_decision} when this run started")
            inv.processing_status = "DECIDED"
            db.commit()
            return
        db.execute(delete(RuleResult).where(RuleResult.run_id == run.id))  # leftovers of an earlier attempt of this run
        run.status = "RUNNING"
        run.started_at = run.started_at or utcnow()
        run.attempt += 1
        inv.processing_status = "PROCESSING"
        version, cfg = load_rule_set(db)
        run.rule_version = version
        db.commit()
        t_start = time.perf_counter()
        ctx = Ctx(db=db, inv=inv, cfg=cfg, today=today())
        try:
            if run.trigger == "RERUN":
                self._reuse_extraction(ctx)
            else:
                self._extract(ctx)
            self._validate(ctx)
            self._decide(ctx)
        except InvalidDocument as exc:
            self._document_failure(exc)
            return
        self._finish(int((time.perf_counter() - t_start) * 1000))

    def _finish(self, elapsed_ms: int | None):
        db, run, inv = self.db, self.run, self.inv
        comms.send_ready(db, inv.id)  # after the decision is durable, so a rollback can never follow a sent message
        run.status = "COMPLETED"
        run.finished_at = utcnow()
        run.current_stage = "COMPLETED"
        if elapsed_ms is not None:
            inv.processing_ms = (inv.processing_ms or 0) + elapsed_ms
        emit(db, run, "COMPLETED", "COMPLETED", f"Workflow completed - decision {inv.decision}",
             {"decision": inv.decision, "summary": inv.decision_summary})
        db.commit()

    # ------------------------------------------------------------------ extraction
    def _extract(self, ctx: Ctx):
        db, inv, doc = self.db, self.inv, self.doc
        data = storage().get(doc.storage_key)

        with self.stage("DOCUMENT_VALIDATION") as st:
            info = validate_document(data, doc.mime_type)
            doc.page_count = info["pages"]
            st["message"] = (f"{doc.mime_type} - {info['pages']} page(s), {info['size'] / 1024:.0f} KB; file signature, "
                             "encryption and integrity checks passed" + (" (PDF structure repaired)" if info.get("repaired") else ""))
            st["data"] = info

        need: list[int] = []
        rows, pages = [], []
        with self.stage("TEXT_EXTRACTION") as st:
            if doc.mime_type == "application/pdf":
                try:
                    rows, pages, need = pdf_native_pass(data)
                except TextExtractionError as exc:
                    raise InvalidDocument("CORRUPTED", str(exc)) from exc
                st["message"] = (f"Embedded text found on {len(pages)} of {len(pages) + len(need)} page(s)"
                                 + (f"; page(s) {', '.join(map(str, need))} are scanned images and need OCR" if need else ""))
                st["data"] = {"native_pages": [p.page for p in pages], "ocr_pages": need,
                              "native_chars": sum(p.char_count for p in pages)}
            else:
                need = [1]
                st["message"] = "Image file - no embedded text layer; OCR required"
                st["data"] = {"ocr_pages": [1]}

        if need:
            with self.stage("OCR_PROCESSING") as st:
                try:
                    if doc.mime_type == "application/pdf":
                        r2, p2 = pdf_ocr_pass(data, need)
                    else:
                        r2, p2 = image_ocr_pass(data)
                except OCRUnavailableError as exc:
                    raise TransientError(str(exc)) from exc
                except TextExtractionError as exc:
                    raise InvalidDocument("CORRUPTED", str(exc)) from exc
                rows, pages = rows + r2, pages + p2
                confs = [p.ocr_confidence for p in p2 if p.ocr_confidence is not None]
                rot = [f"page {p.page} rotated {p.rotation_corrected} deg" for p in p2 if p.rotation_corrected]
                skew = [f"page {p.page} deskewed {p.deskew_degrees:+.1f} deg" for p in p2 if p.deskew_degrees]
                mean_conf = sum(confs) / len(confs) if confs else 0
                st["message"] = (f"OCR read {sum(p.char_count for p in p2)} characters from {len(p2)} page(s); mean confidence "
                                 f"{mean_conf:.1%}" + (f"; {', '.join(rot + skew)}" if rot or skew else ""))
                st["data"] = {"pages": [p.__dict__ for p in p2], "engine": "RapidOCR (PP-OCR, ONNX)"}
                st["level"] = "warn" if mean_conf < 0.85 else "info"
        else:
            self.skipped("OCR_PROCESSING", "Not needed - every page has an embedded text layer")

        self.text = assemble(rows, pages)
        if sum(p.char_count for p in self.text.pages) < 15:
            raise InvalidDocument("EMPTY", "No readable text was found in the document (blank or unreadable pages).")

        with self.stage("CLASSIFICATION") as st:
            ctx.classification = classify(self.text)
            inv.doc_type = ctx.classification["type"]
            st["message"] = (f"Classified as {inv.doc_type.replace('_', ' ')} ({ctx.classification['confidence']} confidence): "
                             + "; ".join(ctx.classification["reasons"]))
            st["data"] = ctx.classification
            st["level"] = "info" if inv.doc_type == "invoice" else "warn"

        with self.stage("STRUCTURED_EXTRACTION") as st:
            h = extract_heuristic(self.text)
            l, llm_note = None, None
            use_llm = llm_configured()
            if use_llm and inv.doc_type not in ("invoice", "credit_note"):
                use_llm, llm_note = False, "AI extraction skipped: the document is not an invoice"
            elif use_llm and self._known_file():
                use_llm, llm_note = False, "AI extraction skipped: this exact file was already processed"
            if use_llm:
                try:
                    l = extract_llm(self.text)
                except (LLMUnavailable, LLMInvalidOutput, LLMTransientError) as exc:
                    llm_note = f"LLM extraction unavailable ({type(exc).__name__}: {str(exc)[:160]}); continued with the layout parser only"
            merged, comparison = reconcile(h, l)
            ctx.injection = detect_prompt_injection(self.text)
            ctx.quality = assess_quality(merged, self.text, comparison, D(ctx.cfg["tolerances"]["rounding_abs"]))
            self._apply_extraction(merged)
            ctx.extracted = self._extracted_json(merged, ctx)
            if l is not None:
                inv.llm_cost_usd = (inv.llm_cost_usd or 0) + float(l.meta.get("approx_cost_usd") or 0)
            inv.extraction_method = merged.method if l is not None else "layout-parser"
            present = [k for k, v in merged.fields.items() if v.present]
            st["message"] = (f"Extracted {len(present)} fields and {len(merged.lines)} line item(s) "
                             f"[{'layout parser + Claude, cross-checked' if l is not None else 'layout parser'}]; "
                             f"quality score {ctx.quality['score']}/100"
                             + (f"; missing: {', '.join(ctx.quality['missing_required'])}" if ctx.quality["missing_required"] else "")
                             + (f". {llm_note}" if llm_note else "")
                             + ("" if llm_configured() or llm_note else "; Claude extraction not configured (no API key)"))
            st["data"] = {
                "fields": {k: {"value": v.value, "confidence": v.confidence, "method": v.method} for k, v in merged.fields.items()},
                "line_items": [li.to_dict() for li in merged.lines][:30],
                "quality": {k: ctx.quality[k] for k in ("score", "components", "missing_required", "low_confidence_fields")},
                "extractor_comparison": comparison,
                "prompt_injection_hits": len(ctx.injection),
            }
            st["level"] = "warn" if (llm_note or ctx.quality["score"] < ctx.cfg["thresholds"]["min_extraction_quality"]) else "info"
        db.commit()

    def _known_file(self) -> bool:
        return self.db.scalar(select(Document.id).where(Document.sha256 == self.doc.sha256, Document.id != self.doc.id).limit(1)) is not None

    def _apply_extraction(self, res: ExtractionResult):
        inv, db = self.inv, self.db

        def v(name):
            return res.value(name)

        # a fresh reading of the document replaces earlier reviewer corrections (kept in the history)
        inv.corrections = [{**c, "superseded": True} for c in inv.corrections] if inv.corrections else inv.corrections
        inv.vendor_name_raw = v("vendor_name")
        inv.vendor_tax_id = v("vendor_tax_id")
        inv.invoice_number = v("invoice_number")
        inv.invoice_number_norm = norm_invoice_number(inv.invoice_number) or None
        inv.invoice_date = date.fromisoformat(v("invoice_date")) if v("invoice_date") else None
        inv.due_date = date.fromisoformat(v("due_date")) if v("due_date") else None
        inv.po_number_raw = v("po_number")
        inv.currency = v("currency")
        for f in ("subtotal", "discount", "shipping", "tax_amount", "total_amount"):
            setattr(inv, f, q2(D(v(f))) if v(f) is not None else None)
        inv.payment_terms = v("payment_terms")
        inv.bank_account = v("bank_account")
        inv.bank_ifsc = v("bank_ifsc")
        inv.ocr_used = bool(self.text and self.text.ocr_used)
        inv.ocr_confidence = self.text.ocr_confidence if self.text else None
        inv.lines = [  # replacing the collection deletes previous lines (delete-orphan)
            InvoiceLine(line_no=i + 1, item_code=li.item_code, description=li.description[:500],
                        quantity=D(li.quantity) if li.quantity not in (None, "") else None,
                        unit_price=D(li.unit_price) if li.unit_price not in (None, "") else None,
                        tax_rate=D(li.tax_rate) if li.tax_rate not in (None, "") else None,
                        amount=D(li.amount) if li.amount not in (None, "") else None)
            for i, li in enumerate(res.lines)
        ]
        db.flush()

    def _extracted_json(self, res: ExtractionResult, ctx: Ctx) -> dict:
        d = res.to_dict()
        d["classification"] = ctx.classification
        d["quality"] = ctx.quality
        d["prompt_injection"] = ctx.injection
        d["text_summary"] = self.text.summary() if self.text else None
        d["text"] = self.text.text[:50_000] if self.text else None
        self.inv.extracted = d
        self.inv.extraction_quality = ctx.quality.get("score")
        return d

    def _reuse_extraction(self, ctx: Ctx):
        """Re-run validation on stored (possibly reviewer-corrected) data without re-extracting."""
        inv = self.inv
        for name in ("DOCUMENT_VALIDATION", "TEXT_EXTRACTION", "OCR_PROCESSING", "CLASSIFICATION"):
            self.skipped(name, "Re-validation run - reusing the stored document analysis")
        with self.stage("STRUCTURED_EXTRACTION") as st:
            ext = dict(inv.extracted or {})
            fields = ext.get("fields") or {}
            ctx.classification = ext.get("classification") or {"type": inv.doc_type or "invoice"}
            ctx.injection = ext.get("prompt_injection") or []
            res = ExtractionResult(method=ext.get("method", "stored"))
            current = {
                "vendor_name": inv.vendor_name_raw, "vendor_tax_id": inv.vendor_tax_id, "invoice_number": inv.invoice_number,
                "invoice_date": inv.invoice_date.isoformat() if inv.invoice_date else None,
                "due_date": inv.due_date.isoformat() if inv.due_date else None, "po_number": inv.po_number_raw,
                "currency": inv.currency, "subtotal": inv.subtotal, "discount": inv.discount, "shipping": inv.shipping,
                "tax_amount": inv.tax_amount, "total_amount": inv.total_amount, "bank_account": inv.bank_account,
                "bank_ifsc": inv.bank_ifsc, "payment_terms": inv.payment_terms,
            }
            for k, val in current.items():
                if val is None:
                    continue
                prev = fields.get(k) or {}
                res.fields[k] = FieldValue(value=str(val), raw=prev.get("raw"), score=float(prev.get("score") or 0.9),
                                           evidence=prev.get("evidence"), method=prev.get("method") or "stored", note=prev.get("note"))
            res.lines = [LineItem(description=li.description, item_code=li.item_code,
                                  quantity=None if li.quantity is None else str(li.quantity),
                                  unit_price=None if li.unit_price is None else str(li.unit_price),
                                  tax_rate=None if li.tax_rate is None else str(li.tax_rate),
                                  amount=None if li.amount is None else str(li.amount)) for li in inv.lines]
            res.meta = ext.get("meta") or {}

            class _T:  # minimal text-summary shim for quality scoring
                ocr_used = bool(inv.ocr_used)
                ocr_confidence = inv.ocr_confidence

            ctx.quality = assess_quality(res, _T(), (ext.get("quality") or {}).get("comparison") or {},
                                         D(ctx.cfg["tolerances"]["rounding_abs"]))
            ext["quality"] = ctx.quality
            ext["fields"] = {**fields, **{k: v.to_dict() for k, v in res.fields.items()}}
            inv.extracted = ext
            inv.extraction_quality = ctx.quality["score"]
            ctx.extracted = ext
            n_corr = len(inv.corrections or [])
            st["message"] = (f"Using stored extraction{f' with {n_corr} reviewer correction(s)' if n_corr else ''}; "
                             f"quality score {ctx.quality['score']}/100")
            st["data"] = {"corrections": inv.corrections or [], "quality": ctx.quality["score"]}

    # ------------------------------------------------------------------ validation
    def _validate(self, ctx: Ctx):
        db, inv = self.db, self.inv
        with self.stage("FIELD_VALIDATION") as st:
            outs = [o for o in field_rules(ctx) if o.code != "REQ_CURRENCY"]
            st["data"] = self.record(outs)
            st["message"] = self._msg(outs, f"All {st['data']['passed']} field and arithmetic checks passed")
            st["level"] = self._level(outs)

        with self.stage("VENDOR_VERIFICATION") as st:
            vm = resolve_vendor(db, inv.vendor_name_raw, inv.vendor_tax_id, (inv.extracted or {}).get("text") or "")
            ctx.vendor_match = vm
            inv.vendor_id = vm.vendor.id if vm.vendor else None
            inv.vendor_match_method = vm.method
            db.flush()
            db.refresh(inv)
            # Currency fallback from the vendor master (explicitly flagged, never silent)
            if not inv.currency and vm.vendor and ctx.cfg["policies"].get("vendor_currency_fallback", True):
                inv.currency = vm.vendor.default_currency
                ctx.extracted.setdefault("fields", {})["currency"] = {
                    "value": inv.currency, "method": "vendor_master", "confidence": "LOW", "score": 0.5,
                    "note": "Not stated on invoice; vendor default currency assumed"}
                inv.extracted = ctx.extracted
                flag_modified(inv, "extracted")  # changed in place
            cur_f = (ctx.extracted.get("fields") or {}).get("currency") or {}
            if cur_f.get("method") == "vendor_master":
                cur = mk(ctx, "REQ_CURRENCY", False, f"No currency is stated on the invoice; {inv.currency} assumed from the vendor master.",
                         actual=inv.currency)
            elif inv.currency:
                cur = mk(ctx, "REQ_CURRENCY", True, f"Currency {inv.currency}.", actual=inv.currency)
            else:
                cur = mk(ctx, "REQ_CURRENCY", False, "Currency could not be determined.")
            outs = vendor_rules(ctx) + [cur]
            st["data"] = {"vendor": vm.vendor.name if vm.vendor else None, "vendor_code": vm.vendor.vendor_code if vm.vendor else None,
                          "method": vm.method, "match_score": vm.score, "detail": vm.detail, **self.record(outs)}
            st["message"] = (f"{vm.detail}. " if vm.vendor else "") + self._msg(outs, "Vendor is approved and bank details match")
            st["level"] = self._level(outs)

        with self.stage("DUPLICATE_CHECK") as st:
            outs = duplicate_rules(ctx)
            if ctx.duplicate_of is not None:
                inv.duplicate_of_id = ctx.duplicate_of.id
            st["data"] = self.record(outs)
            st["message"] = self._msg(outs, "No duplicates: file hash, vendor + invoice number and near-duplicate checks are clear")
            st["level"] = self._level(outs)

        with self.stage("PO_MATCHING") as st:
            pm = resolve_po(db, inv, ctx.cfg)
            ctx.po_match = pm
            inv.po_id = pm.po.id if pm.po else None
            inv.po_match_method = pm.method if pm.po or pm.ambiguous else None
            db.flush()
            db.refresh(inv)
            db.execute(delete(MatchCandidate).where(MatchCandidate.invoice_id == inv.id))
            for rank, c in enumerate(pm.candidates, start=1):
                db.add(MatchCandidate(invoice_id=inv.id, run_id=self.run.id, po_id=c.po.id, rank=rank, score=c.score,
                                      method="CANDIDATE", reasons=c.reasons, selected=bool(pm.po and c.po.id == pm.po.id)))
            if pm.po:
                ctx.line_matches = match_lines(inv.lines, pm.po)
                for m in ctx.line_matches:
                    li = inv.lines[m.invoice_line_idx]
                    li.matched_po_line_id = m.po_line.id if m.po_line else None
                    li.match_score = m.score
                set_bundled(ctx)
            outs = po_rules(ctx)
            st["data"] = {
                "method": pm.method, "po": pm.po.po_number if pm.po else None, "detail": pm.detail, "ambiguous": pm.ambiguous,
                "candidates": [{"po": c.po.po_number, "score": c.score, "reasons": c.reasons} for c in pm.candidates],
                "line_matches": [{"line": m.invoice_line_idx + 1, "po_line": m.po_line.description if m.po_line else None,
                                  "score": m.score, "reason": m.reason} for m in ctx.line_matches],
                "bundled": ctx.bundled, **self.record(outs)}
            st["message"] = pm.detail + ("" if not [o for o in outs if o.failed] else " | " + self._msg(outs, ""))
            st["level"] = self._level(outs)

        with self.stage("FINANCIAL_VALIDATION") as st:
            outs = financial_rules(ctx)
            outs.append(controls_complete(ctx, self.outcomes + outs))
            st["data"] = self.record(outs)
            po = pm.po
            if po:
                st["data"]["po_balance"] = {"authorised": str(po.total_amount), "committed": str(po.committed_amount),
                                            "remaining": str(q2(po.remaining_amount)), "currency": po.currency}
            st["message"] = self._msg(outs, "Prices, quantities and cumulative PO balance are within tolerance")
            st["level"] = self._level(outs)
        db.commit()

    # ------------------------------------------------------------------ decision
    def _decide(self, ctx: Ctx):
        db, inv, run = self.db, self.inv, self.run
        with self.stage("DECISION_GENERATION") as st:
            decision, failed, primary, warns = aggregate(self.outcomes)
            commit_msg = None
            lock_invoice(db, inv, with_vendor=decision == "APPROVED")
            if run.decision is not None or inv.final_decision:
                raise TransientError("The invoice was decided by another process while this run was in progress")
            if decision == "APPROVED":
                # other invoices may have been approved since the checks ran: look again, now holding the lock
                self._supersede([o for o in recheck(db, inv, ctx.cfg, ctx.today) if o.failed])
                decision, failed, primary, warns = aggregate(self.outcomes)
            if decision == "APPROVED":
                ok, commit_msg = commit_po(db, inv, ctx.cfg, actor="system")
                if not ok:
                    self._supersede([mk(ctx, "PO_BALANCE", False, f"{commit_msg}. The remaining authorisation is now insufficient.")])
                    decision, failed, primary, warns = aggregate(self.outcomes)
            summary, action = summarize(inv, decision, self.outcomes, primary, warns)
            inv.decision = decision
            inv.decision_summary = summary
            inv.next_action = action
            inv.rule_version = run.rule_version
            inv.decided_at = utcnow()
            inv.processing_status = "DECIDED"
            run.decision = decision
            inv.decision_detail = self._detail(ctx, decision, summary, action, commit_msg)
            # review queue
            open_task = db.scalars(select(ReviewTask).where(ReviewTask.invoice_id == inv.id, ReviewTask.status == "OPEN")).first()
            if decision == "REVIEW_REQUIRED":
                reasons = [{"code": o.code, "message": o.message} for o in primary]
                high = {"ITEM_VALUE", "CORRECTION_CONTROL", "VENDOR_BANK_DETAILS", "PROMPT_INJECTION", "DUP_NEAR", "PO_BALANCE", "HIGH_VALUE", "VENDOR_IDENTIFIED"}
                prio = 1 if ({o.code for o in primary} & high or (inv.total_amount or 0) > 200000) else 2
                if open_task:
                    open_task.reasons, open_task.priority = reasons, prio
                else:
                    db.add(ReviewTask(invoice_id=inv.id, priority=prio, reasons=reasons))
                inv.review_status = "OPEN"
            elif open_task:
                open_task.status = "RESOLVED"
                open_task.resolution = decision
                open_task.resolution_note = "Resolved automatically by re-validation"
                open_task.resolved_by = run.requested_by or "system"
                open_task.resolved_at = utcnow()
                inv.review_status = "RESOLVED"
            if run.trigger != "RERUN" or decision != "REVIEW_REQUIRED":
                comms.drafts_for_decision(db, inv, failed, decision)
            audit(db, "system", f"DECISION_{decision}", "invoice", inv.id, summary,
                  after={"decision": decision, "rule_version": run.rule_version, "failed": [o.code for o in failed]},
                  correlation_id=run.correlation_id)
            st["message"] = summary
            st["data"] = {"decision": decision, "next_action": action, "rule_version": run.rule_version,
                          "failed_rules": [{"code": o.code, "severity": o.severity} for o in failed],
                          "po_commitment": commit_msg}
            st["level"] = {"APPROVED": "info", "REVIEW_REQUIRED": "warn", "REJECTED": "error"}[decision]

    def _supersede(self, outcomes: list[Outcome]):
        """Replace earlier results of the same checks, so the record shows one result per check."""
        codes = {o.code for o in outcomes}
        if codes:
            self.outcomes = [o for o in self.outcomes if o.code not in codes]
            self.db.execute(delete(RuleResult).where(RuleResult.run_id == self.run.id, RuleResult.code.in_(codes)))
            self.record(outcomes)

    def _detail(self, ctx: Ctx, decision: str, summary: str, action: str, commit_msg: str | None) -> dict:
        inv = self.inv
        po = inv.po
        checks = [{"code": o.code, "name": o.name, "stage": o.stage, "severity": o.severity, "outcome": o.outcome,
                   "message": o.message, "expected": o.expected, "actual": o.actual, "discrepancy": o.discrepancy,
                   "evidence": o.evidence} for o in self.outcomes]
        return {
            "decision": decision,
            "summary": summary,
            "next_action": action,
            "rule_version": self.run.rule_version,
            "decided_at": utcnow().isoformat(),
            "run_id": self.run.id,
            "checks": checks,
            "counts": {"passed": sum(1 for c in checks if c["outcome"] == "PASS"),
                       "failed": sum(1 for c in checks if c["outcome"] == "FAIL"),
                       "not_applicable": sum(1 for c in checks if c["outcome"] == "NA")},
            "po": None if po is None else {
                "po_number": po.po_number, "method": inv.po_match_method, "authorised": str(po.total_amount),
                "committed_after": str(po.committed_amount), "remaining_after": str(q2(po.remaining_amount)), "currency": po.currency},
            "po_commitment": commit_msg,
            "candidates": [{"po": c.po.po_number, "score": c.score, "reasons": c.reasons}
                           for c in (ctx.po_match.candidates if ctx.po_match else [])],
            "amounts": {"subtotal": str(inv.subtotal) if inv.subtotal is not None else None,
                        "tax": str(inv.tax_amount) if inv.tax_amount is not None else None,
                        "total": str(inv.total_amount) if inv.total_amount is not None else None, "currency": inv.currency},
        }

    # ------------------------------------------------------------------ document failure
    def _document_failure(self, exc: InvalidDocument):
        db, inv, run = self.db, self.inv, self.run
        db.rollback()
        inv = db.get(Invoice, inv.id)
        run = db.get(ProcessingRun, run.id)
        inv.processing_status = "FAILED"
        inv.decision = None
        inv.decision_summary = f"Document could not be processed: {exc.message}"
        inv.next_action = "Ask the sender for a readable copy of the invoice (draft prepared)."
        inv.decision_detail = {"error_code": exc.code, "error": exc.message, "category": "INVALID_DOCUMENT"}
        run.status = "FAILED"
        run.error = f"{exc.code}: {exc.message}"
        run.finished_at = utcnow()
        emit(db, run, "FAILED", "FAILED", f"Invalid document ({exc.code}): {exc.message}",
             {"error_code": exc.code, "category": "INVALID_DOCUMENT", "retryable": False}, "error")
        comms.draft(db, "INCORRECT_DOCUMENT", inv, self._sender(inv), {"issues": exc.message}, vendor=inv.vendor)
        audit(db, "system", "DOCUMENT_INVALID", "invoice", inv.id, exc.message, correlation_id=run.correlation_id)
        db.commit()

    def _sender(self, inv: Invoice) -> str | None:
        if inv.email_id:
            from ..models import EmailMessage

            em = self.db.get(EmailMessage, inv.email_id)
            return em.from_address if em else None
        return None


def run_pipeline(db: Session, run_id: int):
    Pipeline(db, run_id).execute()


__all__ = ["run_pipeline", "TransientError", "fmt_money", "Decimal", "arithmetic_checks"]
