"""Text extraction from PDF, DOCX, DOC, PPTX, TXT, and MD files."""

from __future__ import annotations

import asyncio
import io
import logging
import os
import re
import subprocess
import tempfile
from pathlib import Path

from bs4 import BeautifulSoup

logger = logging.getLogger(__name__)

SUPPORTED_EXTENSIONS = frozenset({".pdf", ".docx", ".doc", ".pptx", ".txt", ".md"})


def _extract_pdf(data: bytes) -> str:
    from pypdf import PdfReader

    reader = PdfReader(io.BytesIO(data))
    parts: list[str] = []
    for page in reader.pages:
        text = (page.extract_text() or "").strip()
        if text:
            parts.append(text)
    return "\n\n".join(parts)


def _extract_docx(data: bytes) -> str:
    from docx import Document

    doc = Document(io.BytesIO(data))
    parts: list[str] = []
    for paragraph in doc.paragraphs:
        text = paragraph.text.strip()
        if text:
            parts.append(text)
    for table in doc.tables:
        for row in table.rows:
            row_text = " | ".join(cell.text.strip() for cell in row.cells if cell.text.strip())
            if row_text:
                parts.append(row_text)
    return "\n".join(parts)


def _extract_doc(data: bytes) -> str:
    head = data[:512].lstrip()
    if head.startswith(b"{\\rtf"):
        raw = data.decode("cp1251", errors="ignore")
        cleaned = re.sub(r"\\[a-zA-Z]+\d* ?|[{}]", " ", raw)
        return re.sub(r"\s+", " ", cleaned).strip()
    if head.lower().startswith((b"<html", b"<!doctype", b"<?xml")):
        soup = BeautifulSoup(data.decode("utf-8", errors="ignore"), "lxml")
        return soup.get_text("\n", strip=True)

    tmp_path = ""
    try:
        with tempfile.NamedTemporaryFile(suffix=".doc", delete=False) as tmp:
            tmp.write(data)
            tmp_path = tmp.name
        res = subprocess.run(
            ["antiword", "-m", "UTF-8.txt", tmp_path],
            capture_output=True,
            text=True,
            timeout=30,
        )
        if res.returncode == 0 and res.stdout.strip():
            return res.stdout.strip()
        logger.warning("antiword returned code %s: %s", res.returncode, res.stderr.strip())
    finally:
        if tmp_path and os.path.exists(tmp_path):
            os.remove(tmp_path)
    return ""


def _extract_pptx(data: bytes) -> str:
    from pptx import Presentation

    prs = Presentation(io.BytesIO(data))
    parts: list[str] = []
    for idx, slide in enumerate(prs.slides, start=1):
        slide_texts: list[str] = []
        for shape in slide.shapes:
            if getattr(shape, "has_text_frame", False) and shape.text_frame:
                txt = shape.text_frame.text.strip()
                if txt:
                    slide_texts.append(txt)
        if slide_texts:
            parts.append(f"[Слайд {idx}]\n" + "\n".join(slide_texts))
    return "\n\n".join(parts)


def _extract_plain(data: bytes) -> str:
    for encoding in ("utf-8", "cp1251"):
        try:
            return data.decode(encoding).strip()
        except UnicodeDecodeError:
            continue
    return data.decode("utf-8", errors="ignore").strip()


def detect_extension(filename: str | None, content_type: str | None) -> str | None:
    if filename:
        ext = Path(filename).suffix.lower()
        if ext in SUPPORTED_EXTENSIONS:
            return ext

    ctype = (content_type or "").lower()
    if "pdf" in ctype:
        return ".pdf"
    if "wordprocessingml" in ctype:
        return ".docx"
    if "msword" in ctype:
        return ".doc"
    if "presentationml" in ctype:
        return ".pptx"
    if "text/plain" in ctype or "text/markdown" in ctype:
        return ".txt"
    return None


def extract_text_sync(data: bytes, ext: str) -> str:
    """Synchronous extraction dispatcher."""
    ext_lower = ext.lower()
    if ext_lower == ".pdf":
        return _extract_pdf(data)
    if ext_lower == ".docx":
        return _extract_docx(data)
    if ext_lower == ".doc":
        return _extract_doc(data)
    if ext_lower == ".pptx":
        return _extract_pptx(data)
    if ext_lower in (".txt", ".md"):
        return _extract_plain(data)
    return ""


async def extract_document_text(
    data: bytes,
    filename: str | None = None,
    content_type: str | None = None,
) -> str:
    """Extract text off the asyncio event loop using `asyncio.to_thread`."""
    ext = detect_extension(filename, content_type)
    if not ext:
        return ""
    try:
        return await asyncio.to_thread(extract_text_sync, data, ext)
    except Exception:
        logger.exception("Failed to extract text from document (%s)", filename or content_type)
        return ""