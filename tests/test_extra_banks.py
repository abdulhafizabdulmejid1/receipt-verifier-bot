from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from connectors.amhara import AmharaConnector
from connectors.awash import AwashConnector
from connectors.base import VerificationStatus
from connectors.boa import BoAConnector
from connectors.bunna import BunnaConnector
from connectors.mpesa import MPesaConnector
from connectors.registry import build_default_registry
from connectors.zemen import ZemenConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_registry_discovers_all_eight_providers_and_urls():
    reg = build_default_registry()
    assert set(reg.ids()) == {"telebirr", "cbe", "boa", "mpesa", "awash", "zemen", "amhara", "bunna"}

    c1, r1, _ = reg.auto_detect("https://cs.bankofabyssinia.com/slip/?trx=FT26000ABCDE")
    assert c1.provider_id == "boa" and r1 == "FT26000ABCDE"

    c2, r2, _ = reg.auto_detect("https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=MP26000ABC")
    assert c2.provider_id == "mpesa" and r2 == "MP26000ABC"

    c3, r3, _ = reg.auto_detect("https://awashpay.awashbank.com:8225/-ABC123-99")
    assert c3.provider_id == "awash" and r3 == "-ABC123-99"

    c4, r4, _ = reg.auto_detect("https://share.zemenbank.com/ft/ZEMTOKEN99/pdf")
    assert c4.provider_id == "zemen" and r4 == "ZEMTOKEN99"

    c5, r5, _ = reg.auto_detect("https://receipt.amharabank.com.et/FT26000AMHARA")
    assert c5.provider_id == "amhara" and r5 == "FT26000AMHARA"

    c6, r6, _ = reg.auto_detect("https://online.bunnabanksc.com/receipt/#/AbCdEf1234567890==")
    assert c6.provider_id == "bunna" and r6 == "AbCdEf1234567890=="


@pytest.mark.asyncio
async def test_boa_real_invalid_fixture():
    payload = json.loads((FIXTURES / "boa_invalid.json").read_text(encoding="utf-8"))
    conn = BoAConnector(client=_client(lambda req: httpx.Response(200, json=payload)), max_retries=0)
    res = await conn.verify("FT26000TEST0")
    assert res.status == VerificationStatus.NOT_FOUND
    assert res.counts_as_provider_failure is False


@pytest.mark.asyncio
async def test_boa_unknown_body_returns_changed_page():
    payload = {"header": {"status": "success"}, "body": [{"UnknownKey": "Value"}]}
    conn = BoAConnector(client=_client(lambda req: httpx.Response(200, json=payload)), max_retries=0)
    res = await conn.verify("FT26000VALID")
    assert res.status == VerificationStatus.CHANGED_PAGE


@pytest.mark.asyncio
async def test_mpesa_real_invalid_fixture():
    payload = json.loads((FIXTURES / "mpesa_invalid.json").read_text(encoding="utf-8"))
    conn = MPesaConnector(client=_client(lambda req: httpx.Response(200, json=payload)), max_retries=0)
    res = await conn.verify("TESTREF123")
    assert res.status == VerificationStatus.NOT_FOUND
    assert res.counts_as_provider_failure is False


@pytest.mark.asyncio
async def test_awash_real_invalid_fixture():
    html = (FIXTURES / "awash_invalid.html").read_text(encoding="utf-8")
    conn = AwashConnector(client=_client(lambda req: httpx.Response(200, text=html)), max_retries=0)
    res = await conn.verify("-TEST-1")
    assert res.status == VerificationStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_awash_prepends_dash_to_avoid_nginx_403():
    seen_urls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(200, text="\nInvalid receipt id\n")

    conn = AwashConnector(client=_client(handler), max_retries=0)
    res = await conn.verify("261226130960816")
    assert res.status == VerificationStatus.NOT_FOUND
    assert seen_urls == ["https://awashpay.awashbank.com:8225/-261226130960816"]


@pytest.mark.asyncio
async def test_zemen_real_invalid_404_fixture_and_pdf_safe_fallback():
    payload = json.loads((FIXTURES / "zemen_invalid.json").read_text(encoding="utf-8"))
    conn = ZemenConnector(client=_client(lambda req: httpx.Response(404, json=payload)), max_retries=0)
    res = await conn.verify("TESTTOKEN")
    assert res.status == VerificationStatus.NOT_FOUND

    # Valid PDF not yet parsed -> CHANGED PAGE, never false VALID
    conn_pdf = ZemenConnector(
        client=_client(lambda req: httpx.Response(200, content=b"%PDF-1.4...", headers={"content-type": "application/pdf"})),
        max_retries=0,
    )
    res_pdf = await conn_pdf.verify("REALTOKEN")
    assert res_pdf.status == VerificationStatus.CHANGED_PAGE
    assert res_pdf.error_code == "pdf_parser_pending"


@pytest.mark.asyncio
async def test_amhara_real_500_is_provider_error_and_real_schema_valid():
    err_payload = json.loads((FIXTURES / "amhara_500_error.json").read_text(encoding="utf-8"))
    conn_err = AmharaConnector(client=_client(lambda req: httpx.Response(500, json=err_payload)), max_retries=0)
    res_err = await conn_err.verify("FT26000TEST0")
    assert res_err.status == VerificationStatus.PROVIDER_ERROR
    assert res_err.counts_as_provider_failure is True

    valid_payload = {
        "status": True,
        "data": {
            "transactionReference": "FT26000AMHARA",
            "amount": 750.0,
            "debitorName": "<SENDER>",
            "debitAccount": "10001111222233",
            "receiverName": "<RECEIVER>",
            "creditAccountId": "10009999888877",
            "bookingDate": "2026-12-31",
            "transactionType": "Transfer",
        },
    }
    conn_ok = AmharaConnector(client=_client(lambda req: httpx.Response(200, json=valid_payload)), max_retries=0)
    res_ok = await conn_ok.verify("FT26000AMHARA")
    assert res_ok.status == VerificationStatus.VALID
    assert res_ok.amount == pytest.approx(750.0)
    assert res_ok.sender_account == "1000****2233"
    assert res_ok.receiver_account == "1000****8877"


@pytest.mark.asyncio
async def test_bunna_real_failure_is_provider_error_and_valid_schema():
    fail_payload = json.loads((FIXTURES / "bunna_failure.json").read_text(encoding="utf-8"))
    conn_fail = BunnaConnector(client=_client(lambda req: httpx.Response(200, json=fail_payload)), max_retries=0)
    res_fail = await conn_fail.verify("INVALIDTOKEN1234")
    assert res_fail.status == VerificationStatus.PROVIDER_ERROR

    valid_payload = {
        "status": "SUCCESS",
        "transaction": {
            "referenceNo": "FT26000BUNNA",
            "amount": "1,200.00",
            "payer": "<SENDER>",
            "payerAccount": "10001111222233",
            "receiver": "<RECEIVER>",
            "receiverAccount": "10009999888877",
            "dateTime": "2026-12-31",
        },
    }
    conn_ok = BunnaConnector(client=_client(lambda req: httpx.Response(200, json=valid_payload)), max_retries=0)
    res_ok = await conn_ok.verify("VALIDTOKEN123456")
    assert res_ok.status == VerificationStatus.VALID
    assert res_ok.amount == pytest.approx(1200.0)
    assert res_ok.receiver_account == "1000****8877"
