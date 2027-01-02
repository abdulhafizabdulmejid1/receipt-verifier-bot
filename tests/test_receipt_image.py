from __future__ import annotations

import base64
import json
from pathlib import Path
from types import SimpleNamespace

import pytest

from bot.handlers.admin import cmd_debugimage, msg_debugimage_photo
from bot.handlers.verify import msg_receipt_image
from bot.states import AdminFlow, VerifyFlow
from connectors.registry import build_default_registry
from services.receipt_image import (
    ImageAnalysisResult,
    QRPassResult,
    TesseractInfo,
    analyze_receipt_image,
    extract_ocr_candidates,
    format_debug_trace,
    is_image_document,
    parse_qr_payload,
    pick_largest_photo,
)

REAL_DIR = Path(__file__).parent / "fixtures" / "real"


def _real_path(name: str) -> Path:
    return REAL_DIR / name


def test_pick_largest_photo_selects_highest_resolution():
    photos = [
        SimpleNamespace(width=90, height=90, file_size=1200, file_id="small"),
        SimpleNamespace(width=640, height=1280, file_size=45000, file_id="med"),
        SimpleNamespace(width=1080, height=2400, file_size=91951, file_id="large"),
    ]
    best, info = pick_largest_photo(photos)
    assert best.file_id == "large"
    assert "1080x2400" in info
    assert "largest of 3" in info


def test_is_image_document_checks_mime_and_extension():
    assert is_image_document(SimpleNamespace(mime_type="image/jpeg", file_name="a.bin")) is True
    assert is_image_document(SimpleNamespace(mime_type="application/octet-stream", file_name="receipt.PNG")) is True
    assert is_image_document(SimpleNamespace(mime_type="application/pdf", file_name="receipt.pdf")) is False
    assert is_image_document(None) is False


def test_parse_qr_payload_variants():
    reg = build_default_registry()

    # Modern CBE v2 URL
    c1 = parse_qr_payload("https://mbreciept.cbe.com.et/v2-hfHCxOyI0gAMb64Mq3Xw", reg)
    assert c1 is not None
    assert c1.provider_id == "cbe"
    assert c1.reference == "v2-hfHCxOyI0gAMb64Mq3Xw"
    assert c1.is_url is True
    assert c1.source == "QR_URL"

    # Telebirr URL
    c2 = parse_qr_payload("https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M", reg)
    assert c2 is not None
    assert c2.provider_id == "telebirr"
    assert c2.reference == "DLQ86J2P4M"
    assert c2.is_url is True

    # Base64-wrapped Telebirr URL
    b64_url = base64.b64encode(b"https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M").decode()
    c3 = parse_qr_payload(b64_url, reg)
    assert c3 is not None
    assert c3.provider_id == "telebirr"
    assert c3.reference == "DLQ86J2P4M"
    assert c3.label == "qr:base64"

    # Base64-wrapped JSON containing Telebirr ID
    b64_json = base64.b64encode(json.dumps({"receiptNo": "DLQ86J2P4M"}).encode()).decode()
    c4 = parse_qr_payload(b64_json, reg)
    assert c4 is not None
    assert c4.provider_id == "telebirr"
    assert c4.reference == "DLQ86J2P4M"


def test_extract_ocr_candidates_cbe_to_awash_prefers_cbe():
    reg = build_default_registry()
    text = (
        "Transaction Completed Successfully!\n"
        "You have successfully transferred 976 ETB for Example Person "
        "with Awash Bank account number 0********04400 "
        "with Transaction ID: FT26340XWFGW. Remark: Other Bank Transfer.\n"
        "Commercial Bank of Ethiopia\nThe bank you can always rely on!"
    )
    cands = extract_ocr_candidates(text, reg)
    assert cands
    assert cands[0].provider_id == "cbe"
    assert cands[0].reference == "FT26340XWFGW"


def test_extract_ocr_candidates_telebirr_labeled_and_space_tolerant():
    reg = build_default_registry()
    text = "Successful\nTransaction Number: DLQ86 J2P4M\nLink your telebirr with FAYDA"
    cands = extract_ocr_candidates(text, reg)
    assert any(c.provider_id == "telebirr" and c.reference == "DLQ86J2P4M" for c in cands)


def test_format_debug_trace_includes_required_sections():
    analysis = ImageAnalysisResult(
        source_kind="photo",
        image_format="JPEG",
        width=1080,
        height=2400,
        byte_size=91951,
        selected_photo_info="1080x2400 (91951 B) — largest of 3",
        qr_passes=[QRPassResult(pass_name="original", engine="zxing-cpp", count=0, texts=[])],
        tesseract_info=TesseractInfo(available=True, binary="/usr/bin/tesseract", version="tesseract 5.3.0", languages=["amh", "eng"]),
        tesseract_psm6_text="Transaction Number: DLQ86J2P4M",
        tesseract_psm11_text="DLQ86J2P4M",
        ocr_fallback_available=True,
        ocr_fallback_ran=False,
        decision="unreadable",
        reason="Test trace",
    )
    chunks = format_debug_trace(analysis)
    joined = "\n".join(chunks)
    assert "1080x2400" in joined
    assert "largest of 3" in joined
    assert "original" in joined
    assert "zxing-cpp" in joined
    assert "tesseract 5.3.0" in joined
    assert "amh, eng" in joined
    assert "Transaction Number: DLQ86J2P4M" in joined
    assert "Decision:" in joined


def test_unreadable_garbage_bytes_refused_politely():
    reg = build_default_registry()
    res = analyze_receipt_image(b"not-a-valid-image", reg, source_kind="photo", debug=False)
    assert res.decision == "unreadable"
    assert res.chosen is None


def test_real_cbe_with_qr_screenshot():
    img_path = _real_path("cbe_with_qr.jpg")
    if not img_path.exists():
        pytest.skip("tests/fixtures/real/cbe_with_qr.jpg not provided")
    reg = build_default_registry()
    res = analyze_receipt_image(img_path.read_bytes(), reg, source_kind="file", debug=False)
    assert res.decision == "verify"
    assert res.chosen is not None
    assert res.chosen.provider_id == "cbe"
    assert res.chosen.source == "QR_URL"
    assert res.chosen.reference == "v2-hfHCxOyI0gAMb64Mq3Xw"
    assert res.chosen.is_url is True


def test_real_telebirr_no_qr_screenshot():
    img_path = _real_path("telebirr_no_qr.jpg")
    if not img_path.exists():
        pytest.skip("tests/fixtures/real/telebirr_no_qr.jpg not provided")
    reg = build_default_registry()
    res = analyze_receipt_image(img_path.read_bytes(), reg, source_kind="file", debug=False)
    assert res.decision == "verify"
    assert res.chosen is not None
    assert res.chosen.provider_id == "telebirr"
    assert res.chosen.reference == "DLQ86J2P4M"
    assert res.chosen.source == "OCR"


def test_real_telebirr_with_qr_screenshot():
    img_path = _real_path("telebirr_with_qr.jpg")
    if not img_path.exists():
        img_path = _real_path("telebirr_with_qr.png")
    if not img_path.exists():
        pytest.skip("tests/fixtures/real/telebirr_with_qr.(jpg|png) not provided yet")
    reg = build_default_registry()
    res = analyze_receipt_image(img_path.read_bytes(), reg, source_kind="file", debug=True)
    assert res.qr_texts, "Expected at least one QR payload from Telebirr QR screenshot"
    assert res.decision == "verify"
    assert res.chosen is not None
    assert res.chosen.provider_id == "telebirr"


def test_cbe_bare_ft_without_qr_requests_receipt_link():
    reg = build_default_registry()
    from services.receipt_image import _decide

    cands = extract_ocr_candidates(
        "Commercial Bank of Ethiopia\nTransaction ID: FT26340XWFGW\nTransferred 976 ETB",
        reg,
    )
    chosen, decision, reason = _decide(cands, reg, [], "Commercial Bank of Ethiopia FT26340XWFGW")
    assert decision == "need_link"
    assert chosen is not None
    assert chosen.provider_id == "cbe"
    assert chosen.reference == "FT26340XWFGW"
    assert "link" in reason.lower()


def test_handlers_registered_for_photos_and_debugimage():
    from bot.handlers import admin, verify

    assert any(h.callback is cmd_debugimage for h in admin.router.message.handlers)
    assert any(h.callback is msg_debugimage_photo for h in admin.router.message.handlers)
    assert any(h.callback is msg_receipt_image for h in verify.router.message.handlers)
    assert AdminFlow.waiting_debug_image.state.endswith("waiting_debug_image")
    assert VerifyFlow.waiting_reference.state.endswith("waiting_reference")
