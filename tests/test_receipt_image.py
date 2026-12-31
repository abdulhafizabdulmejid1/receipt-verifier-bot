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


def test_extract_mpesa_url_from_qr_screenshot():
    reg = build_default_registry()
    png = _make_qr_png("https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=MP26300ABC")
    out = extract_reference_from_image(png, reg)
    assert out is not None
    assert out.source == "qr"
    assert out.connector is not None
    assert out.connector.provider_id == "mpesa"
    assert out.reference == "MP26300ABC"


def test_blank_image_returns_none():
    reg = build_default_registry()
    img = Image.new("RGB", (300, 300), "white")
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    assert extract_reference_from_image(buf.getvalue(), reg) is None


def test_parse_telebirr_emvco_qr_and_boa_aes_qr():
    import base64
    from cryptography.hazmat.primitives import hashes, padding
    from cryptography.hazmat.primitives.ciphers import Cipher, algorithms, modes
    from cryptography.hazmat.primitives.kdf.pbkdf2 import PBKDF2HMAC
    from services.receipt_image import crc16_ccitt_false, parse_boa_qr, parse_telebirr_qr

    # Build valid Telebirr EMVCo TLV + CRC-16 payload
    ref_bytes = b"DLQ86J2P4M"
    inner_hex = (bytes([0x00, len(ref_bytes)]) + ref_bytes).hex()
    body = f"81{len(inner_hex):02d}{inner_hex}6304"
    full_hex = f"{body}{crc16_ccitt_false(body):04X}"
    b64_qr = base64.b64encode(full_hex.encode("ascii")).decode("ascii")
    assert parse_telebirr_qr(b64_qr) == "DLQ86J2P4M"
    # Corrupted CRC must be rejected
    bad_hex = f"{body}0000"
    assert parse_telebirr_qr(base64.b64encode(bad_hex.encode("ascii")).decode("ascii")) is None

    # Build valid BoA AES-256-CBC QR payload
    kdf = PBKDF2HMAC(algorithm=hashes.SHA1(), length=32, salt=b"salt", iterations=10_000)
    key = kdf.derive(b"ELqVy2g4pGWLUIKSa+1ijwpPy6eDxBFBLBPrJ24v/IA=")
    plaintext = b"111112345,Sender,500,FT26300QR123,2026-12-30,999954321,Receiver"
    padder = padding.PKCS7(128).padder()
    padded = padder.update(plaintext) + padder.finalize()
    enc = Cipher(algorithms.AES(key), modes.CBC(b"1234567890123456")).encryptor()
    boa_b64 = base64.b64encode(enc.update(padded) + enc.finalize()).decode("ascii")
    parsed_boa = parse_boa_qr(boa_b64)
    assert parsed_boa == ("FT26300QR123", {"account_last5": "54321", "alt_account_last5": "12345"})
