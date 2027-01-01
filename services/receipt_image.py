from __future__ import annotations

import base64
import io
import logging
import re
import shutil
from dataclasses import dataclass

from connectors.base import ReceiptConnector
from connectors.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

MAX_IMAGE_SIDE_FOR_UPSCALE = 3600

# Labels commonly printed next to transaction IDs on Telebirr & CBE screenshots.
_LABELED_ID_PATTERNS = [
    re.compile(
        r"(?:transaction\s*(?:number|no\.?|id|ref(?:erence)?)|invoice\s*(?:no\.?|number)|"
        r"receipt\s*(?:no\.?|number|id)|vat\s*(?:receipt|invoice)\s*(?:no\.?|number)|"
        r"reference\s*(?:no\.?|number|id)?|ref\s*(?:no\.?|#)|"
        r"የግብይት\s*ቁጥር(?:ዎ)?|የደረሰኝ\s*ቁጥር(?:ዎ)?|መለያ\s*ቁጥር(?:ዎ)?)"
        r"(?:\s*\([^)]{0,30}\))?"  # optional "(VAT Invoice No)" suffix
        r"\s*[:#=\-]?\s*"
        r"([A-Za-z0-9|][A-Za-z0-9| \-]{6,22}[A-Za-z0-9|])",
        re.IGNORECASE,
    ),
]

_URL_IN_TEXT_RE = re.compile(r"https?://[^\s<>\"']+", re.IGNORECASE)
_CBE_FT_TOKEN_RE = re.compile(r"\b(FT[A-Z0-9|lO]{8,14})\b", re.IGNORECASE)
_TELEBIRR_TOKEN_RE = re.compile(r"\b([A-Z0-9]{10})\b", re.IGNORECASE)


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


def detect_provider_from_text(text: str) -> str | None:
    """Detect Ethiopian payment provider from OCR screenshot words."""
    low = (text or "").lower()
    if not low:
        return None
    is_tb = ("telebirr" in low) or ("ethio telecom" in low) or ("ቴሌብር" in low)
    is_cbe = (
        ("commercial bank of ethiopia" in low)
        or bool(re.search(r"\bcbe\b", low))
        or ("mbreciept" in low)
        or ("mbreceipt" in low)
        or ("የኢትዮጵያ ንግድ ባንክ" in low)
    )
    if is_tb and not is_cbe:
        return "telebirr"
    if is_cbe and not is_tb:
        return "cbe"
    return None


def _normalize_cbe_ft_ocr(raw_token: str) -> str | None:
    """Normalize spaces and common OCR errors in CBE FT references (e.g. FT2635O FQCGM -> FT26350FQCGM).

    Only fixes O->0 and I/l/|->1 inside the 5-digit YYDDD date prefix [2:7] where CBE always uses digits.
    """
    compact = re.sub(r"[\s\-]+", "", raw_token).replace("|", "1").replace("l", "1").upper()
    if not compact.startswith("FT") or not (10 <= len(compact) <= 16):
        return None
    date_part = compact[2:7].replace("O", "0").replace("I", "1")
    rest = compact[7:]
    candidate = f"FT{date_part}{rest}"
    if not re.fullmatch(r"FT[A-Z0-9]{8,14}", candidate):
        return None
    # Require at least 4 digits in the date segment to reject random English words starting with FT.
    if sum(ch.isdigit() for ch in candidate[2:7]) < 4:
        return None
    return candidate


def _normalize_telebirr_ocr(raw_token: str) -> str | None:
    """Normalize spaces and unmistakable non-uppercase glyphs in Telebirr 10-char IDs."""
    compact = re.sub(r"[\s\-]+", "", raw_token)
    if not compact:
        return None
    # Keep real uppercase letters like 'O' and 'I' intact (Telebirr IDs can contain them!).
    # Replace only unmistakable OCR confusion glyphs: '|' -> '1' and lowercase 'l' -> '1'.
    cleaned = compact.replace("|", "1").replace("l", "1").upper()
    if not re.fullmatch(r"[A-Z0-9]{10}", cleaned):
        return None
    if cleaned.startswith("FT"):
        return None
    # Must contain both letters and digits so normal words/dates aren't mistaken for Telebirr IDs.
    if not (re.search(r"[A-Z]", cleaned) and re.search(r"[0-9]", cleaned)):
        return None
    return cleaned


def _decode_qr_with_opencv(pil_img) -> list[str]:
    """Decode single or multiple QR codes using OpenCV's QRCodeDetector."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return []

    arr = np.array(pil_img)
    if arr.ndim == 2:
        cv_img = arr
    else:
        cv_img = cv2.cvtColor(arr, cv2.COLOR_RGB2BGR)

    detector = cv2.QRCodeDetector()
    found: list[str] = []
    try:
        ok, decoded_info, _, _ = detector.detectAndDecodeMulti(cv_img)
        if ok and decoded_info:
            for item in decoded_info:
                txt = (item or "").strip()
                if txt:
                    found.append(txt)
    except Exception:
        pass

    if not found:
        try:
            txt, _, _ = detector.detectAndDecode(cv_img)
            txt = (txt or "").strip()
            if txt:
                found.append(txt)
        except Exception:
            pass
    return found


def decode_qr_texts(image_bytes: bytes) -> list[str]:
    """Decode EVERY QR code in image bytes using zxing-cpp + OpenCV (cv2.QRCodeDetector).

    Tries 4 passes before giving up:
      1. Original image
      2. 2x enlarged copy
      3. Grayscale copy (autocontrast)
      4. Sharpened copy
    """
    from PIL import Image, ImageFilter, ImageOps
    import zxingcpp

    with Image.open(io.BytesIO(image_bytes)) as img:
        rgb = img.convert("RGB")
        variants = [rgb]

        if max(rgb.size) * 2 <= MAX_IMAGE_SIDE_FOR_UPSCALE:
            enlarged = rgb.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.LANCZOS)
        else:
            enlarged = rgb
        if enlarged is not rgb:
            variants.append(enlarged)

        gray = ImageOps.autocontrast(rgb.convert("L"))
        variants.append(gray)

        sharpened = gray.filter(ImageFilter.SHARPEN)
        variants.append(sharpened)

        # Also try sharpened 2x grayscale as a final rescue for tiny receipt QR codes.
        if max(rgb.size) < 1800 and max(rgb.size) * 2 <= MAX_IMAGE_SIDE_FOR_UPSCALE:
            variants.append(
                gray.resize((rgb.width * 2, rgb.height * 2), Image.Resampling.LANCZOS).filter(
                    ImageFilter.SHARPEN
                )
            )

        found: list[str] = []
        seen: set[str] = set()
        for variant in variants:
            try:
                results = zxingcpp.read_barcodes(variant)
            except Exception as exc:
                logger.debug("zxing-cpp QR pass failed: %s", type(exc).__name__)
                results = []
            for item in results:
                text = (getattr(item, "text", "") or "").strip()
                if text and text not in seen:
                    seen.add(text)
                    found.append(text)

            for text in _decode_qr_with_opencv(variant):
                if text not in seen:
                    seen.add(text)
                    found.append(text)
        return found


def _image_blur_score(image_bytes: bytes) -> float | None:
    """Return Laplacian variance sharpness score (lower = blurrier), or None if OpenCV unavailable."""
    try:
        import cv2
        import numpy as np
    except ImportError:
        return None
    buf = np.frombuffer(image_bytes, dtype=np.uint8)
    gray = cv2.imdecode(buf, cv2.IMREAD_GRAYSCALE)
    if gray is None:
        return None
    return float(cv2.Laplacian(gray, cv2.CV_64F).var())


def _select_tesseract_langs(tesseract_bin: str) -> str:
    """Prefer 'eng+amh' when Amharic traineddata is installed, else fall back to 'eng'."""
    try:
        import pytesseract

        pytesseract.pytesseract.tesseract_cmd = tesseract_bin
        langs = set(pytesseract.get_languages(config=""))
        if "amh" in langs and "eng" in langs:
            return "eng+amh"
        if "eng" in langs:
            return "eng"
        if "amh" in langs:
            return "amh"
    except Exception:
        pass
    return "eng"


def _preprocess_for_ocr(image_bytes: bytes):
    """Build in-memory OCR image variants (grayscale + upscaled + sharpened)."""
    from PIL import Image, ImageFilter, ImageOps

    with Image.open(io.BytesIO(image_bytes)) as img:
        gray = ImageOps.autocontrast(img.convert("L"))
        if gray.width < 1200 and max(gray.size) * 2 <= MAX_IMAGE_SIDE_FOR_UPSCALE:
            scaled = gray.resize((gray.width * 2, gray.height * 2), Image.Resampling.LANCZOS)
        else:
            scaled = gray
        sharpened = scaled.filter(ImageFilter.SHARPEN)
        return sharpened


def extract_ocr_text_local(image_bytes: bytes) -> str | None:
    """Offline OCR in memory via Tesseract (`eng+amh` when available). Never writes to disk."""
    tesseract_bin = shutil.which("tesseract")
    if not tesseract_bin:
        logger.debug("Tesseract binary not found in PATH; skipping OCR.")
        return None

    try:
        import pytesseract
    except ImportError:
        logger.debug("pytesseract not installed; skipping OCR.")
        return None

    lang = _select_tesseract_langs(tesseract_bin)
    try:
        ocr_img = _preprocess_for_ocr(image_bytes)
        text = pytesseract.image_to_string(ocr_img, lang=lang, config="--psm 6", timeout=10)
        return (text or "").strip() or None
    except Exception as exc:
        logger.warning("Local Tesseract OCR failed (%s): %s", lang, type(exc).__name__)
        return None


def _match_qr_text(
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

    # 2. Direct receipt URL (or exact reference)
    detected = registry.auto_detect(text)
    if detected is not None:
        return detected

    if selected_provider and selected_provider != "auto":
        conn = registry.get(selected_provider)
        if conn is not None:
            extracted = conn.extract_reference(text)
            if extracted is not None:
                return conn, extracted[0], extracted[1]
    return None


def extract_reference_from_ocr_text(
    ocr_text: str,
    registry: ConnectorRegistry,
    *,
    selected_provider: str | None = None,
) -> tuple[ReceiptConnector, str, dict[str, str]] | None:
    """Extract (connector, reference, extra) from OCR text with safe mistake tolerance."""
    if not ocr_text or not ocr_text.strip():
        return None

    # 1. Direct URL inside OCR text (highest confidence)
    for url_match in _URL_IN_TEXT_RE.finditer(ocr_text):
        url_candidate = url_match.group(0).rstrip(".,;:)]}")
        det = registry.auto_detect(url_candidate)
        if det is not None:
            return det

    # Determine provider hint from receipt wording (overrides generic guess when unambiguous)
    text_provider = detect_provider_from_text(ocr_text)
    hint = text_provider or (selected_provider if selected_provider != "auto" else None)

    def _try_candidate(raw_candidate: str) -> tuple[ReceiptConnector, str, dict[str, str]] | None:
        # Handle space-split tokens after a label, stopping before the next unrelated word.
        tokens = raw_candidate.strip().split()
        # Try joined prefixes of 1..3 chunks (e.g. "FT 26350 FQCGM", "DLQ86 J2P4M")
        candidates: list[str] = []
        for n in range(1, min(len(tokens), 3) + 1):
            joined = "".join(tokens[:n]).strip(".,;:()[]<>\"'")
            if 8 <= len(joined) <= 20:
                candidates.append(joined)
        for cand in candidates:
            if hint == "cbe" or cand.upper().startswith("FT"):
                cbe_norm = _normalize_cbe_ft_ocr(cand)
                cbe_conn = registry.get("cbe")
                if cbe_norm and cbe_conn is not None and cbe_conn.validate_reference(cbe_norm):
                    return cbe_conn, cbe_norm, {}
            if hint != "cbe":
                tb_norm = _normalize_telebirr_ocr(cand)
                tb_conn = registry.get("telebirr")
                if tb_norm and tb_conn is not None and tb_conn.validate_reference(tb_norm):
                    return tb_conn, tb_norm, {}
        return None

    # 2. Labeled IDs ("Transaction Number", "Invoice No", "Reference No", "VAT Receipt No", ...)
    for pat in _LABELED_ID_PATTERNS:
        for match in pat.finditer(ocr_text):
            hit = _try_candidate(match.group(1))
            if hit is not None:
                return hit

    # 3. Unlabeled FT reference token (CBE)
    cbe_conn = registry.get("cbe")
    if cbe_conn is not None and hint in {None, "cbe"}:
        for match in _CBE_FT_TOKEN_RE.finditer(ocr_text):
            cbe_norm = _normalize_cbe_ft_ocr(match.group(1))
            if cbe_norm and cbe_conn.validate_reference(cbe_norm):
                return cbe_conn, cbe_norm, {}

    # 4. Unlabeled 10-char mixed alphanumeric token (Telebirr)
    tb_conn = registry.get("telebirr")
    if tb_conn is not None and hint in {None, "telebirr"}:
        for match in _TELEBIRR_TOKEN_RE.finditer(ocr_text):
            tb_norm = _normalize_telebirr_ocr(match.group(1))
            if tb_norm and tb_conn.validate_reference(tb_norm):
                return tb_conn, tb_norm, {}

    return None


def extract_reference_from_image(
    image_bytes: bytes,
    registry: ConnectorRegistry,
    *,
    selected_provider: str | None = None,
) -> ExtractedReceiptInput | None:
    """Extract ONLY the URL/reference from a Telebirr or CBE screenshot (QR first, then OCR).

    SECURITY: Never trusts amounts, names, or statuses drawn in the screenshot or QR.
    Callers MUST pass the extracted reference to live VerificationService.verify_for_user().
    """
    # Step A: Try EVERY decoded QR code across original / 2x / grayscale / sharpened passes.
    try:
        qr_texts = decode_qr_texts(image_bytes)
    except Exception as exc:
        logger.warning("Image QR decoding failed: %s", type(exc).__name__)
        qr_texts = []

    for qr in qr_texts:
        matched = _match_qr_text(qr, registry, selected_provider=selected_provider)
        if matched is not None:
            conn, ref, extra = matched
            return ExtractedReceiptInput(
                connector=conn,
                reference=ref,
                extra=extra,
                source="qr",
                raw_text=qr,
            )

    # Step B: No usable QR found -> run Tesseract OCR (eng+amh) in memory.
    blur = _image_blur_score(image_bytes)
    if blur is not None and blur < 12.0:
        logger.info("Refusing severely blurry image for OCR (laplacian_var=%.2f)", blur)
        return None

    ocr_text = extract_ocr_text_local(image_bytes)
    if ocr_text:
        matched = extract_reference_from_ocr_text(
            ocr_text,
            registry,
            selected_provider=selected_provider,
        )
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
