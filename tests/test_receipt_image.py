from __future__ import annotations

import base64
import io
import shutil
from pathlib import Path

from PIL import Image
import pytest
import zxingcpp

from connectors.registry import build_default_registry
from services.receipt_image import (
    crc16_ccitt_false,
    detect_provider_from_text,
    extract_reference_from_image,
    extract_reference_from_ocr_text,
    parse_telebirr_qr,
)

FIXTURES = Path(__file__).parent / "fixtures"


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


def test_extract_cbe_url_and_query_variant_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://mbreciept.cbe.com.et/AbCdEf123456")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "cbe"
    assert out.reference == "AbCdEf123456"

    png_q = _make_qr_png("https://mbreciept.cbe.com.et/?id=ZyXwVu987654")
    out_q = extract_reference_from_image(png_q, reg)
    assert out_q is not None
    assert out_q.source == "qr"
    assert out_q.connector is not None
    assert out_q.connector.provider_id == "cbe"
    assert out_q.reference == "ZyXwVu987654"


def test_fixture_telebirr_screenshot_with_qr():
    reg = build_default_registry()
    img_bytes = (FIXTURES / "telebirr_screenshot_qr.png").read_bytes()
    out = extract_reference_from_image(img_bytes, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "telebirr"
    assert out.reference == "DLQ86J2P4M"


def test_fixture_cbe_screenshot_ocr_and_text_extraction(monkeypatch):
    reg = build_default_registry()
    img_bytes = (FIXTURES / "cbe_screenshot.png").read_bytes()

    if shutil.which("tesseract"):
        out = extract_reference_from_image(img_bytes, reg)
    else:
        # On hosts without Tesseract installed, verify the full image -> OCR pipeline
        # using representative text read from cbe_screenshot.png.
        monkeypatch.setattr(
            "services.receipt_image.extract_ocr_text_local",
            lambda _b: (
                "Commercial Bank of Ethiopia\n"
                "Payment / Transaction Information\n"
                "Reference No. (VAT Invoice No): FT26350FQCGM\n"
                "Transferred Amount: 999.00 ETB\n"
            ),
        )
        out = extract_reference_from_image(img_bytes, reg)

    assert out is not None
    assert out.source == "ocr"
    assert out.connector is not None
    assert out.connector.provider_id == "cbe"
    assert out.reference == "FT26350FQCGM"


def test_fixture_blurry_receipt_is_refused_politely(monkeypatch):
    reg = build_default_registry()
    img_bytes = (FIXTURES / "blurry_receipt.png").read_bytes()
    # Even if OCR returned garbage, blurry images must be refused without guessing.
    monkeypatch.setattr(
        "services.receipt_image.extract_ocr_text_local",
        lambda _b: "unreadable blur noise text",
    )
    assert extract_reference_from_image(img_bytes, reg) is None


def test_ocr_provider_detection_and_mistake_tolerance():
    reg = build_default_registry()

    assert detect_provider_from_text("ethio telecom | telebirr receipt") == "telebirr"
    assert detect_provider_from_text("Commercial Bank of Ethiopia") == "cbe"
    assert detect_provider_from_text("Paid via CBE Mobile") == "cbe"

    # Common OCR mistakes: spaces inside ID and O->0 / I->1 in CBE date segment [2:7]
    cbe_ocr = (
        "Commercial Bank of Ethiopia\n"
        "VAT Receipt No: FT 2635O FQCGM\n"
    )
    hit_cbe = extract_reference_from_ocr_text(cbe_ocr, reg)
    assert hit_cbe is not None
    assert hit_cbe[0].provider_id == "cbe"
    assert hit_cbe[1] == "FT26350FQCGM"

    # Telebirr spaced ID with label
    tb_ocr = (
        "ethio telecom\n"
        "Invoice No: DLQ86 J2P4M\n"
    )
    hit_tb = extract_reference_from_ocr_text(tb_ocr, reg)
    assert hit_tb is not None
    assert hit_tb[0].provider_id == "telebirr"
    assert hit_tb[1] == "DLQ86J2P4M"

    # Preserve genuine 'I' and 'O' letters in Telebirr IDs (e.g. DLD4IOIHZC)
    tb_io = "telebirr\nTransaction Number: DLD4IOIHZC\n"
    hit_io = extract_reference_from_ocr_text(tb_io, reg)
    assert hit_io is not None
    assert hit_io[0].provider_id == "telebirr"
    assert hit_io[1] == "DLD4IOIHZC"

    # Never guess from unrelated noise
    assert extract_reference_from_ocr_text("Hello world thank you 2026", reg) is None


def test_blank_image_returns_none():
    reg = build_default_registry()
    img = Image.new("RGB", (300, 300), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert extract_reference_from_image(buf.getvalue(), reg) is None
