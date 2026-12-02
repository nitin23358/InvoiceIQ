"""File validation: signature-based type detection (never trusts extension or the
client-supplied MIME type), size/page limits, encryption and integrity checks."""
from __future__ import annotations

import io

import fitz
from PIL import Image

from ..config import get_settings

Image.MAX_IMAGE_PIXELS = get_settings().max_image_megapixels * 500_000  # decompression-bomb guard (Pillow refuses at twice this value)

ALLOWED = {"application/pdf", "image/png", "image/jpeg"}


class UploadRejected(Exception):
    """File refused at intake (never becomes an invoice)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


class InvalidDocument(Exception):
    """File accepted but unreadable - processing fails with a document error (not a business rejection)."""

    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code
        self.message = message


def sniff_mime(data: bytes) -> str | None:
    head = data[:1024]
    if head.lstrip()[:5] == b"%PDF-" or b"%PDF-" in head[:1024]:
        return "application/pdf"
    if head.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png"
    if head.startswith(b"\xff\xd8\xff"):
        return "image/jpeg"
    return None


def precheck(filename: str, data: bytes) -> str:
    s = get_settings()
    if not data:
        raise UploadRejected("EMPTY_FILE", f"'{filename}' is empty.")
    if len(data) > s.max_upload_mb * 1024 * 1024:
        raise UploadRejected("FILE_TOO_LARGE", f"'{filename}' exceeds the {s.max_upload_mb} MB limit.")
    mime = sniff_mime(data)
    if mime not in ALLOWED:
        raise UploadRejected(
            "UNSUPPORTED_TYPE",
            f"'{filename}' is not a supported invoice format. Please send a PDF, PNG or JPEG file.",
        )
    return mime


def validate_document(data: bytes, mime: str) -> dict:
    s = get_settings()
    if mime == "application/pdf":
        try:
            doc = fitz.open(stream=data, filetype="pdf")
        except Exception as exc:
            raise InvalidDocument("CORRUPTED", f"The PDF is damaged and cannot be opened ({exc}).") from exc
        try:
            if doc.needs_pass or doc.is_encrypted:
                raise InvalidDocument("PASSWORD_PROTECTED", "The PDF is password protected. Please send an unprotected copy.")
            if doc.page_count == 0:
                raise InvalidDocument("CORRUPTED", "The PDF contains no readable pages (file is damaged or truncated).")
            if doc.page_count > s.max_pages:
                raise InvalidDocument("TOO_MANY_PAGES", f"The PDF has {doc.page_count} pages (limit {s.max_pages}).")
            repaired = bool(getattr(doc, "is_repaired", False))
            for page in doc:
                try:
                    page.get_text("text")
                except Exception as exc:
                    raise InvalidDocument("CORRUPTED", f"Page {page.number + 1} cannot be read ({exc}).") from exc
            if repaired and not "".join(p.get_text("text") for p in doc).strip():
                raise InvalidDocument("CORRUPTED", "The PDF structure is damaged and no content could be recovered.")
            return {"type": "pdf", "pages": doc.page_count, "repaired": repaired, "size": len(data)}
        finally:
            doc.close()
    try:
        img = Image.open(io.BytesIO(data))
        img.verify()
        img = Image.open(io.BytesIO(data))
        w, h = img.size
    except InvalidDocument:
        raise
    except Exception as exc:
        raise InvalidDocument("CORRUPTED", f"The image cannot be decoded ({exc}).") from exc
    if w < 300 or h < 300:
        raise InvalidDocument("LOW_RESOLUTION", f"The image is too small ({w}x{h}) to read reliably.")
    return {"type": "image", "pages": 1, "width": w, "height": h, "size": len(data)}
