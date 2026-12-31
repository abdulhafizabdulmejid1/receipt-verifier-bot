from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from connectors.amhara import AmharaConnector
from connectors.base import VerificationStatus
from connectors.dashen import DashenConnector
from connectors.mpesa import MPesaConnector
from connectors.registry import build_default_registry
from connectors.siinqee import SiinqeeConnector
from connectors.zamzam import ZamZamConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_registry_discovers_all_7_reference_friendly_providers():
    reg = build_default_registry()
    assert set(reg.ids()) == {
        "telebirr",
        "cbe",
        "dashen",
        "mpesa",
        "amhara",
        "siinqee",
        "zamzam",
    }

    assert reg.auto_detect("https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=MP26000ABC")[0].provider_id == "mpesa"
    assert reg.auto_detect("https://receipt.amharabank.com.et/?trx=FT26250AB1CD")[0].provider_id == "amhara"
    assert reg.auto_detect("https://receipts.dashenbanksc.com/receipt/B22WDTI00SAMPLE1")[0].provider_id == "dashen"
    assert reg.auto_detect("https://receipts.siinqeebank.com:871/generate/12B004k262950001")[0].provider_id == "siinqee"
    assert reg.auto_detect("https://receipt.zamzambank.com.et/receipt/12345678")[0].provider_id == "zamzam"


@pytest.mark.asyncio
async def test_mpesa_invalid_and_pdf_text_parser():
    payload = json.loads((FIXTURES / "mpesa_invalid.json").read_text(encoding="utf-8"))
    conn = MPesaConnector(client=_client(lambda req: httpx.Response(200, json=payload)), max_retries=0)
    assert (await conn.verify("TESTREF123")).status == VerificationStatus.NOT_FOUND

    sample_text = (
        "RECEIPT NO  PAYMENT DATE  SETTLED AMOUNT\n"
        "MP26300OK1  2026-12-30 14:20:00  850.00\n"
        "PAYER NAME: Sender One  PAYER PHONE NUMBER: 251711223344\n"
        "RECEIVER NAME: Shop Two  RECEIVER NUMBER: 251722334455\n"
        "TRANSACTION ID: MP26300OK1  TOTAL: 850.00\n"
    )
    res = conn.parse_pdf_text("MP26300OK1", sample_text)
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(850.0)
    assert res.sender_account == "2517****3344"
    assert res.receiver_account == "2517****4455"


@pytest.mark.asyncio
async def test_amhara_real_schema_and_status_mat():
    err_payload = json.loads((FIXTURES / "amhara_500_error.json").read_text(encoding="utf-8"))
    conn_err = AmharaConnector(client=_client(lambda req: httpx.Response(500, json=err_payload)), max_retries=0)
    assert (await conn_err.verify("FT26250AB1CD")).status == VerificationStatus.PROVIDER_ERROR

    conn_nf = AmharaConnector(
        client=_client(lambda req: httpx.Response(400, json={"status": False, "message": "Invalid input."})),
        max_retries=0,
    )
    assert (await conn_nf.verify("FT26250AB1CD")).status == VerificationStatus.NOT_FOUND

    ok_payload = {
        "status": True,
        "data": {
            "transactionReference": "FT26250AB1CD",
            "amount": "1250.00",
            "currencyId": "ETB",
            "bookingDate": "20260907",
            "dateTime": "2609060908",
            "transactionDesc": "IPS Outgoing Txn",
            "status": "MAT",
            "debitAccount": "1000000000001",
            "debitorName": "TEST PAYER",
            "creditAccountId": "ETB0000000000000",
            "creditorName": "A2A Transfer - ETH Outgoing",
            "receiverName": "TEST RECEIVER",
            "reveiverAccount": "1000000000002",
        },
    }
    conn_ok = AmharaConnector(client=_client(lambda req: httpx.Response(200, json=ok_payload)), max_retries=0)
    res = await conn_ok.verify("FT26250AB1CD")
    assert res.status == VerificationStatus.VALID
    assert res.receiver_name == "TEST RECEIVER"
    assert res.transaction_date == "2026-09-06 09:08"


@pytest.mark.asyncio
async def test_dashen_siinqee_zamzam():
    dash = DashenConnector(
        client=_client(
            lambda req: httpx.Response(
                200,
                text="<html><body>Dashen Bank Sender Name: Alice Receiver Name: Bob "
                "Transaction Reference: B22WDTI00SAMPLE1 "
                "Transaction Date: Dec 30, 2026, 2:15:00 pm "
                "Transaction Amount ETB 450.00 Service Charge ETB 0.00</body></html>",
            )
        ),
        max_retries=0,
    )
    d_res = await dash.verify("B22WDTI00SAMPLE1")
    assert d_res.status == VerificationStatus.VALID and d_res.amount == pytest.approx(450.0)

    siq = SiinqeeConnector(
        client=_client(
            lambda req: httpx.Response(
                200,
                text="<html><body>Transaction is successful! Reference No 12B004k262950001 "
                "Payer Name Alice Receiver Name Bob Transferred Amount 300.00 "
                "Transaction Date 2026-10-22 Amount in Words Three Hundred</body></html>",
            )
        ),
        max_retries=5,
    )
    assert siq.max_retries == 0
    s_res = await siq.verify("12B004k262950001")
    assert s_res.status == VerificationStatus.VALID and s_res.amount == pytest.approx(300.0)

    zz_ok = ZamZamConnector(
        client=_client(
            lambda req: httpx.Response(
                200,
                json={
                    "id": 12345678,
                    "reference": "000TEST00000001",
                    "name": "Sender",
                    "acc_NUM": "0012345670101",
                    "drcr": "D",
                    "other_NAME": "Receiver",
                    "amount": "50",
                    "dt": "2026-08-26 00:00:00",
                    "currency": "ETB",
                },
            )
        ),
        max_retries=0,
    )
    z_res = await zz_ok.verify("12345678")
    assert z_res.status == VerificationStatus.VALID and z_res.sender_account == "0012****0101"

    zz_null = ZamZamConnector(client=_client(lambda req: httpx.Response(200, text="null")), max_retries=0)
    assert (await zz_null.verify("99999999")).status == VerificationStatus.NOT_FOUND
