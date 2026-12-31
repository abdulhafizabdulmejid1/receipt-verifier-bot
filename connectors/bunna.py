from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class BunnaConnector(ReceiptConnector):
    """Connector for Bunna Bank public advice JSON endpoint.

    Requires the full receipt link/QR token (`online.bunnabanksc.com/receipt/#/...`).
    Endpoint and keys verified from https://online.bunnabanksc.com/receipt/main.1470565b28420416.js.
    """

    provider_id = "bunna"
    display_name = "Bunna Bank"
    display_name_am = "ቡና ባንክ (Bunna)"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1), {}
        if self.validate_reference(raw):
            return raw, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def _pick(self, obj: dict[str, Any], field_name: str) -> Any:
        lower_map = {k.lower(): v for k, v in obj.items()}
        for key in self.config.get("json_fields", {}).get(field_name, []):
            if key in obj and obj[key] not in (None, ""):
                return obj[key]
            if key.lower() in lower_map and lower_map[key.lower()] not in (None, ""):
                return lower_map[key.lower()]
        return None

    def parse_json(self, reference: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        if not isinstance(payload, dict) or not payload:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty or unexpected JSON from Bunna Bank.",
            )

        status = str(payload.get("status") or "").strip().upper()
        message = str(payload.get("message") or "").strip()

        if status and status != "SUCCESS":
            if any(p in message.lower() for p in self.config.get("not_found_phrases", [])):
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    message=message or "Receipt not found on Bunna Bank.",
                )
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=reference,
                error_code="upstream_error",
                response_time_ms=response_time_ms,
                message=f"Bunna Bank error: {message}" if message else "Bunna Bank upstream error.",
                counts_as_provider_failure=True,
            )

        data = payload
        for env_key in self.config.get("envelope_keys", []):
            nested = payload.get(env_key)
            if isinstance(nested, dict):
                data = nested
                break

        amount = parse_amount(self._pick(data, "amount"))
        sender_name = self._pick(data, "sender_name")
        sender_account = self._pick(data, "sender_account")
        receiver_name = self._pick(data, "receiver_name")
        receiver_account = self._pick(data, "receiver_account")
        tx_date = self._pick(data, "transaction_date")
        ref_no = self._pick(data, "reference") or reference

        if amount is None or not (sender_name or sender_account) or not (receiver_name or receiver_account):
            logger.warning("Bunna parser missing required fields for %s (keys: %s)", reference, sorted(data.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Bunna Bank receipt JSON schema changed or missing fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=str(ref_no).strip(),
            amount=amount,
            currency=str(self._pick(data, "currency") or self.config.get("default_currency", "ETB")),
            sender_name=str(sender_name).strip() if sender_name else None,
            sender_account=str(sender_account).strip() if sender_account else None,
            receiver_name=str(receiver_name).strip() if receiver_name else None,
            receiver_account=str(receiver_account).strip() if receiver_account else None,
            transaction_date=str(tx_date).strip() if tx_date else None,
            raw_status=status or None,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Bunna Bank receipt token.",
            )
        url = self.config["api_url_template"].format(reference=quote(ref, safe=""))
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
                message=f"Bunna Bank timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"Bunna Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Bunna HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Bunna Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Bunna Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Bunna Bank.",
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
                message="Bunna Bank did not return valid JSON.",
            )
        return self.parse_json(ref, payload, response_time_ms=elapsed_ms)
