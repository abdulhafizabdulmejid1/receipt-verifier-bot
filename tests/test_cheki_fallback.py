from __future__ import annotations

import httpx
import pytest

from connectors.base import VerificationStatus
from services.cheki_fallback import ChekiFallbackClient


def _client(handler) -> httpx.AsyncClient:
    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_cheki_fallback_accepts_verified_response():
    def handler(req: httpx.Request) -> httpx.Response:
        assert str(req.url) == "https://cheki.et/api/verify"
        return httpx.Response(
            200,
            json={
                "success": True,
                "verified": True,
                "data": {
                    "reference": "FT26350FQCGM",
                    "amount": 999.0,
                    "currency": "ETB",
                    "senderName": "Sender",
                    "senderAccount": "10001111222233",
                    "receiverName": "Receiver",
                    "receiverAccount": "10009999888877",
                    "date": "2026-12-16",
                },
            },
        )

    fb = ChekiFallbackClient(client=_client(handler))
    res = await fb.verify("cbe", "FT26350FQCGM")
    assert res is not None
    assert res.status == VerificationStatus.VALID
    assert res.amount == pytest.approx(999.0)
    assert res.sender_account == "1000****2233"
    assert res.receiver_account == "1000****8877"


@pytest.mark.asyncio
async def test_cheki_fallback_rejects_decoded_only_and_errors():
    decoded_only = ChekiFallbackClient(
        client=_client(lambda r: httpx.Response(200, json={"success": True, "decodedOnly": True, "amount": 500}))
    )
    assert await decoded_only.verify("telebirr", "DLQ86J2P4M") is None

    err = ChekiFallbackClient(
        client=_client(lambda r: httpx.Response(502, json={"success": False, "error": "cloud IP blocked"}))
    )
    assert await err.verify("telebirr", "DLQ86J2P4M") is None
