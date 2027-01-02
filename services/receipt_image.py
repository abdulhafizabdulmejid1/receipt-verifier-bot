from __future__ import annotations

import base64
import html
import importlib.metadata
import io
import json
import logging
import os
import re
import shutil
import subprocess
import threading
from dataclasses import dataclass, field
from typing import Any

import cv2
import numpy as np
from PIL import Image, ImageOps

from connectors.base import ReceiptConnector
from connectors.registry import ConnectorRegistry

logger = logging.getLogger(__name__)

_QUIET_ZONE_PX = 40
_MAX_OCR_SIDE = 2400
_MAX_QR_SIDE = 3600
_MAX_RAPID_SIDE = 1800

_RAPID_LOCK = threading.Lock()
_RAPID_ENGINE: Any = None
_RAPID_ERROR: str | None = None

_SUPPORTED_IMAGE_EXTS = (".jpg", ".jpeg", ".png", ".webp", ".bmp", ".tif", ".tiff")

_LABEL_PATTERN = (
    r"(?:transaction\s*(?:number|no\.?|id)|invoice\s*(?:no\.?|number)|"
    r"reference\s*(?:no\.?|number)?|ref\.?\s*(?:no\.?|number)?|"
    r"vat\s*receipt\s*(?:no\.?|number)|receipt\s*(?:no\.?|number)|"
    r"trans\.?\s*id|payment\s*(?:ref|id)|ft\s*(?:no\.?|number)?)"
)

_OCR_BLACKLIST = {
    "TRANSACTION",
    "COMMERCIAL",
    "SUCCESSFUL",
    "COMPLETION",
    "COMPLETED",
    "ETHIOTELECOM",
    "TELEBIRR20",
    "RECOVERY5",
    "ACCOUNT00",
    "REFERENCE1",
}

_PROVIDER_KEYWORDS: tuple[tuple[str, tuple[str, ...]], ...] = (
    ("telebirr", ("telebirr", "ethio telecom", "ethiotelecom", "link your telebirr", "ቴሌብር")),
    (
        "cbe",
        (
            "commercial bank of ethiopia",
            "the bank you can always rely on",
            "mbreciept",
            "mbreceipt",
            "የኢትዮጵያ ንግድ ባንክ",
        ),
    ),
)

_QUERY_ID_KEYS = ("ref", "reference", "id", "receipt", "trx", "tx", "transactionno", "receiptno", "tid")

RAPIDOCR_MEMORY_NOTE = (
    "rapidocr-onnxruntime (~15 MB ONNX models, lazy-loaded only on fallback, ~92 MB measured RAM overhead)"
)


@dataclass
class QRPassResult:
    pass_name: str
    engine: str
    count: int
    texts: list[str] = field(default_factory=list)


@dataclass
class TesseractInfo:
    available: bool
    binary: str | None = None
    version: str | None = None
    languages: list[str] = field(default_factory=list)
    error: str | None = None


@dataclass
class IDCandidate:
    provider_id: str
    reference: str
    extra: dict[str, str]
    source: str  # "QR" | "OCR" | "QR_URL" | "OCR_URL"
    raw_match: str
    is_url: bool
    label: str | None = None


@dataclass
class ImageAnalysisResult:
    source_kind: str = "photo"
    image_format: str | None = None
    width: int = 0
    height: int = 0
    byte_size: int = 0
    selected_photo_info: str | None = None
    qr_passes: list[QRPassResult] = field(default_factory=list)
    qr_texts: list[str] = field(default_factory=list)
    tesseract_info: TesseractInfo = field(default_factory=lambda: TesseractInfo(available=False))
    tesseract_psm6_text: str = ""
    tesseract_psm11_text: str = ""
    ocr_fallback_engine: str | None = None
    ocr_fallback_available: bool = False
    ocr_fallback_ran: bool = False
    ocr_fallback_text: str = ""
    combined_ocr_text: str = ""
    candidates: list[IDCandidate] = field(default_factory=list)
    chosen: IDCandidate | None = None
    decision: str = "unreadable"  # "verify" | "need_link" | "unreadable"
    reason: str = ""


def is_image_document(document: Any) -> bool:
    """True when a Telegram Document is an image (handles missing MIME types via filename)."""
    if document is None:
        return False
    mime = (getattr(document, "mime_type", None) or "").lower()
    if mime.startswith("image/"):
        return True
    name = (getattr(document, "file_name", None) or "").lower()
    return any(name.endswith(ext) for ext in _SUPPORTED_IMAGE_EXTS)


def pick_largest_photo(photos: list[Any]) -> tuple[Any, str]:
    """Always select the largest Telegram PhotoSize by pixel area, then file size."""
    if not photos:
        raise ValueError("No photos provided")
    best = max(photos, key=lambda p: (int(p.width) * int(p.height), int(p.file_size or 0)))
    sizes_summary = ", ".join(f"{p.width}x{p.height}({p.file_size or '?'}B)" for p in photos)
    desc = (
        f"{best.width}x{best.height} ({best.file_size or '?'} B) — "
        f"largest of {len(photos)} [{sizes_summary}]"
    )
    return best, desc


def _find_tesseract_binary() -> str | None:
    found = shutil.which("tesseract")
    if found:
        return found
    for candidate in (
        r"C:\Program Files\Tesseract-OCR\tesseract.exe",
        r"C:\Program Files (x86)\Tesseract-OCR\tesseract.exe",
        os.path.expandvars(r"%LOCALAPPDATA%\Programs\Tesseract-OCR\tesseract.exe"),
    ):
        if candidate and os.path.isfile(candidate):
            return candidate
    return None


def probe_tesseract() -> TesseractInfo:
    """Check whether Tesseract is installed, its version, and installed languages."""
    binary = _find_tesseract_binary()
    if not binary:
        return TesseractInfo(available=False, error="tesseract binary not found in PATH")
    try:
        ver_proc = subprocess.run(
            [binary, "--version"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        ver_out = (ver_proc.stdout or ver_proc.stderr or "").strip().splitlines()
        version_line = ver_out[0].strip() if ver_out else "unknown"
    except Exception as exc:
        return TesseractInfo(available=False, binary=binary, error=f"--version failed: {exc}")

    langs: list[str] = []
    lang_err: str | None = None
    try:
        lang_proc = subprocess.run(
            [binary, "--list-langs"],
            capture_output=True,
            text=True,
            timeout=5,
            check=False,
        )
        raw_lines = (lang_proc.stdout or lang_proc.stderr or "").splitlines()
        for line in raw_lines:
            cleaned = line.strip()
            if not cleaned or cleaned.lower().startswith("list of available languages"):
                continue
            langs.append(cleaned)
    except Exception as exc:
        lang_err = f"--list-langs failed: {exc}"

    return TesseractInfo(
        available=True,
        binary=binary,
        version=version_line,
        languages=langs,
        error=lang_err,
    )


def _pkg_version(name: str) -> str | None:
    try:
        return importlib.metadata.version(name)
    except importlib.metadata.PackageNotFoundError:
        return None


def probe_image_stack() -> dict[str, Any]:
    """Return runtime versions of QR/OCR stack for startup logging and /debugimage."""
    tess = probe_tesseract()
    rapid_ver = _pkg_version("rapidocr-onnxruntime")
    if rapid_ver is None:
        try:
            import rapidocr_onnxruntime  # noqa: F401

            rapid_ver = "installed"
        except Exception:
            rapid_ver = None
    zxing_ver = _pkg_version("zxing-cpp")
    cv_ver = getattr(cv2, "__version__", _pkg_version("opencv-python-headless"))
    pil_ver = _pkg_version("pillow")
    return {
        "tesseract": tess,
        "zxing_cpp": zxing_ver,
        "opencv": cv_ver,
        "pillow": pil_ver,
        "pytesseract": _pkg_version("pytesseract"),
        "rapidocr": rapid_ver,
    }


def _get_rapidocr_engine() -> Any | None:
    global _RAPID_ENGINE, _RAPID_ERROR
    with _RAPID_LOCK:
        if _RAPID_ENGINE is not None:
            return _RAPID_ENGINE
        if _RAPID_ERROR is not None:
            return None
        try:
            from rapidocr_onnxruntime import RapidOCR

            _RAPID_ENGINE = RapidOCR()
            return _RAPID_ENGINE
        except Exception as exc:
            _RAPID_ERROR = f"{type(exc).__name__}: {exc}"
            logger.warning("RapidOCR failed to initialize: %s", _RAPID_ERROR)
            return None


def _run_rapidocr(bgr: np.ndarray) -> str:
    engine = _get_rapidocr_engine()
    if engine is None:
        return ""
    work = bgr
    h, w = work.shape[:2]
    longest = max(h, w)
    if longest > _MAX_RAPID_SIDE:
        scale = _MAX_RAPID_SIDE / float(longest)
        work = cv2.resize(work, None, fx=scale, fy=scale, interpolation=cv2.INTER_AREA)
    result, _ = engine(work)
    if not result:
        return ""
    # Sort lines top-to-bottom, left-to-right for readable label:value pairing.
    lines_with_pos: list[tuple[float, float, str]] = []
    for item in result:
        if len(item) >= 2 and item[1]:
            box = item[0]
            y_top = min(pt[1] for pt in box) if box else 0.0
            x_left = min(pt[0] for pt in box) if box else 0.0
            lines_with_pos.append((y_top, x_left, str(item[1]).strip()))
    lines_with_pos.sort(key=lambda t: (round(t[0] / 12.0), t[1]))
    return "\n".join(txt for _, _, txt in lines_with_pos if txt)


def _add_quiet_zone(img: np.ndarray, border: int = _QUIET_ZONE_PX) -> np.ndarray:
    color = 255 if img.ndim == 2 else (255, 255, 255)
    return cv2.copyMakeBorder(img, border, border, border, border, cv2.BORDER_CONSTANT, value=color)


def _cap_scale(img: np.ndarray, scale: float, max_side: int) -> np.ndarray:
    h, w = img.shape[:2]
    longest = max(h, w)
    if scale > 1.0 and longest * scale > max_side:
        scale = max_side / float(longest)
    if scale <= 0 or abs(scale - 1.0) < 0.02:
        return img
    interp = cv2.INTER_CUBIC if scale > 1.0 else cv2.INTER_AREA
    return cv2.resize(img, None, fx=scale, fy=scale, interpolation=interp)


def _sharpen(img: np.ndarray) -> np.ndarray:
    kernel = np.array([[0, -1, 0], [-1, 5, -1], [0, -1, 0]], dtype=np.float32)
    return cv2.filter2D(img, -1, kernel)


def _decode_zxing(img: np.ndarray) -> list[str]:
    try:
        import zxingcpp
    except ImportError:
        return []
    try:
        results = zxingcpp.read_barcodes(img, try_rotate=True, try_downscale=True)
    except TypeError:
        results = zxingcpp.read_barcodes(img)
    except Exception as exc:
        logger.debug("zxing-cpp error: %s", exc)
        return []
    texts: list[str] = []
    for item in results or []:
        txt = (getattr(item, "text", None) or "").strip()
        if txt and txt not in texts:
            texts.append(txt)
    return texts


def _decode_opencv(img: np.ndarray) -> list[str]:
    det = cv2.QRCodeDetector()
    texts: list[str] = []
    try:
        ok, decoded_info, _, _ = det.detectAndDecodeMulti(img)
        if ok and decoded_info:
            for item in decoded_info:
                cleaned = (item or "").strip()
                if cleaned and cleaned not in texts:
                    texts.append(cleaned)
    except Exception:
        pass
    if not texts:
        try:
            val, _, _ = det.detectAndDecode(img)
            cleaned = (val or "").strip()
            if cleaned:
                texts.append(cleaned)
        except Exception:
            pass
    return texts


def _find_qr_candidate_crops(gray: np.ndarray) -> list[np.ndarray]:
    """Locate square QR-like regions (both via OpenCV detector points and contour heuristics)."""
    h, w = gray.shape[:2]
    crops: list[np.ndarray] = []
    seen_boxes: list[tuple[int, int, int, int]] = []

    def _add_box(x1: int, y1: int, x2: int, y2: int) -> None:
        pad = max(12, int(0.08 * max(x2 - x1, y2 - y1)))
        cx1 = max(0, x1 - pad)
        cy1 = max(0, y1 - pad)
        cx2 = min(w, x2 + pad)
        cy2 = min(h, y2 + pad)
        if cx2 - cx1 < 40 or cy2 - cy1 < 40:
            return
        for ox1, oy1, ox2, oy2 in seen_boxes:
            if abs(cx1 - ox1) < 20 and abs(cy1 - oy1) < 20 and abs(cx2 - ox2) < 20 and abs(cy2 - oy2) < 20:
                return
        seen_boxes.append((cx1, cy1, cx2, cy2))
        crops.append(gray[cy1:cy2, cx1:cx2])

    # 1. OpenCV QR detector corners (even when decode fails on rounded/colored modules)
    try:
        det = cv2.QRCodeDetector()
        ok, pts = det.detect(gray)
        if ok and pts is not None:
            pts_arr = np.asarray(pts).reshape(-1, 2)
            _add_box(
                int(pts_arr[:, 0].min()),
                int(pts_arr[:, 1].min()),
                int(pts_arr[:, 0].max()),
                int(pts_arr[:, 1].max()),
            )
    except Exception:
        pass

    # 2. High-density square contour heuristic (catches rounded/framed receipt QR cards)
    try:
        thresh = cv2.adaptiveThreshold(
            gray, 255, cv2.ADAPTIVE_THRESH_GAUSSIAN_C, cv2.THRESH_BINARY_INV, 31, 9
        )
        closed = cv2.morphologyEx(thresh, cv2.MORPH_CLOSE, np.ones((9, 9), np.uint8))
        contours, _ = cv2.findContours(closed, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
        img_area = float(h * w)
        candidates: list[tuple[float, int, int, int, int]] = []
        for cnt in contours:
            x, y, bw, bh = cv2.boundingRect(cnt)
            area = float(bw * bh)
            if area < img_area * 0.01 or area > img_area * 0.75:
                continue
            aspect = bw / float(bh or 1)
            if 0.72 <= aspect <= 1.38 and min(bw, bh) >= 60:
                candidates.append((area, x, y, x + bw, y + bh))
        candidates.sort(key=lambda t: t[0], reverse=True)
        for _, x1, y1, x2, y2 in candidates[:3]:
            _add_box(x1, y1, x2, y2)
    except Exception:
        pass

    return crops[:4]


def _try_decode_base64_payload(raw: str) -> list[str]:
    """Safely decode Base64 strings that might wrap a Telebirr URL, JSON, or receipt ID."""
    compact = re.sub(r"\s+", "", raw.strip())
    if len(compact) < 12 or len(compact) > 2048:
        return []
    if not re.fullmatch(r"[A-Za-z0-9+/=_-]+", compact):
        return []
    padded = compact + "=" * ((4 - len(compact) % 4) % 4)
    decoded_variants: list[str] = []
    for decoder in (base64.b64decode, base64.urlsafe_b64decode):
        try:
            blob = decoder(padded.encode("ascii"))
            text = blob.decode("utf-8")
        except Exception:
            continue
        if not text or not any(ch.isalnum() for ch in text):
            continue
        printable_ratio = sum(1 for ch in text if 32 <= ord(ch) <= 126 or ch in "\r\n\t") / len(text)
        if printable_ratio >= 0.90 and text not in decoded_variants:
            decoded_variants.append(text.strip())
    return decoded_variants


def _extract_query_values(url_or_qs: str) -> list[str]:
    found: list[str] = []
    for m in re.finditer(r"[?&]([A-Za-z0-9_]+)=([^&#\s]+)", url_or_qs):
        key = m.group(1).lower()
        if key in _QUERY_ID_KEYS:
            val = m.group(2).strip()
            if val and val not in found:
                found.append(val)
    return found


def parse_qr_payload(raw_qr: str, registry: ConnectorRegistry) -> IDCandidate | None:
    """Parse real QR payloads: direct URL, JSON, Base64 URL/JSON/ID, or receipt ID."""
    raw = (raw_qr or "").strip()
    if not raw:
        return None

    # Build candidate strings to inspect: raw, JSON field values, Base64 decoded text, query params
    inspect_items: list[tuple[str, str]] = [(raw, "direct")]

    if raw.startswith("{") and raw.endswith("}"):
        try:
            obj = json.loads(raw)
            if isinstance(obj, dict):
                for v in obj.values():
                    if isinstance(v, (str, int)):
                        s = str(v).strip()
                        if s:
                            inspect_items.append((s, "json"))
        except ValueError:
            pass

    for b64_text in _try_decode_base64_payload(raw):
        inspect_items.append((b64_text, "base64"))
        if b64_text.startswith("{") and b64_text.endswith("}"):
            try:
                obj = json.loads(b64_text)
                if isinstance(obj, dict):
                    for v in obj.values():
                        if isinstance(v, (str, int)):
                            s = str(v).strip()
                            if s:
                                inspect_items.append((s, "base64_json"))
            except ValueError:
                pass

    # Pass A: prefer URL matches from any connector first
    for item_text, label in inspect_items:
        detected = registry.auto_detect(item_text)
        if detected is not None:
            conn, ref, extra = detected
            is_url = conn.has_receipt_url(item_text)
            if is_url:
                return IDCandidate(
                    provider_id=conn.provider_id,
                    reference=ref,
                    extra=extra,
                    source="QR_URL",
                    raw_match=raw,
                    is_url=True,
                    label=f"qr:{label}",
                )

    # Pass B: query param values (for generic wrapped URLs)
    for item_text, label in list(inspect_items):
        if "=" in item_text and ("?" in item_text or "&" in item_text):
            for val in _extract_query_values(item_text):
                detected = registry.auto_detect(val)
                if detected is not None:
                    conn, ref, extra = detected
                    return IDCandidate(
                        provider_id=conn.provider_id,
                        reference=ref,
                        extra=extra,
                        source="QR",
                        raw_match=raw,
                        is_url=conn.has_receipt_url(val),
                        label=f"qr:{label}_param",
                    )

    # Pass C: direct non-URL receipt ID inside QR (e.g. bare Telebirr 10-char ref or FT ref)
    for item_text, label in inspect_items:
        detected = registry.auto_detect(item_text)
        if detected is not None:
            conn, ref, extra = detected
            return IDCandidate(
                provider_id=conn.provider_id,
                reference=ref,
                extra=extra,
                source="QR",
                raw_match=raw,
                is_url=False,
                label=f"qr:{label}",
            )

    return None


def _decode_qr_passes(
    bgr: np.ndarray,
    gray: np.ndarray,
    registry: ConnectorRegistry,
    *,
    debug: bool,
) -> tuple[list[QRPassResult], list[str]]:
    passes: list[QRPassResult] = []
    all_texts: list[str] = []
    found_usable = False

    def _run_engines(pass_name: str, img: np.ndarray) -> None:
        nonlocal found_usable
        padded = _add_quiet_zone(img, _QUIET_ZONE_PX)
        for engine_name, fn in (("zxing-cpp", _decode_zxing), ("opencv", _decode_opencv)):
            texts = fn(padded)
            passes.append(QRPassResult(pass_name=pass_name, engine=engine_name, count=len(texts), texts=texts))
            for txt in texts:
                if txt not in all_texts:
                    all_texts.append(txt)
                if parse_qr_payload(txt, registry) is not None:
                    found_usable = True

    variants: list[tuple[str, np.ndarray]] = [("original", bgr)]
    h, w = gray.shape[:2]
    if min(h, w) >= 300:
        variants.append(("scale_0.5x", _cap_scale(gray, 0.5, _MAX_QR_SIDE)))
    variants.append(("scale_2x", _cap_scale(gray, 2.0, _MAX_QR_SIDE)))
    variants.append(("scale_3x", _cap_scale(gray, 3.0, _MAX_QR_SIDE)))
    variants.append(("grayscale", gray))
    variants.append(("sharpened", _sharpen(gray)))
    variants.append(("inverted", cv2.bitwise_not(gray)))

    for name, img in variants:
        _run_engines(name, img)
        if found_usable and not debug:
            return passes, all_texts

    # Cropped QR area passes with >=40px quiet zone
    for idx, crop in enumerate(_find_qr_candidate_crops(gray), start=1):
        _run_engines(f"qr_crop_{idx}", crop)
        if found_usable and not debug:
            return passes, all_texts
        _run_engines(f"qr_crop_{idx}_2x", _cap_scale(crop, 2.0, _MAX_QR_SIDE))
        if found_usable and not debug:
            return passes, all_texts
        _run_engines(f"qr_crop_{idx}_inv", cv2.bitwise_not(crop))
        if found_usable and not debug:
            return passes, all_texts

    return passes, all_texts


def _preprocess_for_ocr(gray: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Upscale 2x-3x (capped for RAM) and build adaptive-thresholded image."""
    h, w = gray.shape[:2]
    scale = 3.0 if w < 600 else 2.0
    if max(h, w) * scale > _MAX_OCR_SIDE:
        scale = _MAX_OCR_SIDE / float(max(h, w))
    upscaled = _cap_scale(gray, max(1.0, scale), _MAX_OCR_SIDE)
    adaptive = cv2.adaptiveThreshold(
        upscaled,
        255,
        cv2.ADAPTIVE_THRESH_GAUSSIAN_C,
        cv2.THRESH_BINARY,
        31,
        11,
    )
    return upscaled, adaptive


def _run_tesseract(
    tess_info: TesseractInfo,
    adaptive: np.ndarray,
    upscaled_gray: np.ndarray,
) -> tuple[str, str]:
    if not tess_info.available or not tess_info.binary:
        return "", ""
    try:
        import pytesseract
    except ImportError:
        return "", ""

    pytesseract.pytesseract.tesseract_cmd = tess_info.binary
    lang = "eng+amh" if "amh" in tess_info.languages else "eng"
    psm6 = ""
    psm11 = ""
    try:
        psm6 = (pytesseract.image_to_string(adaptive, lang=lang, config="--oem 3 --psm 6") or "").strip()
    except Exception as exc:
        logger.warning("Tesseract psm6 failed: %s", exc)
    try:
        psm11 = (pytesseract.image_to_string(adaptive, lang=lang, config="--oem 3 --psm 11") or "").strip()
    except Exception as exc:
        logger.warning("Tesseract psm11 failed: %s", exc)

    # Fallback to plain upscaled grayscale if adaptive thresholding eroded thin UI text.
    if len(psm6) + len(psm11) < 30:
        try:
            g6 = (pytesseract.image_to_string(upscaled_gray, lang=lang, config="--oem 3 --psm 6") or "").strip()
            if g6:
                psm6 = f"{psm6}\n{g6}".strip()
        except Exception as exc:
            logger.debug("Tesseract gray psm6 failed: %s", exc)
        try:
            g11 = (pytesseract.image_to_string(upscaled_gray, lang=lang, config="--oem 3 --psm 11") or "").strip()
            if g11:
                psm11 = f"{psm11}\n{g11}".strip()
        except Exception as exc:
            logger.debug("Tesseract gray psm11 failed: %s", exc)

    return psm6, psm11


def _detect_provider_hint(text: str) -> str | None:
    low = text.lower()
    # CBE header/footer phrases take precedence over receiver bank mentions inside transfer text.
    for provider_id, phrases in _PROVIDER_KEYWORDS:
        if any(p in low for p in phrases):
            return provider_id
    return None


def _normalize_ocr_token(token: str) -> str:
    """Normalize common OCR confusions inside uppercase alphanumeric IDs."""
    return re.sub(r"[\s\-]+", "", token.strip()).upper()


def _ft_confusion_variants(raw_token: str) -> list[str]:
    norm = _normalize_ocr_token(raw_token)
    variants = [norm]
    if norm.startswith("FT") and len(norm) >= 10:
        # First 5 chars after FT are almost always digits (YYDDD year+day-of-year).
        chars = list(norm)
        for idx in range(2, min(7, len(chars))):
            if chars[idx] == "O":
                chars[idx] = "0"
            elif chars[idx] in {"I", "L"}:
                chars[idx] = "1"
        fixed = "".join(chars)
        if fixed != norm:
            variants.append(fixed)
    return variants


def _is_plausible_telebirr_id(candidate: str) -> bool:
    if len(candidate) != 10:
        return False
    if candidate in _OCR_BLACKLIST:
        return False
    if candidate.startswith("FT") and len(candidate) >= 10 and candidate[2:6].isdigit():
        return False
    if candidate.startswith(("2519", "09", "2025", "2026", "2027")):
        return False
    has_alpha = any("A" <= ch <= "Z" for ch in candidate)
    has_digit = any("0" <= ch <= "9" for ch in candidate)
    return has_alpha and has_digit


def extract_ocr_candidates(text: str, registry: ConnectorRegistry) -> list[IDCandidate]:
    """Extract URL and uppercase alphanumeric ID candidates from OCR text."""
    if not text or not text.strip():
        return []

    candidates: list[IDCandidate] = []
    seen: set[tuple[str, str]] = set()
    hint = _detect_provider_hint(text)

    def _add(
        provider_id: str,
        reference: str,
        *,
        extra: dict[str, str] | None = None,
        is_url: bool = False,
        raw_match: str = "",
        label: str | None = None,
    ) -> None:
        key = (provider_id, reference)
        if key in seen:
            return
        seen.add(key)
        candidates.append(
            IDCandidate(
                provider_id=provider_id,
                reference=reference,
                extra=extra or {},
                source="OCR_URL" if is_url else "OCR",
                raw_match=raw_match or reference,
                is_url=is_url,
                label=label,
            )
        )

    # 1. URLs inside OCR text
    for url_m in re.finditer(r"https?://[^\s<>\"')]+", text, flags=re.IGNORECASE):
        url = url_m.group(0).rstrip(".,;:)")
        detected = registry.auto_detect(url)
        if detected is not None:
            conn, ref, extra = detected
            if conn.has_receipt_url(url):
                _add(conn.provider_id, ref, extra=extra, is_url=True, raw_match=url, label="ocr:url")

    # 2. Labeled IDs (highest OCR precision; tolerates spaces between label & value or inside token)
    for m in re.finditer(
        rf"({_LABEL_PATTERN})\s*[:#\-]?\s*([A-Z0-9][A-Z0-9 \-]{{7,20}}[A-Z0-9])",
        text,
        flags=re.IGNORECASE,
    ):
        label_txt = re.sub(r"\s+", " ", m.group(1)).strip()
        raw_val = m.group(2).strip()
        # Take the first plausible token chunk (avoid swallowing trailing words like "Remark")
        first_line = raw_val.splitlines()[0].strip()
        parts = first_line.split()
        val_chunks = [parts[0]] if parts else []
        if len(parts) >= 2 and len(parts[0]) <= 8 and re.fullmatch(r"[A-Za-z0-9]{2,10}", parts[1]):
            val_chunks.append(parts[0] + parts[1])

        for chunk in val_chunks:
            upper_chunk = _normalize_ocr_token(chunk)
            if not re.fullmatch(r"[A-Z0-9]{8,18}", upper_chunk):
                continue
            for ft_var in _ft_confusion_variants(upper_chunk):
                if re.fullmatch(r"FT[A-Z0-9]{8,14}", ft_var) and any(ch.isdigit() for ch in ft_var[2:]):
                    provider = hint if hint in {"cbe", "dashen", "amhara"} else "cbe"
                    _add(provider, ft_var, raw_match=chunk, label=f"label:{label_txt}")
                    break
            else:
                if _is_plausible_telebirr_id(upper_chunk) and hint in {None, "telebirr"}:
                    _add("telebirr", upper_chunk, raw_match=chunk, label=f"label:{label_txt}")

    # 3. Unlabeled uppercase-and-digit fallback (strict patterns only)
    for m in re.finditer(r"\b(FT[A-Z0-9]{8,14})\b", text.upper()):
        tok = m.group(1)
        if any(ch.isdigit() for ch in tok[2:]):
            provider = hint if hint in {"cbe", "dashen", "amhara"} else "cbe"
            _add(provider, tok, raw_match=tok, label="regex:ft")

    if hint in {None, "telebirr"}:
        for m in re.finditer(r"\b([A-Z0-9]{10})\b", text.upper()):
            tok = m.group(1)
            if _is_plausible_telebirr_id(tok):
                _add("telebirr", tok, raw_match=tok, label="regex:10char")

    # Sort so URLs > labeled > regex, and hint-matching provider wins ties.
    def _rank(cand: IDCandidate) -> tuple[int, int, int]:
        src_rank = 0 if cand.is_url else 1
        lbl_rank = 0 if (cand.label and cand.label.startswith("label:")) else 1
        hint_rank = 0 if (hint is not None and cand.provider_id == hint) else 1
        return (src_rank, hint_rank, lbl_rank)

    candidates.sort(key=_rank)
    return candidates


def _decide(
    candidates: list[IDCandidate],
    registry: ConnectorRegistry,
    qr_texts: list[str],
    ocr_text: str,
) -> tuple[IDCandidate | None, str, str]:
    # 1. Prefer QR URL, then OCR URL (works for ALL link_only and link_or_id banks!)
    for src in ("QR_URL", "OCR_URL"):
        for cand in candidates:
            if cand.source == src:
                return cand, "verify", f"Found full receipt link via {cand.source} ({cand.provider_id})."

    # 2. QR or OCR ID for link_or_id providers (e.g. Telebirr, Dashen, M-Pesa, Amhara, Siinqee, ZamZam)
    for src in ("QR", "OCR"):
        for cand in candidates:
            if cand.source != src:
                continue
            conn = registry.get(cand.provider_id)
            if conn is not None and conn.input_mode != "link_only":
                return cand, "verify", f"Found {cand.provider_id} ID via {src}."

    # 3. Bare ID for a link_only provider (e.g. CBE FT reference without share link)
    for cand in candidates:
        conn = registry.get(cand.provider_id)
        if conn is not None and conn.input_mode == "link_only" and not cand.is_url:
            return (
                cand,
                "need_link",
                f"Only a bare {cand.provider_id.upper()} reference ({cand.reference}) was found; "
                "provider requires the full receipt link.",
            )

    if qr_texts and not candidates:
        return None, "unreadable", f"Decoded QR text ({qr_texts[0][:80]}) did not match any supported bank."
    if ocr_text.strip():
        return None, "unreadable", "OCR read text, but no valid Telebirr/CBE/bank receipt ID or link matched."
    return None, "unreadable", "Neither QR code nor readable text was found in the image."


def analyze_receipt_image(
    image_bytes: bytes,
    registry: ConnectorRegistry,
    *,
    source_kind: str = "photo",
    selected_photo_info: str | None = None,
    debug: bool = False,
) -> ImageAnalysisResult:
    """Run the full in-memory QR + OCR pipeline on raw image bytes (never writes to disk)."""
    res = ImageAnalysisResult(
        source_kind=source_kind,
        byte_size=len(image_bytes),
        selected_photo_info=selected_photo_info,
    )
    res.tesseract_info = probe_tesseract()
    res.ocr_fallback_available = _pkg_version("rapidocr-onnxruntime") is not None
    if not res.ocr_fallback_available:
        try:
            import rapidocr_onnxruntime  # noqa: F401

            res.ocr_fallback_available = True
        except Exception:
            res.ocr_fallback_available = False

    if not image_bytes:
        res.decision = "unreadable"
        res.reason = "Empty image bytes."
        return res

    try:
        pil_img = Image.open(io.BytesIO(image_bytes))
        res.image_format = pil_img.format or "UNKNOWN"
        pil_img = ImageOps.exif_transpose(pil_img)
        rgb = np.array(pil_img.convert("RGB"))
        res.height, res.width = rgb.shape[:2]
        bgr = cv2.cvtColor(rgb, cv2.COLOR_RGB2BGR)
        gray = cv2.cvtColor(rgb, cv2.COLOR_RGB2GRAY)
    except Exception as exc:
        res.decision = "unreadable"
        res.reason = f"Could not decode image: {type(exc).__name__}"
        return res

    # Step A: Multi-pass QR detection (zxing-cpp first, then OpenCV, with >=40px quiet zone)
    qr_passes, qr_texts = _decode_qr_passes(bgr, gray, registry, debug=debug)
    res.qr_passes = qr_passes
    res.qr_texts = qr_texts

    qr_candidates: list[IDCandidate] = []
    for raw_qr in qr_texts:
        cand = parse_qr_payload(raw_qr, registry)
        if cand is not None:
            qr_candidates.append(cand)
    res.candidates.extend(qr_candidates)

    has_verifiable_qr = any(
        c.is_url or (registry.get(c.provider_id) is not None and registry.get(c.provider_id).input_mode != "link_only")
        for c in qr_candidates
    )

    # Step B: OCR (skip only in normal mode when a verifiable QR already succeeded)
    if not has_verifiable_qr or debug:
        upscaled_gray, adaptive = _preprocess_for_ocr(gray)
        psm6, psm11 = _run_tesseract(res.tesseract_info, adaptive, upscaled_gray)
        res.tesseract_psm6_text = psm6
        res.tesseract_psm11_text = psm11
        tess_merged = "\n\n".join(part for part in (psm6, psm11) if part)
        tess_candidates = extract_ocr_candidates(tess_merged, registry)
        res.candidates.extend(tess_candidates)

        # Fallback to RapidOCR (lightweight ONNX) if Tesseract is missing or found no usable ID.
        if (not tess_candidates or not res.tesseract_info.available) and res.ocr_fallback_available:
            res.ocr_fallback_ran = True
            res.ocr_fallback_engine = "rapidocr-onnxruntime"
            try:
                rapid_text = _run_rapidocr(bgr)
                res.ocr_fallback_text = rapid_text
                rapid_cands = extract_ocr_candidates(rapid_text, registry)
                existing_keys = {(c.provider_id, c.reference, c.source) for c in res.candidates}
                for rc in rapid_cands:
                    if (rc.provider_id, rc.reference, rc.source) not in existing_keys:
                        res.candidates.append(rc)
                        existing_keys.add((rc.provider_id, rc.reference, rc.source))
            except Exception as exc:
                logger.warning("RapidOCR failed: %s", exc)
                res.ocr_fallback_text = f"[RapidOCR error: {type(exc).__name__}: {exc}]"

        merged_parts = [p for p in (psm6, psm11, res.ocr_fallback_text) if p and not p.startswith("[RapidOCR error:")]
        res.combined_ocr_text = "\n\n".join(merged_parts)

    chosen, decision, reason = _decide(res.candidates, registry, res.qr_texts, res.combined_ocr_text)
    res.chosen = chosen
    res.decision = decision
    res.reason = reason
    return res


def format_debug_trace(analysis: ImageAnalysisResult) -> list[str]:
    """Format an admin-only step-by-step /debugimage trace split into <=3900-char HTML messages."""
    lines: list[str] = [
        "🔬 <b>/debugimage Trace</b>",
        f"• Source: <code>{html.escape(analysis.source_kind)}</code>",
        f"• Image: <code>{analysis.width}x{analysis.height}</code>, format=<code>{html.escape(analysis.image_format or '?')}</code>, size=<code>{analysis.byte_size} B</code>",
    ]
    if analysis.selected_photo_info:
        lines.append(f"• PhotoSize: <code>{html.escape(analysis.selected_photo_info)}</code>")

    lines.append("")
    lines.append("<b>QR passes (zxing-cpp → OpenCV, +40px quiet zone):</b>")
    if not analysis.qr_passes:
        lines.append("  (none)")
    for p in analysis.qr_passes:
        preview = " | ".join(html.escape(t[:160]) for t in p.texts) if p.texts else "—"
        lines.append(f"  • <code>{html.escape(p.pass_name)}</code> [{p.engine}]: {p.count} → {preview}")

    ti = analysis.tesseract_info
    lines.append("")
    if ti.available:
        langs_txt = ", ".join(ti.languages) if ti.languages else "none"
        lines.append(f"<b>Tesseract:</b> ✅ <code>{html.escape(ti.version or '?')}</code>")
        lines.append(f"  • Path: <code>{html.escape(ti.binary or '?')}</code>")
        lines.append(f"  • Langs: <code>{html.escape(langs_txt)}</code>")
    else:
        lines.append(f"<b>Tesseract:</b> ❌ missing ({html.escape(ti.error or 'not found')})")

    lines.append(
        f"<b>RapidOCR fallback:</b> available={analysis.ocr_fallback_available}, ran={analysis.ocr_fallback_ran}"
    )

    lines.append("")
    lines.append("<b>Raw OCR (Tesseract --psm 6):</b>")
    lines.append(f"<pre>{html.escape((analysis.tesseract_psm6_text or '(empty)')[:1200])}</pre>")
    lines.append("<b>Raw OCR (Tesseract --psm 11):</b>")
    lines.append(f"<pre>{html.escape((analysis.tesseract_psm11_text or '(empty)')[:1200])}</pre>")
    if analysis.ocr_fallback_ran:
        lines.append(f"<b>Raw OCR ({html.escape(analysis.ocr_fallback_engine or 'fallback')}):</b>")
        lines.append(f"<pre>{html.escape((analysis.ocr_fallback_text or '(empty)')[:1500])}</pre>")

    lines.append("")
    lines.append("<b>IDs / URLs found:</b>")
    if not analysis.candidates:
        lines.append("  (none)")
    for c in analysis.candidates:
        lines.append(
            f"  • <code>{html.escape(c.reference)}</code> provider=<b>{html.escape(c.provider_id)}</b> "
            f"src={c.source} url={c.is_url} ({html.escape(c.label or '')})"
        )

    lines.append("")
    if analysis.chosen is not None:
        lines.append(
            f"<b>Chosen:</b> <code>{html.escape(analysis.chosen.reference)}</code> "
            f"(provider=<b>{html.escape(analysis.chosen.provider_id)}</b>, src={analysis.chosen.source})"
        )
    else:
        lines.append("<b>Chosen:</b> (none)")
    lines.append(f"<b>Decision:</b> <code>{analysis.decision}</code>")
    lines.append(f"<b>Reason:</b> {html.escape(analysis.reason)}")

    # Split safely into Telegram-sized messages (<=3900 chars)
    chunks: list[str] = []
    cur = ""
    for line in lines:
        add = (line if not cur else "\n" + line)
        if len(cur) + len(add) > 3900 and cur:
            chunks.append(cur)
            cur = line
        else:
            cur += add
    if cur:
        chunks.append(cur)
    return chunks


def get_display_source(cand: IDCandidate) -> str:
    return "QR" if cand.source.startswith("QR") else "OCR"


def get_provider_display_label(cand: IDCandidate, registry: ConnectorRegistry, lang: str) -> str:
    conn = registry.get(cand.provider_id)
    if conn is None:
        return cand.provider_id.upper()
    return conn.get_display_name(lang)


def get_connector(cand: IDCandidate, registry: ConnectorRegistry) -> ReceiptConnector | None:
    return registry.get(cand.provider_id)
