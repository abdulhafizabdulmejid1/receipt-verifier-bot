from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class AmharaConnector(ReceiptConnector):
    """Connector for Amhara Bank public JSON receipt endpoint.

    Endpoint and exact JSON keys extracted directly from Amhara Bank's live
    public frontend bundle (https://receipt.amharabank.com.et/static/js/main.6e221367.js).
    """

    provider_id = "amhara"
    display_name = "Amhara Bank"
    display_name_am = "አማራ ባንክ (Amhara)"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1).upper(), {}
        candidate = raw.upper()
        if self.validate_reference(candidate):
            return candidate, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip().upper()))

    def matches_input(self, text: str) -> bool:
        # Auto-detect from Amhara Bank URLs only (avoid colliding with CBE/BoA FT refs).
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def parse_json(self, reference: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        if not isinstance(payload, dict) or not payload:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty or unexpected JSON from Amhara Bank.",
            )

        if payload.get("status") is False:
            msg = str(payload.get("message") or "").strip()
            if any(p in msg.lower() for p in self.config.get("not_found_phrases", [])):
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    message=msg or "Receipt not found on Amhara Bank.",
                )
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=reference,
                error_code="upstream_error",
                response_time_ms=response_time_ms,
                message=f"Amhara Bank error: {msg}" if msg else "Amhara Bank upstream error.",
                counts_as_provider_failure=True,
            )

        data = payload.get("data")
        if not isinstance(data, dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Amhara Bank receipt JSON missing data object.",
            )

        amount = parse_amount(data.get("amount") if data.get("amount") not in (None, "") else data.get("totalAmount"))
        sender_name = data.get("debitorName")
        sender_account = data.get("debitAccount")
        receiver_name = data.get("creditorName") or data.get("receiverName")
        # Note: Amhara Bank's own JS spells this key "reveiverAccount".
        receiver_account = data.get("creditAccountId") or data.get("reveiverAccount")
        tx_date = data.get("bookingDate")
        ref_no = data.get("transactionReference") or data.get("referenceNo") or reference

        if amount is None or not (sender_name or sender_account) or not (receiver_name or receiver_account):
            logger.warning("Amhara parser missing required fields for %s (keys: %s)", reference, sorted(data.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Amhara Bank receipt JSON schema changed or missing fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=str(ref_no).strip(),
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=str(sender_name).strip() if sender_name else None,
            sender_account=str(sender_account).strip() if sender_account else None,
            receiver_name=str(receiver_name).strip() if receiver_name else None,
            receiver_account=str(receiver_account).strip() if receiver_account else None,
            transaction_date=str(tx_date).strip() if tx_date else None,
            raw_status=str(data.get("transactionType") or "").strip() or None,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip().upper()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Amhara Bank reference format.",
            )
        url = self.config["api_url_template"].format(reference=ref)
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"Amhara Bank timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"Amhara Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Amhara HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Amhara Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Amhara Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Amhara Bank.",
                counts_as_provider_failure=True,
            )
        try:
            payload = response.json()
        except ValueError:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_json",
                response_time_ms=elapsed_ms,
                message="Amhara Bank did not return valid JSON.",
            )
        return self.parse_json(ref, payload, response_time_ms=elapsed_ms)
