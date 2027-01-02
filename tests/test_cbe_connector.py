from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from connectors.base import VerificationStatus
from connectors.cbe import CBEConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _make_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_cbe_valid_real_schema_fixture():
    """Tests redacted fixture using the exact schema from mbreciept.cbe.com.et/_nuxt/LoI3fl8i.js."""
    payload = json.loads((FIXTURES / "cbe_valid.json").read_text(encoding="utf-8"))

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM"
        return httpx.Response(200, json=payload)

    conn = CBEConnector(client=_make_client(handler), max_retries=0)
    res = await conn.verify("FT26350FQCGM")

    assert res.status == VerificationStatus.VALID
    assert res.provider == "cbe"
    assert res.reference == "FT26350FQCGM"
    assert res.amount == pytest.approx(999.0)
    assert res.currency == "ETB"
    assert res.sender_name == "<PAYER_NAME>"
    assert res.sender_account == "1****1234"
    assert res.receiver_name == "<RECEIVER_NAME>"
    assert res.receiver_account == "1****5678"
    assert res.transaction_date == "2026-12-16 14:22:00"
    assert res.response_time_ms is not None


@pytest.mark.asyncio
async def test_cbe_real_502_is_provider_error_never_not_found():
    """Fix 2: Real HTTP 502 captured from FT26350FQCGM MUST return PROVIDER ERROR, never NOT FOUND."""
    payload = json.loads((FIXTURES / "cbe_502_error.json").read_text(encoding="utf-8"))
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        return httpx.Response(502, json=payload)

    conn = CBEConnector(
        client=_make_client(handler),
        max_retries=1,
        retry_backoff_seconds=0.0,
    )
    res = await conn.verify("FT26350FQCGM")
    assert res.status == VerificationStatus.PROVIDER_ERROR
    assert res.error_code == "cbe_not_returned"
    assert res.counts_as_provider_failure is False
    assert res.suggest_receipt_link is True
    assert attempts == 1  # CBE's structured 502 should not retry or falsely mark CBE DOWN

    # Already using a v2-... QR/app link -> do NOT tell the seller to ask for the link again.
    res_v2 = await conn.verify("v2-hfHCxOyI0gAMb64Mq3Xw")
    assert res_v2.status == VerificationStatus.PROVIDER_ERROR
    assert res_v2.error_code == "cbe_not_returned"
    assert res_v2.suggest_receipt_link is False
    from bot.formatters import format_result
    from connectors.registry import build_default_registry

    rendered_am = format_result("am", res_v2, build_default_registry())
    assert "ከየኢትዮጵያ" not in rendered_am
    assert "ከ<b>ኢትዮጵያ" in rendered_am
    assert "እንዲልክልዎት" not in rendered_am
    assert "ጊዜው ያለፈበት" in rendered_am


@pytest.mark.asyncio
async def test_cbe_explicit_404_is_not_found():
    payload = json.loads((FIXTURES / "cbe_invalid.json").read_text(encoding="utf-8"))
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(404, json=payload)),
        max_retries=1,
    )
    res = await conn.verify("FT26000ZZZZZ")
    assert res.status == VerificationStatus.NOT_FOUND
    assert res.error_code == "http_404"
    assert res.counts_as_provider_failure is False


@pytest.mark.asyncio
async def test_cbe_empty_body_returns_changed_page_never_not_found():
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, text="   ")),
        max_retries=0,
    )
    res = await conn.verify("FT26350FQCGM")
    assert res.status == VerificationStatus.CHANGED_PAGE
    assert res.error_code == "empty_body"


@pytest.mark.asyncio
async def test_cbe_changed_json_fixture():
    payload = json.loads((FIXTURES / "cbe_changed.json").read_text(encoding="utf-8"))
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, json=payload)),
        max_retries=0,
    )
    res = await conn.verify("AbCdEf123456")
    assert res.status == VerificationStatus.CHANGED_PAGE


@pytest.mark.asyncio
async def test_cbe_merchant_fallback_and_failed_third_party_status():
    merchant_ok = {
        "payment": {
            "payer": "Sender",
            "payerAccount": "1****0001",
            "receiver": None,
            "receiverAccount": None,
            "merchant": {"merchantName": "Addis Coffee", "merchantShortCode": "9988"},
            "amount": "250.00 ETB",
            "dateTime": "2026-12-16 10:00:00",
            "referenceNo": "FT26350MERCH",
            "thirdPartyStatus": "SUCCESS",
        }
    }
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, json=merchant_ok)),
        max_retries=0,
    )
    res = await conn.verify("FT26350MERCH")
    assert res.status == VerificationStatus.VALID
    assert res.receiver_name == "Addis Coffee"
    assert res.amount == pytest.approx(250.0)

    failed_tx = {
        "payment": {
            "payer": "Sender",
            "payerAccount": "1****0001",
            "receiver": "Receiver",
            "receiverAccount": "1****0002",
            "amount": "250.00 ETB",
            "referenceNo": "FT26350FAIL1",
            "thirdPartyStatus": "FAILED",
        }
    }
    conn_fail = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, json=failed_tx)),
        max_retries=0,
    )
    res_fail = await conn_fail.verify("FT26350FAIL1")
    assert res_fail.status == VerificationStatus.NOT_FOUND
    assert res_fail.error_code == "tx_failed"


def test_cbe_never_asks_seller_for_account_digits():
    """Fix 1: Never ask the seller for customer account digits they cannot know."""
    conn = CBEConnector()
    assert conn.extra_field is None
    assert conn.needs_extra_field("FT26350FQCGM") is False
    assert conn.needs_extra_field("AbCdEf123456") is False

    # Full receipt links still parse reference & any embedded suffix automatically
    ref, extra = conn.extract_reference("https://mbreciept.cbe.com.et/FT26350FQCGM")
    assert ref == "FT26350FQCGM"
    assert extra == {}

    ref2, extra2 = conn.extract_reference("https://apps.cbe.com.et:100/?id=FT26350FQCGM12345678")
    assert ref2 == "FT26350FQCGM"
    assert extra2 == {"account_last8": "12345678"}

    ref3, extra3 = conn.extract_reference("https://mbreciept.cbe.com.et/api/receipt/FT26350FQCGM")
    assert ref3 == "FT26350FQCGM"
    assert extra3 == {}

    sms = "Dear Customer, your transfer was completed. Ref: FT26350FQCGM. Thank you for banking with CBE."
    assert conn.matches_input(sms) is True
    assert conn.extract_reference(sms) == ("FT26350FQCGM", {})

    # ?id= variant on mbreciept.cbe.com.et
    q1, qe1 = conn.extract_reference("https://mbreciept.cbe.com.et/?id=AbCdEf123456")
    assert q1 == "AbCdEf123456"
    assert qe1 == {}
    q2, qe2 = conn.extract_reference("https://mbreciept.cbe.com.et/receipt?foo=1&id=AbCdEf123456")
    assert q2 == "AbCdEf123456"
    assert qe2 == {}
    assert conn.matches_input("https://mbreciept.cbe.com.et/?id=AbCdEf123456") is True


@pytest.mark.asyncio
async def test_cbe_missing_date_returns_changed_page():
    payload = {
        "payment": {
            "payer": "Sender",
            "payerAccount": "1****0001",
            "receiver": "Receiver",
            "receiverAccount": "1****0002",
            "amount": "999.00 ETB",
            "dateTime": "",
            "referenceNo": "FT26350NODATE",
            "status": "COMPLETED",
        }
    }
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, json=payload)),
        max_retries=0,
    )
    res = await conn.verify("FT26350NODATE")
    assert res.status == VerificationStatus.CHANGED_PAGE


@pytest.mark.asyncio
async def test_cbe_zero_amount_returns_changed_page():
    payload = {
        "payment": {
            "payer": "Sender",
            "payerAccount": "1****0001",
            "receiver": "Receiver",
            "receiverAccount": "1****0002",
            "amount": "0.00 ETB",
            "dateTime": "2026-12-16 10:00:00",
            "referenceNo": "FT26350ZERO1",
            "status": "COMPLETED",
        }
    }
    conn = CBEConnector(
        client=_make_client(lambda req: httpx.Response(200, json=payload)),
        max_retries=0,
    )
    res = await conn.verify("FT26350ZERO1")
    assert res.status == VerificationStatus.CHANGED_PAGE
