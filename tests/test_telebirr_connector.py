from __future__ import annotations

from pathlib import Path

import httpx
import pytest

from connectors.base import VerificationStatus
from connectors.telebirr import TelebirrConnector

FIXTURES = Path(__file__).parent / "fixtures"


def _make_client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_telebirr_valid_fixture():
    html = (FIXTURES / "telebirr_valid.html").read_text(encoding="utf-8")

    def handler(request: httpx.Request) -> httpx.Response:
        assert str(request.url) == "https://transactioninfo.ethiotelecom.et/receipt/AID1OR3NN1"
        return httpx.Response(200, text=html)

    conn = TelebirrConnector(client=_make_client(handler), max_retries=0)
    res = await conn.verify("AID1OR3NN1")

    assert res.status == VerificationStatus.VALID
    assert res.provider == "telebirr"
    assert res.reference == "AID1OR3NN1"
    assert res.amount == pytest.approx(2450.0)
    assert res.currency == "ETB"
    assert res.sender_name == "Abebe Kebede"
    assert res.sender_account == "2519****3344"  # masked!
    assert res.receiver_name == "Hamza Electronics"
    assert res.receiver_account == "2519****4455"  # masked!
    assert res.transaction_date == "31-12-2026 11:30:45"
    assert res.raw_status == "Completed"


@pytest.mark.asyncio
async def test_telebirr_invalid_fixture():
    html = (FIXTURES / "telebirr_invalid.html").read_text(encoding="utf-8")
    conn = TelebirrConnector(
        client=_make_client(lambda req: httpx.Response(200, text=html)),
        max_retries=0,
    )
    res = await conn.verify("BADREF12345")
    assert res.status == VerificationStatus.NOT_FOUND


@pytest.mark.asyncio
async def test_telebirr_changed_page_never_false_valid():
    html = (FIXTURES / "telebirr_changed.html").read_text(encoding="utf-8")
    conn = TelebirrConnector(
        client=_make_client(lambda req: httpx.Response(200, text=html)),
        max_retries=0,
    )
    res = await conn.verify("AID1OR3NN1")
    assert res.status == VerificationStatus.CHANGED_PAGE


@pytest.mark.asyncio
async def test_telebirr_retries_and_reports_provider_error():
    attempts = 0

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal attempts
        attempts += 1
        raise httpx.ConnectTimeout("timed out")

    conn = TelebirrConnector(
        client=_make_client(handler),
        max_retries=1,
        retry_backoff_seconds=0.0,
    )
    res = await conn.verify("DLQ86J2P4M")
    assert res.status == VerificationStatus.PROVIDER_ERROR
    assert res.error_code == "timeout"
    assert res.counts_as_provider_failure is True
    assert res.response_time_ms is not None
    assert attempts == 2  # initial + 1 retry


@pytest.mark.asyncio
async def test_telebirr_invalid_format_makes_no_http_request():
    called = False

    def handler(request: httpx.Request) -> httpx.Response:
        nonlocal called
        called = True
        return httpx.Response(200, text="ok")

    conn = TelebirrConnector(client=_make_client(handler))
    res = await conn.verify("bad!")
    assert res.status == VerificationStatus.NOT_FOUND
    assert called is False


@pytest.mark.asyncio
async def test_telebirr_horizontal_table_layout():
    html = """
    <html><head><title>telebirr Receipt</title></head><body>
      <table>
        <tr><td>Payer Name</td><td>Abebe Bikila</td></tr>
        <tr><td>Credited Party name</td><td>Farhan Shop</td></tr>
      </table>
      <table>
        <tr><th>Invoice No.</th><th>Payment date</th><th>Settled Amount</th></tr>
        <tr><td>DLQ86J2P4M</td><td>26-12-2026 12:17:21</td><td>1,003.00 Birr</td></tr>
      </table>
    </body></html>
    """
    conn = TelebirrConnector(
        client=_make_client(lambda req: httpx.Response(200, text=html)),
        max_retries=0,
    )
    res = await conn.verify("DLQ86J2P4M")
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(1003.0)
    assert res.sender_name == "Abebe Bikila"
    assert res.receiver_name == "Farhan Shop"
    assert res.transaction_date == "26-12-2026 12:17:21"


@pytest.mark.asyncio
async def test_telebirr_ignores_vat_date_and_zero_discount_amount():
    """Regression test for real AletCloud output (0.00 ETB + VAT reg date 01/01/2003)."""
    html = """
    <html><head><title>telebirr Receipt</title></head><body>
      <table>
        <tr><td>VAT Registration Date</td><td>01/01/2003</td></tr>
        <tr><td>Payer Name</td><td>&lt;PAYER_NAME&gt;</td></tr>
        <tr><td>Payer telebirr no.</td><td>251911000001</td></tr>
        <tr><td>Credited Party name</td><td>&lt;RECEIVER_NAME&gt;</td></tr>
        <tr><td>Credited party account no</td><td>251911000002</td></tr>
        <tr><td>Transaction Status</td><td>Completed</td></tr>
        <tr><td>Discount Amount</td><td>0.00 Birr</td></tr>
        <tr><td>Total VAT Amount</td><td>0.00 Birr</td></tr>
        <tr><td>Service Fee</td><td>4.00 Birr</td></tr>
      </table>
      <table>
        <tr><th>Invoice No.</th><th>Payment date</th><th>Settled Amount</th></tr>
        <tr><td>DLQ86J2P4M</td><td>26-12-2026 12:17:21</td><td>1,003.00 Birr</td></tr>
      </table>
      <table>
        <tr><td>Total Paid Amount</td><td>1,007.00 Birr</td></tr>
      </table>
    </body></html>
    """
    conn = TelebirrConnector(
        client=_make_client(lambda req: httpx.Response(200, text=html)),
        max_retries=0,
    )
    res = await conn.verify("DLQ86J2P4M")
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(1003.0)  # Settled Amount, NOT 0.00 Discount Amount!
    assert res.transaction_date == "26-12-2026 12:17:21"  # Payment date, NOT 01/01/2003 VAT Reg Date!
    assert res.sender_account == "2519****0001"
    assert res.receiver_account == "2519****0002"


def test_telebirr_extracts_reference_from_forwarded_sms():
    conn = TelebirrConnector()

    en_sms = "Dear Abebe, You have transferred ETB 999.00 to Farhan. Your transaction number is DLQ86J2P4M."
    assert conn.matches_input(en_sms) is True
    assert conn.extract_reference(en_sms) == ("DLQ86J2P4M", {})

    am_sms = "ክፍያዎ ተሳክቷል። የግብይት ቁጥርዎ DLQ86J2P4M ነው።"
    assert conn.matches_input(am_sms) is True
    assert conn.extract_reference(am_sms) == ("DLQ86J2P4M", {})

    with_url = "Your transaction number is DLQ86J2P4M https://transactioninfo.ethiotelecom.et/receipt/DLI9QGG37B"
    assert conn.extract_reference(with_url) == ("DLI9QGG37B", {})

    # Pure words/missing refs must NOT trigger false matches.
    noise = "Your transaction number is invalid please resend"
    assert conn.matches_input(noise) is False
    assert conn.extract_reference(noise) is None

    # CBE-style FT codes must not auto-detect as bare Telebirr refs.
    assert conn.matches_input("FT26350FQCGM") is False
