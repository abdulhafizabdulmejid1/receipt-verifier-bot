from __future__ import annotations

import base64
import io

from PIL import Image
import zxingcpp

from connectors.registry import build_default_registry
from services.receipt_image import crc16_ccitt_false, extract_reference_from_image, parse_telebirr_qr


def _make_qr_png(text: str) -> bytes:
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    arr = zxingcpp.write_barcode_to_image(barcode, scale=6)
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_extract_telebirr_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "telebirr"
    assert out.reference == "DLQ86J2P4M"


def test_extract_telebirr_emvco_qr_from_screenshot_and_reject_bad_crc():
    ref_bytes = b"DLQ86J2P4M"
    inner_hex = (bytes([0x00, len(ref_bytes)]) + ref_bytes).hex()
    body = f"81{len(inner_hex):02d}{inner_hex}6304"
    full_hex = f"{body}{crc16_ccitt_false(body):04X}"
    b64_qr = base64.b64encode(full_hex.encode("ascii")).decode("ascii")

    assert parse_telebirr_qr(b64_qr) == "DLQ86J2P4M"

    # End-to-end from PNG QR image
    reg = build_default_registry()
    png = _make_qr_png(b64_qr)
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector.provider_id == "telebirr"
    assert out.reference == "DLQ86J2P4M"

    # Corrupted CRC must be rejected
    bad_hex = f"{body}0000"
    assert parse_telebirr_qr(base64.b64encode(bad_hex.encode("ascii")).decode("ascii")) is None


def test_extract_cbe_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://mbreciept.cbe.com.et/AbCdEf123456")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "cbe"
    assert out.reference == "AbCdEf123456"


def test_blank_image_returns_none():
    reg = build_default_registry()
    img = Image.new("RGB", (300, 300), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert extract_reference_from_image(buf.getvalue(), reg) is None
