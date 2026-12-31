from __future__ import annotations

import base64
import io
import logging
import re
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


def crc16_ccitt_false(text: str) -> int:
    crc = 0xFFFF
    for ch in text:
        crc ^= (ord(ch) & 0xFF) << 8
        for _ in range(8):
            crc = ((crc << 1) ^ 0x1021) & 0xFFFF if (crc & 0x8000) else (crc << 1) & 0xFFFF
    return crc


def parse_telebirr_qr(payload: str) -> str | None:
    """Decode Telebirr's in-app EMVCo-style Base64 TLV QR payload with CRC-16 check.

    Returns the 10-char transaction reference if valid, else None.
    """
    raw = re.sub(r"\s+", "", payload or "")
    if not raw or len(raw) > 1024:
        return None

    hex_str: str | None = None
    b64 = raw.replace("-", "+").replace("_", "/")
    if re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", b64):
        rem = len(b64) % 4
        if rem != 1:
            padded = b64 + ("=" * (4 - rem) if rem and "=" not in b64 else "")
            try:
                decoded = base64.b64decode(padded, validate=True).decode("ascii")
                if len(decoded) <= 512 and len(decoded) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", decoded):
                    hex_str = decoded
            except Exception:
                pass

    if hex_str is None and len(raw) <= 512 and len(raw) % 2 == 0 and re.fullmatch(r"[0-9A-Fa-f]+", raw):
        hex_str = raw
    if not hex_str:
        return None

    entries: list[tuple[str, str, int]] = []
    i = 0
    while i < len(hex_str):
        if len(entries) >= 16 or i + 4 > len(hex_str):
            return None
        tag = hex_str[i : i + 2].upper()
        len_txt = hex_str[i + 2 : i + 4]
        if not len_txt.isdigit():
            return None
        length = int(len_txt)
        at = i + 4
        if length == 0 or at + length > len(hex_str):
            return None
        entries.append((tag, hex_str[at : at + length], at))
        i = at + length

    if len(entries) < 2:
        return None
    crc_tag, crc_val, crc_at = entries[-1]
    if crc_tag != "63" or len(crc_val) != 4 or not re.fullmatch(r"[0-9A-Fa-f]{4}", crc_val):
        return None
    if crc16_ccitt_false(hex_str[:crc_at]) != int(crc_val, 16):
        return None

    containers = [val for tag, val, _ in entries if tag == "81"]
    if len(containers) != 1:
        return None
    try:
        inner_bytes = bytes.fromhex(containers[0])
    except ValueError:
        return None

    j = 0
    inner: dict[int, bytes] = {}
    while j < len(inner_bytes):
        if j + 2 > len(inner_bytes):
            return None
        t = inner_bytes[j]
        ln = inner_bytes[j + 1]
        if ln >= 0x80 or j + 2 + ln > len(inner_bytes) or t in inner:
            return None
        inner[t] = inner_bytes[j + 2 : j + 2 + ln]
        j += 2 + ln

    ref_bytes = inner.get(0x00)
    if not ref_bytes:
        return None
    try:
        ref = ref_bytes.decode("ascii")
    except UnicodeDecodeError:
        return None
    return ref if re.fullmatch(r"[A-Z0-9]{10}", ref) else None


def decode_qr_texts(image_bytes: bytes) -> list[str]:
    """Decode QR/barcode strings from screenshot image bytes using zxing-cpp + Pillow."""
    from PIL import Image, ImageOps
    import zxingcpp

    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        variants = [rgb]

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
    # 1. Telebirr in-app EMVCo Base64 TLV QR payload (with CRC-16 check)
    tb_ref = parse_telebirr_qr(text)
    if tb_ref:
        conn = registry.get("telebirr")
        if conn is not None:
            return conn, tb_ref, {}

    # 2. Direct receipt URL or reference
    detected = registry.auto_detect(text)
    if detected is not None:
        return detected

    if selected_provider and selected_provider != "auto":
        conn = registry.get(selected_provider)
        if conn is not None:
            extracted = conn.extract_reference(text)
            if extracted is not None:
                return conn, extracted[0], extracted[1]

    # 3. Scan OCR tokens for a Telebirr reference/URL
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
    """Extract ONLY the Telebirr URL/reference from a receipt screenshot.

    SECURITY: Never trusts amounts, names, or statuses drawn in the screenshot or QR.
    Callers MUST pass the extracted reference to live VerificationService.verify_for_user().
    """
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
