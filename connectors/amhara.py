from __future__ import annotations

import logging
import re
import time
from datetime import datetime
from typing import Any
from urllib.parse import quote

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _clean_text(v: Any) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str):
        s = re.sub(r"\s+", " ", v).strip()
        if not s or s.lower() == "null":
            return None
        return s[:120]
    return None


def _party_name(*candidates: Any) -> str | None:
    for c in candidates:
        t = _clean_text(c)
        if t and not re.match(r"^A2A\s+Transfer\b", t, flags=re.IGNORECASE):
            return t
    return None


def _party_account(*candidates: Any) -> str | None:
    for c in candidates:
        s = _clean_text(c)
        if not s:
            continue
        s = s.replace(" ", "")
        # Skip internal settlement accounts like "ETB0000000000000".
        if re.fullmatch(r"[A-Z]{3}\d+", s, flags=re.IGNORECASE):
            continue
        return s
    return None


def _format_amhara_date(date_time: Any, booking_date: Any) -> str | None:
    dt = _clean_text(date_time) or ""
    m = re.fullmatch(r"(\d{2})(\d{2})(\d{2})(\d{2})(\d{2})", dt)
    if m:
        y, mo, d, h, mi = 2000 + int(m.group(1)), int(m.group(2)), int(m.group(3)), int(m.group(4)), int(m.group(5))
        try:
            datetime(y, mo, d, h, mi)
            return f"{y}-{m.group(2)}-{m.group(3)} {m.group(4)}:{m.group(5)}"
        except ValueError:
            pass
    bd = _clean_text(booking_date) or ""
    b = re.fullmatch(r"(\d{4})(\d{2})(\d{2})", bd)
    if b:
        try:
            datetime(int(b.group(1)), int(b.group(2)), int(b.group(3)))
            return f"{b.group(1)}-{b.group(2)}-{b.group(3)}"
        except ValueError:
            pass
    return None


class AmharaConnector(ReceiptConnector):
    """Connector for Amhara Bank public JSON receipt endpoint."""

    provider_id = "amhara"
    display_name = "Amhara Bank"
    display_name_am = "አማራ ባንክ (Amhara)"
    input_mode = "link_or_id"
    short_label = "Amhara"
    short_label_am = "አማራ"
    input_example = "https://receipt.amharabank.com.et/?trx=FT..."
    input_note = "Paste the receipt link (preferred) or the FT reference (FT + 5 digits + 5 characters)."
    input_note_am = "የደረሰኝ ሊንኩን (የሚመረጥ) ወይም የFT መለያ ቁጥሩን ይላኩ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return re.sub(r"[\s-]+", "", url_match.group(1)).upper(), {}
        candidate = re.sub(r"[\s-]+", "", raw).upper()
        if self.validate_reference(candidate):
            return candidate, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], re.sub(r"[\s-]+", "", reference).upper()))

    def matches_input(self, text: str) -> bool:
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
            if re.fullmatch(r"invalid input\.?", msg, flags=re.IGNORECASE):
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    message=msg,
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

        if payload.get("status") is not True or not isinstance(payload.get("data"), dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Amhara Bank receipt JSON missing valid status/data.",
            )

        row = payload["data"]
        echoed_ref = re.sub(r"\s+", "", str(row.get("transactionReference") or "")).upper()
        if not echoed_ref or echoed_ref != reference.upper():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="reference_mismatch",
                response_time_ms=response_time_ms,
                message="Amhara Bank returned a different transaction reference.",
            )

        rec_status = (_clean_text(row.get("status")) or "").upper()
        if rec_status != "MAT":
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=echoed_ref,
                raw_status=rec_status or None,
                error_code="unknown_status",
                response_time_ms=response_time_ms,
                message=f"Unrecognized Amhara Bank status: {rec_status or 'missing'}.",
            )

        amount = parse_amount(row.get("amount"))
        sender_name = _party_name(row.get("sendorName"), row.get("debitorName"))
        sender_account = _party_account(row.get("sendorAccount"), row.get("debitAccount"))
        receiver_name = _party_name(row.get("receiverName"), row.get("creditorName"))
        # Amhara Bank's own API spells this key "reveiverAccount".
        receiver_account = _party_account(row.get("reveiverAccount"), row.get("receiverAccount"), row.get("creditAccountId"))

        if amount is None or amount <= 0 or not (sender_name or receiver_name or sender_account or receiver_account):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=echoed_ref,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Amhara Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=echoed_ref,
            amount=amount,
            currency=_clean_text(row.get("currencyId")) or self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=_format_amhara_date(row.get("dateTime"), row.get("bookingDate")),
            raw_status=_clean_text(row.get("transactionDesc")) or rec_status,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = re.sub(r"[\s-]+", "", reference).upper()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Amhara Bank FT reference format (e.g. FT26250AB1CD).",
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
        if response.status_code in {400, 500}:
            try:
                body = response.json()
            except ValueError:
                body = None
            if isinstance(body, dict) and body.get("status") is False:
                return self.parse_json(ref, body, response_time_ms=elapsed_ms)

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
