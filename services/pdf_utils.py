from __future__ import annotations

import io
import logging

logger = logging.getLogger(__name__)

MAX_PDF_BYTES = 10 * 1024 * 1024
MAX_PDF_PAGES = 4
MAX_PDF_TEXT_CHARS = 50_000


def extract_pdf_text(pdf_bytes: bytes) -> str:
    """Extract text from up to 4 pages of a PDF receipt safely using pypdf."""
    if not pdf_bytes or len(pdf_bytes) > MAX_PDF_BYTES or not pdf_bytes.startswith(b"%PDF"):
        return ""
    try:
        from pypdf import PdfReader

        reader = PdfReader(io.BytesIO(pdf_bytes))
        chunks: list[str] = []
        total = 0
        for page in reader.pages[:MAX_PDF_PAGES]:
            txt = page.extract_text() or ""
            chunks.append(txt)
            total += len(txt)
            if total >= MAX_PDF_TEXT_CHARS:
                break
        return "\n".join(chunks)[:MAX_PDF_TEXT_CHARS]
    except Exception as exc:
        logger.warning("PDF text extraction failed: %s", type(exc).__name__)
        return ""
