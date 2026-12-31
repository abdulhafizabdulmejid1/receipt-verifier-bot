from __future__ import annotations

import logging
import time
from typing import Any

import httpx

from connectors.base import VerificationResult, VerificationStatus, parse_amount
from services.masking import mask_account

logger = logging.getLogger(__name__)

# Map our connector provider_ids to cheki.et bank IDs.
_BANK_ID_MAP = {
    "cbe": "cbe",
    "telebirr": "telebirr",
    "boa": "boa",
    "mpesa": "mpesa",
    "awash": "awash",
    "zemen": "zemen",
    "amhara": "amhara",
    "bunna": "bunna",
    "dashen": "dashen",
    "wegagen": "wegagen",
    "siinqee": "siinqee",
    "abay": "abay",
    "zamzam": "zamzam",
}


class ChekiFallbackClient:
    """Optional opt-in fallback client for the open-source (MIT) cheki.et API.

    Privacy note: Disabled by default (`CHEKI_FALLBACK_ENABLED=false`).
    When enabled, it is called ONLY when a direct connector returns CHANGED PAGE
    (for example, PDF receipts like Zemen Bank) or PROVIDER ERROR.
    Never returns VALID unless cheki.et explicitly reports a verified receipt.
    """

    def __init__(
        self,
        *,
        base_url: str = "https://cheki.et",
        timeout_seconds: float = 10.0,
        client: httpx.AsyncClient | None = None,
    ):
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._external_client = client

    def supports(self, provider_id: str) -> bool:
        return provider_id in _BANK_ID_MAP

    async def verify(self, provider_id: str, reference: str) -> VerificationResult | None:
        bank_id = _BANK_ID_MAP.get(provider_id)
        if not bank_id:
            return None

        url = f"{self.base_url}/api/verify"
        payload = {"bank": bank_id, "reference": reference.strip()}
        owns_client = self._external_client is None
        client = self._external_client or httpx.AsyncClient(
            timeout=httpx.Timeout(self.timeout_seconds),
            headers={"Content-Type": "application/json", "User-Agent": "ReceiptVerifierBot/1.0"},
        )
        t0 = time.perf_counter()
        try:
            resp = await client.post(url, json=payload)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except Exception as exc:
            logger.warning("cheki.et fallback failed provider=%s err=%s", provider_id, type(exc).__name__)
            return None
        finally:
            if owns_client:
                await client.aclose()

        if resp.status_code != 200:
            logger.info("cheki.et fallback HTTP %d provider=%s", resp.status_code, provider_id)
            return None

        try:
            body: Any = resp.json()
        except ValueError:
            return None
        if not isinstance(body, dict):
            return None

        # Never trust decoded-only QR responses as bank-verified VALID.
        if body.get("decodedOnly") or body.get("decoded_only"):
            return None
        if not (body.get("success") is True and (body.get("verified") is True or body.get("is_verified") is True or isinstance(body.get("data"), dict))):
            return None

        data = body.get("data") if isinstance(body.get("data"), dict) else body
        amount = parse_amount(data.get("amount"))
        sender_name = data.get("senderName") or data.get("payerName") or data.get("sender")
        sender_acct = data.get("senderAccount") or data.get("payerAccount")
        receiver_name = data.get("receiverName") or data.get("beneficiaryName") or data.get("receiver")
        receiver_acct = data.get("receiverAccount") or data.get("beneficiaryAccount")
        tx_date = data.get("date") or data.get("transactionDate") or data.get("timestamp")
        ref_out = data.get("reference") or data.get("transactionReference") or reference

        if amount is None or not (sender_name or sender_acct) or not (receiver_name or receiver_acct):
            return None

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=provider_id,
            reference=str(ref_out).strip(),
            amount=amount,
            currency=str(data.get("currency") or "ETB"),
            sender_name=str(sender_name).strip() if sender_name else None,
            sender_account=mask_account(str(sender_acct)) or None if sender_acct else None,
            receiver_name=str(receiver_name).strip() if receiver_name else None,
            receiver_account=mask_account(str(receiver_acct)) or None if receiver_acct else None,
            transaction_date=str(tx_date).strip() if tx_date else None,
            raw_status="Verified via cheki.et fallback",
            response_time_ms=elapsed_ms,
        ).with_masked_accounts()
