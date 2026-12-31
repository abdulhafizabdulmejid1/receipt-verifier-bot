from __future__ import annotations

import io

from PIL import Image
import zxingcpp

from connectors.registry import build_default_registry
from services.receipt_image import extract_reference_from_image


def _make_qr_png(text: str) -> bytes:
    barcode = zxingcpp.create_barcode(text, zxingcpp.BarcodeFormat.QRCode)
    arr = zxingcpp.write_barcode_to_image(barcode, scale=6)
    img = Image.fromarray(arr)
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def test_extract_cbe_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://mbreciept.cbe.com.et/FT26350FQCGM")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "cbe"
    assert out.reference == "FT26350FQCGM"


def test_extract_telebirr_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "telebirr"
    assert out.reference == "DLQ86J2P4M"


def test_extract_boa_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://cs.bankofabyssinia.com/slip/?trx=FT26000ABCDE")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "boa"
    assert out.reference == "FT26000ABCDE"


def test_blank_image_returns_none():
    reg = build_default_registry()
    img = Image.new("RGB", (300, 300), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert extract_reference_from_image(buf.getvalue(), reg) is None
