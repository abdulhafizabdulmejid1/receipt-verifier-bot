from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _txt(v: Any) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str):
        s = v.strip()
        if not s or s.upper() == "NULL":
            return None
        return s
    return None


class ZamZamConnector(ReceiptConnector):
    """Connector for ZamZam Bank public invoice JSON endpoint."""

    provider_id = "zamzam"
    display_name = "ZamZam Bank"
    display_name_am = "ዘምዘም ባንክ (ZamZam)"
    input_mode = "link_or_id"
    short_label = "ZamZam"
    short_label_am = "ዘምዘም"
    input_example = "https://receipt.zamzambank.com.et/receipt/<id>"
    input_note = "Paste the receipt link (preferred) or the numeric invoice ID."
    input_note_am = "የደረሰኝ ሊንኩን (የሚመረጥ) ወይም የቁጥር Invoice ID ይላኩ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1).lstrip("0") or "0", {}
        if self.validate_reference(raw):
            return raw.lstrip("0") or "0", {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def parse_json(self, requested_id: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        if payload is None:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=requested_id,
                error_code="not_found",
                response_time_ms=response_time_ms,
                message="Receipt not found on ZamZam Bank.",
            )
        if not isinstance(payload, dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=requested_id,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Unexpected JSON format from ZamZam Bank.",
            )

        rec_id = _txt(payload.get("id"))
        if not rec_id or rec_id != requested_id:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=requested_id,
                error_code="reference_mismatch",
                response_time_ms=response_time_ms,
                message="ZamZam Bank returned a mismatched receipt ID.",
            )

        holder_name = _txt(payload.get("name"))
        holder_acct = _txt(payload.get("acc_NUM"))
        other_name = _txt(payload.get("other_NAME"))
        side = (_txt(payload.get("drcr")) or "").upper()
        if side == "D":
            sender_name, sender_acct, receiver_name, receiver_acct = holder_name, holder_acct, other_name, None
        elif side == "C":
            sender_name, sender_acct, receiver_name, receiver_acct = other_name, None, holder_name, holder_acct
        else:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=requested_id,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Unknown ZamZam drcr direction flag.",
            )

        amount = parse_amount(_txt(payload.get("amount")))
        raw_date = _txt(payload.get("dt"))
        if raw_date:
            m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[ T]00:00(?::00(?:\.0+)?)?)?$", raw_date)
            if m:
                raw_date = m.group(1)

        if amount is None or amount <= 0 or not (sender_name or receiver_name):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=requested_id,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="ZamZam Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=_txt(payload.get("reference")) or rec_id,
            amount=amount,
            currency=_txt(payload.get("currency")) or self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_acct,
            receiver_name=receiver_name,
            receiver_account=receiver_acct,
            transaction_date=raw_date,
            raw_status=_txt(payload.get("trn_DESCRIPTION")),
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        raw = reference.strip()
        if not self.validate_reference(raw):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=raw,
                error_code="invalid_format",
                message="Invalid ZamZam Bank numeric receipt ID.",
            )
        norm_id = raw.lstrip("0") or "0"
        url = self.config["api_url_template"].format(reference=norm_id)
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=norm_id,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"ZamZam Bank timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=norm_id,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"ZamZam Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("ZamZam HTTP %d id=%s elapsed=%.0fms", response.status_code, norm_id, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=norm_id,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on ZamZam Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=norm_id,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"ZamZam Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=norm_id,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from ZamZam Bank.",
                counts_as_provider_failure=True,
            )
        try:
            payload = response.json()
        except ValueError:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=norm_id,
                error_code="invalid_json",
                response_time_ms=elapsed_ms,
                message="ZamZam Bank did not return valid JSON.",
            )
        return self.parse_json(norm_id, payload, response_time_ms=elapsed_ms)
