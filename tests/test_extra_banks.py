from __future__ import annotations

import json
from pathlib import Path

import httpx
import pytest

from connectors.abay import AbayConnector
from connectors.amhara import AmharaConnector
from connectors.awash import AwashConnector
from connectors.base import VerificationStatus
from connectors.boa import BoAConnector
from connectors.bunna import BunnaConnector
from connectors.dashen import DashenConnector
from connectors.mpesa import MPesaConnector
from connectors.registry import build_default_registry
from connectors.siinqee import SiinqeeConnector
from connectors.wegagen import WegagenConnector
from connectors.zamzam import ZamZamConnector
from connectors.zemen import ZemenConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


def test_registry_discovers_all_19_providers_and_urls():
    reg = build_default_registry()
    assert set(reg.ids()) == {
        "telebirr",
        "cbe",
        "boa",
        "awash",
        "dashen",
        "mpesa",
        "amhara",
        "bunna",
        "zemen",
        "wegagen",
        "abay",
        "siinqee",
        "zamzam",
        "cbebirr",
        "nib",
        "ahadu",
        "coopay",
        "kaafi",
        "ebirr",
    }

    assert reg.auto_detect("https://cs.bankofabyssinia.com/slip/?trx=FT26000ABCDE")[0].provider_id == "boa"
    assert reg.auto_detect("https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=MP26000ABC")[0].provider_id == "mpesa"
    assert reg.auto_detect("https://awashpay.awashbank.com:8225/-2KDL95XE81-4U0000")[0].provider_id == "awash"
    assert reg.auto_detect("https://share.zemenbank.com/ft/12345678108IBET250000001/pdf")[0].provider_id == "zemen"
    assert reg.auto_detect("https://receipt.amharabank.com.et/?trx=FT26250AB1CD")[0].provider_id == "amhara"
    assert reg.auto_detect("https://online.bunnabanksc.com/receipt/#/AAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAAA=")[0].provider_id == "bunna"
    assert reg.auto_detect("https://receipts.dashenbanksc.com/receipt/B22WDTI00SAMPLE1")[0].provider_id == "dashen"
    assert reg.auto_detect("https://transinfo.wegagenbanksc.com.et:8183/?id=000SAMP2600000001234DFTD")[0].provider_id == "wegagen"
    assert reg.auto_detect("https://receipts.siinqeebank.com:871/generate/12B004k262950001")[0].provider_id == "siinqee"
    assert reg.auto_detect("https://abaymobile.com.et/info/000FTRM25000000112345678901")[0].provider_id == "abay"
    assert reg.auto_detect("https://receipt.zamzambank.com.et/receipt/12345678")[0].provider_id == "zamzam"
    assert reg.auto_detect("https://cbepay1.cbe.com.et/aureceipt?TID=DTS41AB2C90&PH=251911223344")[0].provider_id == "cbebirr"
    assert reg.auto_detect("https://receipt.ebirr.com/nib/TESTTOKEN12345")[0].provider_id == "nib"
    assert reg.auto_detect("https://receipt.ebirr.com/ahadu/TESTTOKEN12345")[0].provider_id == "ahadu"
    assert reg.auto_detect("https://receipt.ebirr.com/coopay/TESTTOKEN12345")[0].provider_id == "coopay"
    assert reg.auto_detect("https://receipt.ebirr.com/kaafimf/TESTTOKEN12345")[0].provider_id == "kaafi"
    assert reg.auto_detect("https://receipt.ebirr.com/wegagen/TESTTOKEN12345")[0].provider_id == "ebirr"


@pytest.mark.asyncio
async def test_awash_bare_numeric_id_gives_honest_link_hint():
    called = False

    def handler(req: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="Invalid receipt id")

    conn = AwashConnector(client=_client(handler), max_retries=0)
    res = await conn.verify("261227100913336")
    assert res.status == VerificationStatus.NOT_FOUND
    assert res.error_code == "token_required"
    assert res.suggest_receipt_link is True
    assert called is False


@pytest.mark.asyncio
async def test_awash_real_invalid_and_valid_html():
    html_bad = (FIXTURES / "awash_invalid.html").read_text(encoding="utf-8")
    conn_bad = AwashConnector(client=_client(lambda req: httpx.Response(200, text=html_bad)), max_retries=0)
    assert (await conn_bad.verify("2KDL95XE81-4U0000")).status == VerificationStatus.NOT_FOUND

    seen_urls: list[str] = []

    def handler_ok(req: httpx.Request) -> httpx.Response:
        seen_urls.append(str(req.url))
        return httpx.Response(
            200,
            text="""
            <html><body><table>
              <tr><td>Sender Name</td><td>Abebe Test</td></tr>
              <tr><td>Sender Account</td><td>01320123456700</td></tr>
              <tr><td>Receiver Name</td><td>Hamza Store</td></tr>
              <tr><td>Receiver Account</td><td>01320987654300</td></tr>
              <tr><td>Transaction ID</td><td>261227100913336</td></tr>
              <tr><td>Transaction Date</td><td>2026-12-27 10:09:13</td></tr>
              <tr><td>Amount</td><td>1,250.00 ETB</td></tr>
            </table></body></html>
            """,
        )

    conn_ok = AwashConnector(client=_client(handler_ok), max_retries=0)
    res = await conn_ok.verify("-2KDL95XE81-4U0000")
    assert seen_urls == ["https://awashpay.awashbank.com:8225/-2KDL95XE81-4U0000"]
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(1250.0)
    assert res.sender_account == "0132****6700"
    assert res.receiver_account == "0132****4300"


@pytest.mark.asyncio
async def test_boa_real_invalid_and_valid_schema():
    payload_bad = json.loads((FIXTURES / "boa_invalid.json").read_text(encoding="utf-8"))
    conn_bad = BoAConnector(client=_client(lambda req: httpx.Response(200, json=payload_bad)), max_retries=0)
    res_bad = await conn_bad.verify("FT26000TEST0")
    assert res_bad.status == VerificationStatus.NOT_FOUND
    assert res_bad.suggest_receipt_link is True

    valid_payload = {
        "header": {"status": "success"},
        "body": [
            {
                "Source Account Name": "Sender Test",
                "Source Account": "123456789",
                "Receiver's Name": "Receiver Test",
                "Receiver's Account": "987654321",
                "Transferred Amount": "5,000.00 ETB",
                "Transaction Date": "2026-12-30",
                "Transaction Reference": "FT26300VALID",
                "Transaction Type": "Account Transfer",
            }
        ],
    }
    conn_ok = BoAConnector(client=_client(lambda req: httpx.Response(200, json=valid_payload)), max_retries=0)
    res_ok = await conn_ok.verify("FT26300VALID", extra={"account_last5": "54321"})
    assert res_ok.status == VerificationStatus.VALID
    assert res_ok.amount == pytest.approx(5000.0)
    assert res_ok.sender_account == "12****6789"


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
async def test_bunna_failure_and_real_schema():
    import base64

    token = base64.b64encode(b"0123456789abcdef0123456789abcdef").decode("ascii")
    fail_payload = json.loads((FIXTURES / "bunna_failure.json").read_text(encoding="utf-8"))
    conn_fail = BunnaConnector(client=_client(lambda req: httpx.Response(200, json=fail_payload)), max_retries=0)
    assert (await conn_fail.verify(token)).status == VerificationStatus.PROVIDER_ERROR

    ok_payload = {
        "status": "SUCCESS",
        "receipt": {
            "drAccountName": "Sender One",
            "drAccount": "1000*****0001",
            "crAccountName": "Receiver Two",
            "crAccount": "9000*****0002",
            "currency": "ETB",
            "tranId": "BB00001",
            "tranDate": "2026-10-01 00:00:00",
            "amount": 1250.0,
        },
    }
    conn_ok = BunnaConnector(client=_client(lambda req: httpx.Response(200, json=ok_payload)), max_retries=0)
    res = await conn_ok.verify(token)
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(1250.0)
    assert res.transaction_date == "2026-10-01"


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
async def test_zemen_404_and_pdf_text_parser():
    payload = json.loads((FIXTURES / "zemen_invalid.json").read_text(encoding="utf-8"))
    conn = ZemenConnector(client=_client(lambda req: httpx.Response(404, json=payload)), max_retries=0)
    assert (await conn.verify("12345678108IBET250000001")).status == VerificationStatus.NOT_FOUND

    sample_pdf_text = (
        "Zemen Bank Date: 20-Oct-2025 "
        "Payer name: Sender Test የከፋይ "
        "Payer account no.: 1****1111 የከፋይ "
        "Recipient name: Receiver Test የገንዘብ "
        "Recipient account no.: 1****6626 COMMERCIAL BANK OF ETHIOPIA የገንዘብ "
        "Reference No: 108IBET250000001 የግብይት "
        "Transaction status: Completed የተከፈለ "
        "Settled Amount ETB 20,000.00 የአገልግሎት"
    )
    res = conn.parse_pdf_text("12345678108IBET250000001", sample_pdf_text)
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(20000.0)
    assert res.transaction_date == "20-Oct-2025"


@pytest.mark.asyncio
async def test_dashen_wegagen_siinqee_abay_zamzam():
    # Dashen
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

    # Wegagen (UTC -> Addis UTC+3 date shift)
    weg = WegagenConnector(
        client=_client(
            lambda req: httpx.Response(
                200,
                json={
                    "trnRefNo": "000SAMP260000000",
                    "txnAmount": 160,
                    "currency": "ETB",
                    "trnDt": "2026-07-06T21:00:00.000Z",
                    "sender_name": "PAYER",
                    "receiver_name": "PAYEE",
                    "sender_account": "1000000000001",
                    "receiver_account": "2000000000009",
                },
            )
        ),
        max_retries=0,
    )
    w_res = await weg.verify("000SAMP2600000001234DFTD")
    assert w_res.status == VerificationStatus.VALID and w_res.transaction_date == "2026-07-07"

    # Siinqee (case-sensitive + max_retries forced to 0)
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

    # Abay
    abay = AbayConnector(
        client=_client(
            lambda req: httpx.Response(
                200,
                text="<html><body>Abay Bank <h2>Transaction Details</h2><table>"
                "<tr><td>Payer Name</td><td>Alice</td></tr>"
                "<tr><td>Receiver Name</td><td>Bob</td></tr>"
                "<tr><td>Reference No</td><td>000FTRM250000001</td></tr>"
                "<tr><td>Date</td><td>30/12/2026</td></tr>"
                "<tr><td>Amount</td><td>ETB 500</td></tr>"
                "</table></body></html>",
            )
        ),
        max_retries=0,
    )
    a_res = await abay.verify("000FTRM25000000112345678901")
    assert a_res.status == VerificationStatus.VALID and a_res.amount == pytest.approx(500.0)

    # ZamZam (D side + null 404)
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


@pytest.mark.asyncio
async def test_ebirr_partners_and_cbebirr():
    from connectors.cbebirr import CBEBirrConnector
    from connectors.nib import NibConnector

    # Real captured eBirr Not Found Page
    bad_html = (FIXTURES / "ebirr_invalid.html").read_text(encoding="utf-8")
    nib_bad = NibConnector(client=_client(lambda req: httpx.Response(200, text=bad_html)), max_retries=0)
    assert (await nib_bad.verify("nib/TESTTOKEN12345")).status == VerificationStatus.NOT_FOUND

    ok_html = """
    <html><body><table>
      <tr><td>Sender Name</td><td>Alice Sender</td></tr>
      <tr><td>Sender Ebirr no.</td><td>251911000001</td></tr>
      <tr><td>Receiver Name</td><td>Bob Shop</td></tr>
      <tr><td>Receiver Account/Mobile</td><td>251922000002</td></tr>
      <tr><td>Amount</td><td>750.00 ETB</td></tr>
      <tr><td>DATE:</td><td>2026-12-30</td></tr>
      <tr><td>RECEIPT NO:</td><td>EB123456</td></tr>
    </table></body></html>
    """
    nib_ok = NibConnector(client=_client(lambda req: httpx.Response(200, text=ok_html)), max_retries=0)
    res_nib = await nib_ok.verify("nib/REALTOKEN123")
    assert res_nib.status == VerificationStatus.VALID
    assert res_nib.amount == pytest.approx(750.0)
    assert res_nib.sender_account == "2519****0001"

    # CBE Birr link parsing (both parameter orders) + PDF text parser + empty shell NOT FOUND
    cb = CBEBirrConnector(
        client=_client(lambda req: httpx.Response(200, text="<html>Telerik ReportViewer shell</html>")),
        max_retries=0,
    )
    assert cb.extract_reference("https://cbepay1.cbe.com.et/aureceipt?TID=DTS41AB2C90&PH=0911223344") == (
        "DTS41AB2C90|251911223344",
        {},
    )
    assert cb.extract_reference("https://cbepay1.cbe.com.et/aureceipt?PH=251911223344&TID=DTS41AB2C90") == (
        "DTS41AB2C90|251911223344",
        {},
    )
    assert (await cb.verify("DTS41AB2C90|251911223344")).status == VerificationStatus.NOT_FOUND

    pdf_text = (
        "VAT Invoice/ Customer Receipt\n"
        "Debit Account: 0911223344 - Alice Sender\n"
        "Credit Account: 1000123456789 - Bob Shop\n"
        "Transaction Status: Completed\n"
        "Receipt Number: DTS41AB2C90\n"
        "Transaction Date: 12/30/2026 10:15:00 AM\n"
        "Total Paid Amount: 400.00\n"
    )
    res_cb = cb.parse_pdf_text("DTS41AB2C90", pdf_text)
    assert res_cb.status == VerificationStatus.VALID
    assert res_cb.amount == pytest.approx(400.0)
    assert res_cb.sender_account == "09****3344"
