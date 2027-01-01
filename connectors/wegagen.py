from __future__ import annotations

import logging
import re
import time
from datetime import datetime, timedelta, timezone
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)

_NOT_FOUND_TEXT = "Transaction not found in Daily or History"


def _addis_date(raw: Any) -> str | None:
    if not isinstance(raw, str) or not raw.strip():
        return None
    s = raw.strip()
    if s.endswith("Z"):
        s = s[:-1] + "+00:00"
    elif not re.search(r"[+-]\d{2}:?\d{2}$", s):
        s = s + "+00:00"
    try:
        dt = datetime.fromisoformat(s).astimezone(timezone(timedelta(hours=3)))
        return dt.strftime("%Y-%m-%d")
    except ValueError:
        return None


def _clean_account(v: Any) -> str | None:
    if not isinstance(v, str):
        return None
    s = v.strip()
    if not s or s == "Not_required" or s == "---" or s.upper() == "NULL":
        return None
    return s


class WegagenConnector(ReceiptConnector):
    """Connector for Wegagen Bank public JSON receipt endpoint."""

    provider_id = "wegagen"
    display_name = "Wegagen Bank"
    display_name_am = "ወጋገን ባንክ (Wegagen)"
    input_mode = "link_only"
    short_label = "Wegagen"
    short_label_am = "ወጋገን"
    input_example = "https://transinfo.wegagenbanksc.com.et:8183/?id=<24-char>"
    input_note = "Ask the customer for the full Wegagen receipt link from their SMS or app."
    input_note_am = "ከSMS ወይም ከመተግበሪያው የተገኘውን ሙሉ የወጋገን ባንክ ሊንክ ይለጥፉ።"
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
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def parse_response(self, share_id: str, text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        body = text.strip()
        if body.startswith(_NOT_FOUND_TEXT) or body.startswith(f'"{_NOT_FOUND_TEXT}'):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=share_id,
                error_code="not_found",
                response_time_ms=response_time_ms,
                suggest_receipt_link=True,
                message="Transaction not found on Wegagen Bank.",
            )
        try:
            import json

            row = json.loads(body)
        except ValueError:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=share_id,
                error_code="invalid_json",
                response_time_ms=response_time_ms,
                message="Wegagen Bank did not return valid JSON.",
            )
        if not isinstance(row, dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=share_id,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Unexpected JSON format from Wegagen Bank.",
            )

        ref_no = str(row.get("trnRefNo") or "").strip()
        if not ref_no or not share_id.upper().startswith(ref_no.upper()):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=share_id,
                error_code="reference_mismatch",
                response_time_ms=response_time_ms,
                message="Wegagen Bank response reference did not match requested share ID.",
            )

        amount = parse_amount(row.get("txnAmount"))
        sender_name = str(row.get("sender_name") or "").strip() or None
        receiver_name = str(row.get("receiver_name") or "").strip() or None
        if amount is None or amount <= 0 or not (sender_name or receiver_name):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref_no,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Wegagen Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=str(row.get("currency") or self.config.get("default_currency", "ETB")),
            sender_name=sender_name,
            sender_account=_clean_account(row.get("sender_account")),
            receiver_name=receiver_name,
            receiver_account=_clean_account(row.get("receiver_account")),
            transaction_date=_addis_date(row.get("trnDt")),
            raw_status=str(row.get("paymentMethod") or "").strip() or None,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        share_id = reference.strip().upper()
        if not self.validate_reference(share_id):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=share_id,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Wegagen needs the 24-character share ID or full share link.",
            )
        url = self.config["api_url_template"].format(reference=share_id)
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=share_id,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"Wegagen Bank timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=share_id,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"Wegagen Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Wegagen HTTP %d elapsed=%.0fms", response.status_code, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=share_id,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=True,
                message="Receipt not found on Wegagen Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=share_id,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Wegagen Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=share_id,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Wegagen Bank.",
                counts_as_provider_failure=True,
            )
        return self.parse_response(share_id, response.text, response_time_ms=elapsed_ms)
