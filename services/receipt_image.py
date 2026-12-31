from __future__ import annotations

import io
import logging
import shutil
import subprocess
from dataclasses import dataclass

from connectors.base import ReceiptConnector
from connectors.registry import ConnectorRegistry

logger = logging.getLogger(__name__)


@dataclass
class ExtractedReceiptInput:
    """Reference extracted from a receipt screenshot (MUST still be verified live!)."""

    connector: ReceiptConnector | None
    reference: str
    extra: dict[str, str]
    source: str  # "qr" | "ocr"
    raw_text: str


def decode_qr_texts(image_bytes: bytes) -> list[str]:
    """Decode QR/barcode strings from screenshot image bytes using zxing-cpp + Pillow."""
    from PIL import Image, ImageOps
    import zxingcpp

    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        variants = [rgb]

        # If compressed/small QR fails on first pass, try grayscale autocontrast + 2x upscale.
        gray = ImageOps.autocontrast(rgb.convert("L"))
        variants.append(gray)
        if max(rgb.size) < 1800:
            variants.append(gray.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.LANCZOS))

        found: list[str] = []
        seen: set[str] = set()
        for variant in variants:
            try:
                results = zxingcpp.read_barcodes(variant)
            except Exception as exc:
                logger.debug("QR decode pass failed: %s", type(exc).__name__)
                continue
            for item in results:
                text = (getattr(item, "text", "") or "").strip()
                if text and text not in seen:
                    seen.add(text)
                    found.append(text)
            if found:
                break
        return found


def extract_ocr_text_local(image_bytes: bytes) -> str | None:
    """Optional offline OCR via system Tesseract binary if installed."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        return None
    try:
        proc = subprocess.run(
            [tesseract_bin, "stdin", "stdout", "--psm", "6"],
            input=image_bytes,
            capture_output=True,
            timeout=8,
            check=False,
        )
    except Exception as exc:
        logger.debug("Local tesseract OCR failed: %s", type(exc).__name__)
        return None
    if proc.returncode != 0:
        return None
    text = proc.stdout.decode("utf-8", errors="ignore").strip()
    return text or None


def _match_text_against_registry(
    text: str,
    registry: ConnectorRegistry,
    selected_provider: str | None = None,
) -> tuple[ReceiptConnector, str, dict[str, str]] | None:
    # 1. Try direct auto-detect on whole QR/text string (best for official receipt URLs).
    detected = registry.auto_detect(text)
    if detected is not None:
        return detected

    # 2. If user already picked a provider, try extracting from that connector.
    if selected_provider and selected_provider != "auto":
        conn = registry.get(selected_provider)
        if conn is not None:
            extracted = conn.extract_reference(text)
            if extracted is not None:
                return conn, extracted[0], extracted[1]

    # 3. For OCR text blobs, scan whitespace/punctuation tokens for any valid ref or URL.
    for token in text.split():
        cleaned = token.strip(".,;:()[]<>\"'")
        if len(cleaned) < 6:
            continue
        det = registry.auto_detect(cleaned)
        if det is not None:
            return det
    return None


def extract_reference_from_image(
    image_bytes: bytes,
    registry: ConnectorRegistry,
    *,
    selected_provider: str | None = None,
) -> ExtractedReceiptInput | None:
    """Extract ONLY the transaction URL/reference from a receipt screenshot.

    SECURITY: Never trusts amounts, names, or statuses drawn in the screenshot.
    Callers MUST pass the extracted reference to live VerificationService.verify_for_user().
    """
    # 1. QR code first (most accurate).
    try:
        qr_texts = decode_qr_texts(image_bytes)
    except Exception as exc:
        logger.warning("Image QR decoding failed: %s", type(exc).__name__)
        qr_texts = []

    for qr in qr_texts:
        matched = _match_text_against_registry(qr, registry, selected_provider=selected_provider)
        if matched is not None:
            conn, ref, extra = matched
            return ExtractedReceiptInput(
                connector=conn,
                reference=ref,
                extra=extra,
                source="qr",
                raw_text=qr,
            )

    # 2. Optional offline OCR fallback if Tesseract is installed on the host.
    ocr_text = extract_ocr_text_local(image_bytes)
    if ocr_text:
        matched = _match_text_against_registry(ocr_text, registry, selected_provider=selected_provider)
        if matched is not None:
            conn, ref, extra = matched
            return ExtractedReceiptInput(
                connector=conn,
                reference=ref,
                extra=extra,
                source="ocr",
                raw_text=ocr_text,
            )

    return None
