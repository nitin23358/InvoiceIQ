"""Text extraction: native PDF text first, OCR only for pages that need it.

Every extracted row keeps its page number, a normalised bounding box (0..1) and an
OCR confidence so that downstream fields can carry source evidence.
"""
from __future__ import annotations

import io
import logging
import statistics
import threading
from dataclasses import dataclass, field

import fitz  # PyMuPDF
import numpy as np
from PIL import Image, ImageDraw, ImageOps

from ..config import get_settings

log = logging.getLogger(__name__)


class TextExtractionError(Exception):
    """Non-retryable: the document itself cannot be read."""


class OCRUnavailableError(Exception):
    """Retryable/environmental: OCR engine failed to load or run."""


@dataclass
class Segment:
    text: str
    x0: float
    y0: float
    x1: float
    y1: float
    conf: float | None = None


@dataclass
class Row:
    page: int
    text: str
    bbox: tuple[float, float, float, float]  # normalised x0,y0,x1,y1
    conf: float | None
    source: str  # native | ocr
    cells: list[str] = field(default_factory=list)
    spans: list[tuple[float, float]] = field(default_factory=list)  # normalised x-range per cell

    def evidence(self) -> dict:
        return {
            "page": self.page,
            "bbox": [round(v, 4) for v in self.bbox],
            "text": self.text[:300],
            "source": self.source,
            "ocr_confidence": None if self.conf is None else round(self.conf, 3),
        }


@dataclass
class PageInfo:
    page: int
    method: str  # native | ocr
    char_count: int
    ocr_confidence: float | None = None
    rotation_corrected: int = 0
    deskew_degrees: float = 0.0


@dataclass
class DocumentText:
    rows: list[Row]
    pages: list[PageInfo]

    @property
    def text(self) -> str:
        return "\n".join(r.text for r in self.rows)

    @property
    def ocr_used(self) -> bool:
        return any(p.method == "ocr" for p in self.pages)

    @property
    def ocr_confidence(self) -> float | None:
        confs = [p.ocr_confidence for p in self.pages if p.ocr_confidence is not None]
        return round(statistics.mean(confs), 3) if confs else None

    def summary(self) -> dict:
        return {
            "page_count": len(self.pages),
            "row_count": len(self.rows),
            "char_count": sum(p.char_count for p in self.pages),
            "pages": [p.__dict__ for p in self.pages],
            "ocr_used": self.ocr_used,
            "ocr_confidence": self.ocr_confidence,
        }


# ----------------------------------------------------------------------------- row building
def _group_rows(segments: list[Segment], page_no: int, w: float, h: float, source: str) -> list[Row]:
    """Group word/phrase segments into visual rows; large x-gaps become column breaks."""
    if not segments:
        return []
    segments = sorted(segments, key=lambda s: ((s.y0 + s.y1) / 2, s.x0))
    rows: list[list[Segment]] = []
    for seg in segments:
        cy = (seg.y0 + seg.y1) / 2
        height = max(seg.y1 - seg.y0, 1.0)
        placed = False
        for row in reversed(rows[-3:]):
            ry0 = statistics.mean(s.y0 for s in row)
            ry1 = statistics.mean(s.y1 for s in row)
            rcy = (ry0 + ry1) / 2
            if abs(cy - rcy) <= max(height, ry1 - ry0) * 0.5:
                row.append(seg)
                placed = True
                break
        if not placed:
            rows.append([seg])

    out: list[Row] = []
    for row in rows:
        row.sort(key=lambda s: s.x0)
        cells: list[str] = []
        spans: list[tuple[float, float]] = []
        current = row[0].text
        start_x = row[0].x0
        prev = row[0]
        for seg in row[1:]:
            char_w = max((prev.x1 - prev.x0) / max(len(prev.text), 1), 2.0)
            gap = seg.x0 - prev.x1
            if gap > char_w * 2.2:
                cells.append(current)
                spans.append((start_x / w, prev.x1 / w))
                current = seg.text
                start_x = seg.x0
            else:
                current += " " + seg.text
            prev = seg
        cells.append(current)
        spans.append((start_x / w, prev.x1 / w))
        keep = [i for i, c in enumerate(cells) if c.strip()]
        cells = [cells[i].strip() for i in keep]
        spans = [spans[i] for i in keep]
        if not cells:
            continue
        confs = [s.conf for s in row if s.conf is not None]
        out.append(
            Row(
                page=page_no,
                text="   ".join(cells),
                cells=cells,
                spans=spans,
                bbox=(
                    min(s.x0 for s in row) / w,
                    min(s.y0 for s in row) / h,
                    max(s.x1 for s in row) / w,
                    max(s.y1 for s in row) / h,
                ),
                conf=min(confs) if confs else None,
                source=source,
            )
        )
    return out


# ----------------------------------------------------------------------------- OCR engine
_ocr_engine = None
_ocr_lock = threading.Lock()


def _get_ocr():
    global _ocr_engine
    if _ocr_engine is None:
        try:
            from rapidocr import RapidOCR

            s = get_settings()
            params: dict = {}
            if s.ocr_threads:
                params |= {"EngineConfig.onnxruntime.intra_op_num_threads": s.ocr_threads,
                           "EngineConfig.onnxruntime.inter_op_num_threads": s.ocr_threads}
            if s.ocr_det_max_side:
                params |= {"Det.limit_type": "max", "Det.limit_side_len": s.ocr_det_max_side}
            _ocr_engine = RapidOCR(params=params or None)
            logging.getLogger("RapidOCR").setLevel(logging.WARNING)
        except Exception as exc:  # pragma: no cover - environment specific
            raise OCRUnavailableError(f"OCR engine could not be loaded: {exc}") from exc
    return _ocr_engine


def preload_ocr() -> None:
    """Load the OCR models now. On a small server, loading them during the first scan blocks the web requests for seconds."""
    img = Image.new("L", (640, 320), 255)
    ImageDraw.Draw(img).text((40, 130), "INVOICE 12345", fill=0, font_size=48)
    try:
        _run_ocr(img, use_cls=False)
    except OCRUnavailableError:
        log.exception("OCR could not be preloaded; scans will fail until this is fixed")


def _split_rows(gray: np.ndarray, parts: int) -> list[int]:
    """Row positions that cut a page into ``parts`` strips, moved to the emptiest row nearby so that no text line is cut."""
    h = gray.shape[0]
    ink = (gray < 160).sum(axis=1)
    ink = np.convolve(ink, np.ones(5), mode="same")  # prefer the middle of a gap to its edge
    cuts = [0]
    for i in range(1, parts):
        mid, reach = h * i // parts, h // (parts * 4)
        window = ink[mid - reach:mid + reach]
        best = np.flatnonzero(window == window.min())
        cuts.append(mid - reach + int(best[np.argmin(np.abs(best - reach))]))
    return [*cuts, h]


def _run_ocr(img: Image.Image, use_cls: bool = True) -> list[Segment]:
    """OCR one page. With OCR_STRIPS the page is read in horizontal strips: same resolution, a fraction of the peak memory."""
    s = get_settings()
    if s.ocr_strips <= 1 or not s.ocr_det_max_side or img.height < 800:
        return _ocr_array(np.array(img.convert("RGB")), use_cls)
    scale = min(1.0, s.ocr_det_max_side / max(img.size))
    cuts = _split_rows(np.array(img.convert("L")), s.ocr_strips)
    segs: list[Segment] = []
    for top, bottom in zip(cuts, cuts[1:]):
        strip = img.crop((0, top, img.width, bottom))
        for sg in _ocr_array(np.array(strip.convert("RGB")), use_cls, det_side=int(max(strip.size) * scale)):
            sg.y0 += top
            sg.y1 += top
            segs.append(sg)
    return segs


def _ocr_array(arr: np.ndarray, use_cls: bool, det_side: int | None = None) -> list[Segment]:
    engine = _get_ocr()
    with _ocr_lock:
        if side := det_side or get_settings().ocr_det_max_side:
            engine._load_det_model().limit_side_len = side
        try:
            res = engine(arr, use_cls=use_cls)
        except Exception as exc:
            raise OCRUnavailableError(f"OCR failed: {exc}") from exc
    if res is None or res.boxes is None or res.txts is None:
        return []
    segs = []
    for box, txt, score in zip(res.boxes, res.txts, res.scores):
        xs = [p[0] for p in box]
        ys = [p[1] for p in box]
        if not str(txt).strip():
            continue
        segs.append(Segment(str(txt).strip(), float(min(xs)), float(min(ys)), float(max(xs)), float(max(ys)), float(score)))
    return segs


def _ocr_quality(segs: list[Segment]) -> float:
    if not segs:
        return 0.0
    total_chars = sum(len(s.text) for s in segs)
    return statistics.mean(s.conf or 0 for s in segs) * min(1.0, total_chars / 200)


def _vertical_fraction(segs: list[Segment]) -> float:
    """Share of multi-character text boxes that are much taller than wide."""
    boxes = [s for s in segs if len(s.text) >= 4]
    if not boxes:
        return 0.0
    vertical = sum(1 for s in boxes if (s.y1 - s.y0) > 1.5 * (s.x1 - s.x0))
    return vertical / len(boxes)


def _estimate_skew(img: Image.Image) -> float:
    """Estimate small skew angle (degrees) from horizontal projection-profile variance."""
    small = ImageOps.grayscale(img)
    small.thumbnail((900, 900))
    arr = np.array(small)
    binar = (arr < 160).astype(np.uint8)
    if binar.sum() < 500:
        return 0.0
    best_angle, best_score = 0.0, -1.0
    pil_bin = Image.fromarray(binar * 255)
    for angle in np.arange(-5.0, 5.01, 0.5):
        rot = np.array(pil_bin.rotate(angle, expand=False, fillcolor=0)) > 0
        profile = rot.sum(axis=1).astype(np.float64)
        score = float(np.var(profile))
        if score > best_score:
            best_score, best_angle = score, float(angle)
    return best_angle


def ocr_image(img: Image.Image) -> tuple[list[Segment], dict, Image.Image]:
    """OCR with preprocessing: grayscale + autocontrast, deskew, 90/180/270 rotation search."""
    img = ImageOps.exif_transpose(img)
    gray = ImageOps.autocontrast(ImageOps.grayscale(img), cutoff=1)
    meta = {"rotation_corrected": 0, "deskew_degrees": 0.0}

    skew = _estimate_skew(gray)
    if abs(skew) >= 0.75:
        gray = gray.rotate(skew, expand=True, fillcolor=255, resample=Image.BICUBIC)
        meta["deskew_degrees"] = skew

    # Orientation: OCR *without* the per-line angle classifier. Upside-down or sideways
    # text then scores poorly, which reveals the page orientation (the classifier would
    # otherwise flip each line individually and hide a rotated page).
    def orient_score(segs):
        return _ocr_quality(segs) if _vertical_fraction(segs) <= 0.5 else -1.0

    best_segs = _run_ocr(gray, use_cls=False)
    best_img = gray
    best_q = orient_score(best_segs)
    if best_q < 0.6:
        for rot in (90, 270, 180):
            cand = gray.rotate(rot, expand=True, fillcolor=255)
            segs = _run_ocr(cand, use_cls=False)
            q = orient_score(segs)
            if q > best_q + 0.05:
                best_q, best_segs, best_img = q, segs, cand
                meta["rotation_corrected"] = rot
        if best_q < 0.3:
            # orientation unclear: fall back to classifier-assisted OCR of the original
            best_img = gray
            best_segs = _run_ocr(gray, use_cls=True)
            meta["rotation_corrected"] = 0
    return best_segs, meta, best_img


# ----------------------------------------------------------------------------- public API
MIN_NATIVE_CHARS = 25


def _open_pdf(data: bytes):
    try:
        doc = fitz.open(stream=data, filetype="pdf")
    except Exception as exc:
        raise TextExtractionError(f"PDF could not be opened: {exc}") from exc
    if doc.needs_pass:
        raise TextExtractionError("PDF is password protected")
    return doc


MAX_RENDER_SIDE = 2400  # pixels; A4 at 200 dpi is 2339, and the OCR engine shrinks pages to 2000 anyway


def render_page(page, dpi: int):
    """Render a PDF page; oversized pages get a lower resolution instead of exhausting the server's memory."""
    longest = max(page.rect.width, page.rect.height, 1)
    return page.get_pixmap(dpi=max(1, min(dpi, int(MAX_RENDER_SIDE * 72 / longest))))


def pdf_native_pass(data: bytes) -> tuple[list[Row], list[PageInfo], list[int]]:
    """Read the embedded text layer. Returns rows, page info and the pages that need OCR."""
    doc = _open_pdf(data)
    rows: list[Row] = []
    pages: list[PageInfo] = []
    need_ocr: list[int] = []
    for i, page in enumerate(doc):
        page_no = i + 1
        words = page.get_text("words")
        char_count = sum(len(wd[4]) for wd in words)
        if char_count >= MIN_NATIVE_CHARS:
            segs = [Segment(wd[4], float(wd[0]), float(wd[1]), float(wd[2]), float(wd[3])) for wd in words]
            rows.extend(_group_rows(segs, page_no, float(page.rect.width), float(page.rect.height), "native"))
            pages.append(PageInfo(page_no, "native", char_count))
        else:
            need_ocr.append(page_no)
    doc.close()
    return rows, pages, need_ocr


def _ocr_one(img: Image.Image, page_no: int) -> tuple[list[Row], PageInfo]:
    segs, meta, used_img = ocr_image(img)
    iw, ih = used_img.size
    rows = _group_rows(segs, page_no, iw, ih, "ocr")
    conf = round(statistics.mean(sg.conf for sg in segs), 3) if segs else 0.0
    info = PageInfo(page_no, "ocr", sum(len(sg.text) for sg in segs), ocr_confidence=conf,
                    rotation_corrected=meta["rotation_corrected"], deskew_degrees=meta["deskew_degrees"])
    return rows, info


def pdf_ocr_pass(data: bytes, page_numbers: list[int]) -> tuple[list[Row], list[PageInfo]]:
    s = get_settings()
    doc = _open_pdf(data)
    rows: list[Row] = []
    pages: list[PageInfo] = []
    for page_no in page_numbers:
        pix = render_page(doc[page_no - 1], s.ocr_dpi)
        r, info = _ocr_one(Image.open(io.BytesIO(pix.tobytes("png"))), page_no)
        rows.extend(r)
        pages.append(info)
    doc.close()
    return rows, pages


def image_ocr_pass(data: bytes) -> tuple[list[Row], list[PageInfo]]:
    try:
        img = Image.open(io.BytesIO(data))
        img.load()
    except Exception as exc:
        raise TextExtractionError(f"Image could not be decoded: {exc}") from exc
    rows, info = _ocr_one(img, 1)
    return rows, [info]


def assemble(rows: list[Row], pages: list[PageInfo]) -> DocumentText:
    """Merge native and OCR rows into reading order (page, then top-to-bottom)."""
    rows = sorted(rows, key=lambda r: (r.page, r.bbox[1], r.bbox[0]))
    pages = sorted(pages, key=lambda p: p.page)
    return DocumentText(rows=rows, pages=pages)


def extract_text(data: bytes, mime: str) -> DocumentText:
    """Convenience: full extraction (native first, OCR only where needed)."""
    if mime == "application/pdf":
        rows, pages, need = pdf_native_pass(data)
        if need:
            r2, p2 = pdf_ocr_pass(data, need)
            rows, pages = rows + r2, pages + p2
        return assemble(rows, pages)
    if mime in ("image/png", "image/jpeg"):
        return assemble(*image_ocr_pass(data))
    raise TextExtractionError(f"Unsupported type for text extraction: {mime}")
