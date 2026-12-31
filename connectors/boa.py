from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class BoAConnector(ReceiptConnector):
    """Connector for Bank of Abyssinia (BoA) public onlineSlip JSON endpoint."""

    provider_id = "boa"
    display_name = "Bank of Abyssinia"
    display_name_am = "አቢሲኒያ ባንክ (BoA)"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["slip_url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1).upper(), {}
        candidate = raw.upper()
        if self.validate_reference(candidate):
            return candidate, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        # Auto-detect only from BoA URLs (bare FT... collides with CBE).
        return bool(re.search(self.config["slip_url_regex"], text.strip(), flags=re.IGNORECASE))

    def _pick(self, row: dict[str, Any], field_name: str) -> str | None:
        lower_map = {k.strip().lower(): v for k, v in row.items()}
        for key in self.config.get("field_labels", {}).get(field_name, []):
            val = row.get(key)
            if val is None:
                val = lower_map.get(key.strip().lower())
            if val is not None and str(val).strip():
                return str(val).strip()
        return None

    def parse_json(self, reference: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        if not isinstance(payload, dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Unexpected JSON format from Bank of Abyssinia.",
            )

        body = payload.get("body")
        if not isinstance(body, list) or not body or not isinstance(body[0], dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty or unrecognized body in BoA response.",
            )

        row = body[0]
        # Real verified invalid response: header.status == "success", body[0]["Payer's Name"] == "Invalid reference number".
        joined_values = " ".join(str(v) for v in row.values() if v is not None).lower()
        if any(phrase in joined_values for phrase in self.config.get("not_found_phrases", [])):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=reference,
                error_code="not_found",
                response_time_ms=response_time_ms,
                message="Invalid or unknown Bank of Abyssinia reference number.",
            )

        amount = parse_amount(self._pick(row, "amount"))
        sender_name = self._pick(row, "sender_name")
        sender_account = self._pick(row, "sender_account")
        receiver_name = self._pick(row, "receiver_name")
        receiver_account = self._pick(row, "receiver_account")
        tx_date = self._pick(row, "transaction_date")
        ref_no = self._pick(row, "reference") or reference

        if amount is None or not (sender_name or sender_account) or not (receiver_name or receiver_account):
            logger.warning("BoA parser missing required fields for %s (keys: %s)", reference, sorted(row.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="BoA receipt schema missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=tx_date,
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
                message="Invalid BoA reference format.",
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
                message=f"BoA request timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"BoA connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("BoA HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Bank of Abyssinia.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"BoA returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from BoA.",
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
                message="BoA endpoint did not return valid JSON.",
            )
        return self.parse_json(ref, payload, response_time_ms=elapsed_ms)
