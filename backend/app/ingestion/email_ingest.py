"""Email ingestion.

``ingest_email_bytes`` is the single entry point used by both the IMAP poller (real
mailbox) and the .eml upload endpoint (test fixtures / manual forwarding). It is
idempotent on the RFC 5322 Message-ID: the same email is never processed twice.
"""
from __future__ import annotations

import email
import hashlib
import imaplib
import io
import logging
import ssl
import threading
from datetime import timezone
from email import policy
from email.utils import parseaddr, parsedate_to_datetime

from PIL import Image
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from ..config import get_settings
from ..db import SessionLocal
from ..models import EmailAttachment, EmailMessage, utcnow
from ..services import comms
from ..services.audit import audit
from ..services.storage import sha256
from .intake import create_invoice
from .validation import UploadRejected, precheck

log = logging.getLogger("invoiceiq.email")


def _is_decoration(data: bytes, ctype: str, inline: bool, has_pdf: bool) -> bool:
    """Signature logos and banners embedded in the message body are not invoices. A large inline image is
    kept when there is no PDF, because phone mail apps send photographed invoices inline."""
    if not inline or not ctype.startswith("image/"):
        return False
    if has_pdf:
        return True
    try:
        w, h = Image.open(io.BytesIO(data)).size
        return min(w, h) < 600
    except Exception:
        return True


def _attachments(msg) -> tuple[list[tuple[str, bytes, str, bool]], bool]:
    out, forwarded = [], False
    for part in msg.walk():
        ctype = part.get_content_type()
        if ctype == "message/rfc822":
            forwarded = True
            continue
        if part.is_multipart():
            continue
        filename = part.get_filename()
        disp = (part.get_content_disposition() or "").lower()
        if not filename and disp != "attachment":
            continue  # body text / inline content without a name
        try:
            data = part.get_payload(decode=True) or b""
        except Exception:
            data = b""
        out.append((filename or "unnamed-attachment", data, ctype, disp != "attachment" or bool(part.get("Content-ID"))))
    return out, forwarded


def _body_preview(msg) -> str:
    try:
        body = msg.get_body(preferencelist=("plain", "html"))
        return (body.get_content() if body else "")[:600]
    except Exception:
        return ""


def ingest_email_bytes(db: Session, raw: bytes, channel: str = "EML_UPLOAD", actor: str = "email-ingest") -> dict:
    msg = email.message_from_bytes(raw, policy=policy.default)
    message_id = (msg.get("Message-ID") or "").strip() or f"<sha256-{hashlib.sha256(raw).hexdigest()[:32]}@generated>"
    existing = db.scalars(select(EmailMessage).where(EmailMessage.message_id == message_id)).first()
    if existing:
        audit(db, actor, "EMAIL_DUPLICATE_IGNORED", "email", existing.id, f"Message {message_id} already processed")
        db.commit()
        return {"status": "DUPLICATE_MESSAGE", "email_id": existing.id, "message_id": message_id, "invoices": []}
    name, addr = parseaddr(msg.get("From", ""))
    try:
        received = parsedate_to_datetime(msg.get("Date")).astimezone(timezone.utc).replace(tzinfo=None) if msg.get("Date") else utcnow()
    except Exception:
        received = utcnow()
    atts, forwarded = _attachments(msg)
    subject = str(msg.get("Subject", ""))[:500]
    em = EmailMessage(message_id=message_id, channel=channel, from_address=addr or None, from_name=name or None, subject=subject,
                      received_at=received, body_preview=_body_preview(msg), is_forwarded=forwarded or subject.lower().startswith("fwd"))
    db.add(em)
    try:
        db.flush()
    except IntegrityError:  # concurrent delivery of the same message
        db.rollback()
        return {"status": "DUPLICATE_MESSAGE", "message_id": message_id, "invoices": []}
    invoices, ignored = [], 0
    has_pdf = any(b"%PDF-" in data[:1024] for _, data, _, _ in atts)
    for filename, data, ctype, inline in atts:
        att = EmailAttachment(email_id=em.id, filename=filename[:300], content_type=ctype, size=len(data),
                              sha256=sha256(data) if data else None, status="REJECTED")
        if _is_decoration(data, ctype, inline, has_pdf):
            att.status, att.reason = "IGNORED", "Image embedded in the message body (logo or signature), not an invoice"
            ignored += 1
            db.add(att)
            continue
        try:
            mime = precheck(filename, data)
            inv, run = create_invoice(db, filename, data, "EMAIL", actor, email_id=em.id, mime=mime)
            att.status, att.invoice_id, att.document_id = "ACCEPTED", inv.id, inv.document_id
            invoices.append({"invoice_id": inv.id, "run_id": run.id, "filename": filename})
        except UploadRejected as exc:
            att.reason = exc.message
        db.add(att)
    if len(atts) == ignored:
        em.status = "NO_ATTACHMENTS"
        comms.draft(db, "NO_ATTACHMENT", None, addr, {"subject": subject})
    elif not invoices:
        em.status = "NO_SUPPORTED_ATTACHMENTS"
        comms.draft(db, "NO_ATTACHMENT", None, addr, {"subject": subject})
    else:
        em.status = "PROCESSED"
    audit(db, actor, "EMAIL_INGESTED", "email", em.id,
          f"'{subject}' from {addr}: {len(invoices)} invoice(s) queued, {len(atts) - len(invoices) - ignored} attachment(s) rejected, {ignored} embedded image(s) ignored")
    db.commit()
    return {"status": em.status, "email_id": em.id, "message_id": message_id, "invoices": invoices,
            "rejected_attachments": len(atts) - len(invoices) - ignored, "ignored_images": ignored}


# ----------------------------------------------------------------------------- IMAP
class IMAPPoller:
    """Polls a mailbox over IMAPS (e.g. Gmail with an app password). Messages are marked
    \\Seen only after successful ingestion; Message-ID idempotency makes re-polls safe."""

    def __init__(self):
        self.stop = threading.Event()
        self.thread: threading.Thread | None = None
        self.last_poll: dict = {"at": None, "result": None}

    def poll_once(self) -> dict:
        s = get_settings()
        if not s.imap_configured:
            return {"ok": False, "error": "IMAP is not configured (IMAP_HOST / IMAP_USER / IMAP_PASSWORD)"}
        fetched = ingested = dup = 0
        errors = []
        try:
            with imaplib.IMAP4_SSL(s.imap_host, s.imap_port, timeout=30, ssl_context=ssl.create_default_context()) as M:
                M.login(s.imap_user, s.imap_password)
                typ, _ = M.select(s.imap_folder)
                if typ != "OK":
                    raise RuntimeError(f"Mailbox folder {s.imap_folder!r} cannot be opened")
                typ, data = M.uid("search", None, "UNSEEN")
                uids = data[0].split() if typ == "OK" and data and data[0] else []
                for uid in uids[:50]:
                    typ, msg_data = M.uid("fetch", uid, "(BODY.PEEK[])")
                    if typ != "OK" or not msg_data or not isinstance(msg_data[0], tuple):
                        continue
                    fetched += 1
                    raw = msg_data[0][1]
                    try:
                        with SessionLocal() as db:
                            res = ingest_email_bytes(db, raw, channel="IMAP", actor="imap-poller")
                        if res["status"] == "DUPLICATE_MESSAGE":
                            dup += 1
                        else:
                            ingested += 1
                        M.uid("store", uid, "+FLAGS", "(\\Seen)")
                    except Exception as exc:  # leave unseen for the next poll
                        errors.append(f"uid {uid.decode()}: {exc}")
        except Exception as exc:
            errors.append(f"{type(exc).__name__}: {exc}")
        result = {"ok": not errors, "fetched": fetched, "ingested": ingested, "duplicates": dup, "errors": errors[:5]}
        self.last_poll = {"at": utcnow().isoformat(), "result": result}
        return result

    def _loop(self):
        s = get_settings()
        while not self.stop.is_set():
            try:
                self.poll_once()
            except Exception:
                log.exception("IMAP poll failed")
            self.stop.wait(s.imap_poll_seconds)

    def start(self):
        if self.thread is None:
            self.thread = threading.Thread(target=self._loop, name="imap-poller", daemon=True)
            self.thread.start()


poller = IMAPPoller()
