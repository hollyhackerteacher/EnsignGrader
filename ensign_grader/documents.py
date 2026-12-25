"""Extract text from instructor-uploaded PDF and Word submissions."""

import base64
import binascii
import re
import subprocess
import tempfile
import zipfile
from io import BytesIO
from pathlib import Path
from xml.etree import ElementTree as ET
from .pdf_ocr import read_pdf


MAX_BYTES = 10 * 1024 * 1024
MAX_TEXT = 100_000
WORD_NS = "{http://schemas.openxmlformats.org/wordprocessingml/2006/main}"


def extract_uploaded_document(name, encoded):
    if not isinstance(name, str) or not isinstance(encoded, str):
        raise ValueError("Choose a PDF or Word .docx document")
    suffix = Path(name).suffix.lower()
    if suffix not in {".pdf", ".docx"}:
        raise ValueError("Upload a PDF or Word .docx document")
    if len(encoded) > (MAX_BYTES * 4 // 3 + 100):
        raise ValueError("Document must be 10 MB or smaller")
    try:
        raw = base64.b64decode(encoded, validate=True)
    except (binascii.Error, ValueError) as exc:
        raise ValueError("Document upload was not readable") from exc
    if not raw or len(raw) > MAX_BYTES:
        raise ValueError("Document must be 10 MB or smaller")
    return _pdf_text(raw) if suffix == ".pdf" else _docx_text(raw)


def _pdf_text(raw):
    if not raw.startswith(b"%PDF-"):
        raise ValueError("This file is not a readable PDF")
    try:
        with tempfile.TemporaryDirectory() as directory:
            path = Path(directory) / "submission.pdf"
            path.write_bytes(raw)
            body, count, ocr_pages, image_count = read_pdf(raw, text_limit=MAX_TEXT)
    except (OSError, subprocess.SubprocessError) as exc:
        raise ValueError("Could not extract text from this PDF; use a text-based PDF or paste the submission") from exc
    meta = (f"[Document: PDF; total pages including appendix: {count}; "
            f"{image_count} embedded raster image(s); OCR pages: {ocr_pages}. Vector diagrams may not appear in that count. "
            "Visuals, appendix images, and Part A page boundary require instructor inspection.]")
    if len(body) > MAX_TEXT:
        raise ValueError("Document contains too much text; use a shorter PDF or paste the relevant text")
    return f"{meta}\n\n{body}"


def _docx_text(raw):
    try:
        with zipfile.ZipFile(BytesIO(raw)) as archive:
            if "word/document.xml" not in archive.namelist():
                raise ValueError("Word document has no body")
            root = ET.fromstring(archive.read("word/document.xml"))
            paragraphs = []
            for para in root.iter(WORD_NS + "p"):
                line = "".join(node.text or "" for node in para.iter(WORD_NS + "t"))
                if line.strip():
                    paragraphs.append(line)
            visual_count = sum(name.startswith("word/media/") for name in archive.namelist())
    except (zipfile.BadZipFile, ET.ParseError, OSError) as exc:
        raise ValueError("Could not read this Word .docx document") from exc
    body = "\n".join(paragraphs)
    if not body.strip():
        raise ValueError("No readable text was found in this Word document")
    if len(body) > MAX_TEXT:
        raise ValueError("Document contains too much text; use a shorter document or paste the relevant text")
    meta = (f"[Document: Word .docx; {visual_count} embedded image(s). "
            "Visuals, appendix images, and Part A page count require instructor inspection; Word page count cannot be reliably extracted.]")
    return f"{meta}\n\n{body}"
