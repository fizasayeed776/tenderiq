import io
import os
import re

import fitz  # PyMuPDF
import pytesseract
from PIL import Image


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
    if ext in {".txt", ".md"}:
        with open(path, encoding="utf-8", errors="ignore") as fh:
            return fh.read(), 1, 0
    if ext in {".png", ".jpg", ".jpeg"}:
        return pytesseract.image_to_string(Image.open(path)), 1, 1
    raise ValueError(f"Unsupported file type '{ext}'. Upload a PDF, DOCX, TXT or image.")


def _pdf(path, progress):
    doc = fitz.open(path)
    total = len(doc)
    pages, ocr_pages = [], 0
    for number, page in enumerate(doc, 1):
        text = page.get_text("text").strip()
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
