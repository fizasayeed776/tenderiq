import io
import logging
import os
import re
import tempfile
from pathlib import Path

import fitz  # PyMuPDF
import pytesseract
from PIL import Image

log = logging.getLogger(__name__)


def looks_like_rfp_text(text):
    normalized = re.sub(r"\s+", " ", text).lower()
    strong_phrases = (
        "request for proposal",
        "request for proposals",
        "invitation to bid",
        "invitation for bids",
        "request for quotation",
        "tender document",
    )
    if any(phrase in normalized for phrase in strong_phrases):
        return True

    repeated_obligations = len(re.findall(r"\b(?:shall|must|required to)\s+submit\b", normalized))
    rfp_signals = len(re.findall(r"\b(?:bidders?|submission deadline|proposal submission|tender|procurement)\b", normalized))
    return repeated_obligations >= 3 and rfp_signals >= 2


def upload_looks_like_rfp(upload):
    extension = os.path.splitext(upload.name)[1].lower()
    original_position = upload.tell()
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / f"document{extension}"
            upload.seek(0)
            with path.open("wb") as target:
                for chunk in upload.chunks():
                    target.write(chunk)
            text, _pages, _ocr_pages = extract_text(str(path))
            return looks_like_rfp_text(text)
    except Exception:  # noqa: BLE001
        log.exception("RFP detection skipped for library upload")
        return False
    finally:
        upload.seek(original_position)


def extract_text(path, progress=None):
    """Return (text, page_count, ocr_page_count). Scanned pages are read with OCR."""
    ext = os.path.splitext(path)[1].lower()
    if ext == ".pdf":
        return _pdf(path, progress)
    if ext == ".docx":
        from docx import Document

        doc = Document(path)
        parts = [p.text for p in doc.paragraphs]
        for table in doc.tables:
            for row in table.rows:
                parts.append(" | ".join(c.text.strip() for c in row.cells))
        return "\n".join(parts), 1, 0
    if ext == ".txt":
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read(), 1, 0
    if ext in {".png", ".jpg", ".jpeg"}:
        return pytesseract.image_to_string(Image.open(path)), 1, 1
    raise ValueError(f"Unsupported file type '{ext}'. Upload a PDF, DOCX, TXT or image.")


def _pdf_page_text(page):
    text = page.get_text("text").strip()
    if len(text) < 40:
        return text
    try:
        tables = []
        for table in page.find_tables().tables:
            rows = [
                " | ".join(" ".join((cell or "").split()) for cell in row)
                for row in table.extract()
                if any(cell and cell.strip() for cell in row)
            ]
            if rows:
                tables.append((fitz.Rect(table.bbox), "\n".join(rows)))
    except Exception:
        log.exception("PDF table extraction failed; using page text")
        return text
    if not tables:
        return text

    elements = list(tables)
    for block in page.get_text("dict", flags=fitz.TEXTFLAGS_TEXT)["blocks"]:
        for line in block.get("lines", []):
            spans = []
            for span in line["spans"]:
                box = fitz.Rect(span["bbox"])
                center = (box.tl + box.br) / 2
                if not any(bounds.contains(center) for bounds, _ in tables):
                    spans.append(span["text"])
            if spans:
                elements.append((fitz.Rect(line["bbox"]), "".join(spans)))
    elements.sort(key=lambda element: (element[0].y0, element[0].x0))
    return "\n".join(content for _, content in elements).strip()


def _pdf(path, progress):
    try:
        doc = fitz.open(path)
    except Exception as exc:  # noqa: BLE001
        raise ValueError("This PDF is damaged or could not be opened. Repair it and upload it again.") from exc
    if doc.needs_pass:
        doc.close()
        raise ValueError("This PDF is password protected. Remove the password and upload it again.")
    total = len(doc)
    pages, ocr_pages = [], 0
    for number, page in enumerate(doc, 1):
        text = _pdf_page_text(page)
        if len(text) < 40:  # almost no text layer -> scanned page -> OCR
            if progress:
                progress(f"Running OCR on page {number} of {total}")
            pix = page.get_pixmap(dpi=200)
            image = Image.open(io.BytesIO(pix.tobytes("png")))
            text = pytesseract.image_to_string(image).strip()
            ocr_pages += 1
        pages.append(text)
    doc.close()
    return "\n\n".join(pages), total, ocr_pages


def friendly_processing_error(exc):
    message = str(exc).lower()
    if "password protected" in message or "password" in message or "encrypted" in message:
        return "This PDF is password protected. Remove the password and upload it again."
    if "no readable text" in message:
        return "No readable text was found. Check that the document is not blank or image-only, then upload it again."
    if "damaged" in message or "could not be opened" in message or "filedataerror" in message:
        return "This PDF is damaged or could not be opened. Repair it and upload it again."
    return "The document could not be processed. Check that it is readable and upload it again."


def chunk_text(text, size=700):
    """Split text into passages that follow the document structure:
    a heading starts a new passage (and is kept as its prefix) and sentences are never cut in the middle."""
    heading_re = re.compile(r"^(?:\d+(?:\.\d+)*[.)]?\s+)?[A-Z][^.!?;:]{2,60}$")
    units = []  # (is_heading, text)
    para = []

    def flush():
        if para:
            units.append((False, re.sub(r"\s+", " ", " ".join(para)).strip()))
            para.clear()

    for raw in text.replace("\r", "").split("\n"):
        line = raw.strip()
        if not line:
            flush()
            continue
        if len(line) <= 60 and heading_re.match(line):
            flush()
            units.append((True, line))
            continue
        para.append(line)
    flush()

    chunks, current, heading = [], "", ""

    def push():
        nonlocal current
        if len(current) >= 30:
            chunks.append(f"{heading}: {current}" if heading else current)
        current = ""

    for is_heading, content in units:
        if is_heading:
            push()
            heading = content
            continue
        for sentence in re.split(r"(?<=[.!?])\s+", content):
            if current and len(current) + len(sentence) + 1 > size:
                push()
            current = f"{current} {sentence}".strip()
    push()
    return chunks
