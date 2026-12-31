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

# Public frontend parameters from BoA's own slip web app (cs.bankofabyssinia.com/slip/assets/index-*.js).
# SECURITY: Public key means anyone can mint a QR payload; decrypted data is ONLY used
# to look up the receipt live at BoA — NEVER trusted as proof of payment!
_BOA_QR_PASSWORD = b"ELqVy2g4pGWLUIKSa+1ijwpPy6eDxBFBLBPrJ24v/IA="
_BOA_QR_SALT = b"salt"
_BOA_QR_IV = b"1234567890123456"
_BOA_QR_ITERATIONS = 10_000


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


def parse_boa_qr(payload: str) -> tuple[str, dict[str, str]] | None:
    """Decrypt BoA's AES-256-CBC receipt QR code to extract (ref, account_last5 extras).

    NEVER verified on its own — caller MUST pass to live BoAConnector.verify().
    """
    raw = (payload or "").strip()
    if len(raw) < 24 or len(raw) > 2048:
        return None
    try:
        ciphertext = base64.b64decode(raw, validate=True)
        if not ciphertext or len(ciphertext) % 16 != 0:
            return None
        from cryptography.hazmat.primitives import hashes, padding
        from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
        from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC

        kdf = PBKDF2HMAC(
            algorithm=hashes.SHA1(),
            length=32,
            salt=_BOA_QR_SALT,
            iterations=_BOA_QR_ITERATIONS,
        )
        key = kdf.derive(_BOA_QR_PASSWORD)
        cipher = Cipher(algorithms.AES(key), modes.CBC(_BOA_QR_IV))
        decryptor = cipher.decryptor()
        padded = decryptor.update(ciphertext) + decryptor.finalize()
        unpadder = padding.PKCS7(128).unpadder()
        plaintext = (unpadder.update(padded) + unpadder.finalize()).decode("utf-8", errors="strict")
    except Exception:
        return None

    parts = [p.strip() for p in plaintext.split(",")]
    if len(parts) < 7:
        return None
    sender_acct, _, _, ref, _, receiver_acct, _ = parts[:7]
    ref_clean = ref.upper()
    if not re.fullmatch(r"[A-Z0-9_-]{8,40}", ref_clean):
        return None
    extra: dict[str, str] = {}
    rec_d = re.sub(r"\D", "", receiver_acct)[-5:]
    snd_d = re.sub(r"\D", "", sender_acct)[-5:]
    if len(rec_d) == 5:
        extra["account_last5"] = rec_d
    if len(snd_d) == 5 and snd_d != rec_d:
        extra["alt_account_last5"] = snd_d
    return ref_clean, extra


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
    # 1. Special binary/encoded QR formats (Telebirr EMVCo TLV, BoA AES-256-CBC)
    tb_ref = parse_telebirr_qr(text)
    if tb_ref:
        conn = registry.get("telebirr")
        if conn is not None:
            return conn, tb_ref, {}

    boa_qr = parse_boa_qr(text)
    if boa_qr:
        conn = registry.get("boa")
        if conn is not None:
            return conn, boa_qr[0], boa_qr[1]

    # 2. Try direct auto-detect on whole QR/text string (best for official receipt URLs).
    detected = registry.auto_detect(text)
    if detected is not None:
        return detected

    # 3. If user already picked a provider, try extracting from that connector.
    if selected_provider and selected_provider != "auto":
        conn = registry.get(selected_provider)
        if conn is not None:
            extracted = conn.extract_reference(text)
            if extracted is not None:
                return conn, extracted[0], extracted[1]

    # 4. For OCR text blobs, scan tokens for any valid ref or URL.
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
    """Extract ONLY the transaction URL/reference (+ lookup suffix from QR) from a screenshot.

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
