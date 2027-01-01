from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _text(v: Any) -> str | None:
    if isinstance(v, (int, float)) and not isinstance(v, bool):
        return str(v)
    if isinstance(v, str):
        s = v.strip()
        return s or None
    return None


class BoAConnector(ReceiptConnector):
    """Connector for Bank of Abyssinia (BoA) public onlineSlip JSON endpoint.

    Uses the full slip link (`/slip/?trx=...`) or BoA QR code (which supplies the
    reference + last 5 digits automatically so the seller never has to guess them).
    """

    provider_id = "boa"
    display_name = "Bank of Abyssinia"
    display_name_am = "አቢሲኒያ ባንክ (BoA)"
    input_mode = "link_only"
    short_label = "BoA"
    short_label_am = "አቢሲኒያ"
    input_example = "https://cs.bankofabyssinia.com/slip/?trx=FT...<last5>"
    input_note = "Link only: paste the full slip link (it includes the FT reference plus the last 5 account digits). A bare FT code alone is not enough."
    input_note_am = "ሊንክ ብቻ፡ ሙሉ የደረሰኝ ሊንኩን ይለጥፉ (FT ቁጥር + የመጨረሻ 5 የሂሳብ አሃዞችን ይይዛል)። FT ቁጥሩ ብቻውን አይሰራም።"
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
        return bool(re.search(self.config["slip_url_regex"], text.strip(), flags=re.IGNORECASE))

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
        if str(row.get("Payer's Name") or "").strip().lower() == "invalid reference number":
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=reference,
                error_code="not_found",
                response_time_ms=response_time_ms,
                suggest_receipt_link=True,
                message="Invalid or unknown Bank of Abyssinia reference number.",
            )

        sender_name = _text(row.get("Source Account Name")) or _text(row.get("Payer's Name"))
        sender_account = _text(row.get("Source Account"))
        receiver_name = _text(row.get("Receiver's Name"))
        receiver_account = _text(row.get("Receiver's Account"))
        amount = parse_amount(_text(row.get("Transferred Amount")))
        currency = _text(row.get("currency")) or self.config.get("default_currency", "ETB")
        tx_date = _text(row.get("Transaction Date"))
        ref_no = _text(row.get("Transaction Reference")) or reference
        tx_type = _text(row.get("Transaction Type"))

        if amount is None or amount <= 0 or not (sender_name or sender_account or receiver_name or receiver_account):
            logger.warning("BoA parser missing required fields ref=%s keys=%s", reference, sorted(row.keys()))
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
            currency=currency,
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=tx_date,
            raw_status=tx_type,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def _fetch_once(self, ref: str, suffix: str) -> VerificationResult:
        url = self.config["api_url_template"].format(reference=quote(ref, safe=""), suffix=suffix)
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
                suggest_receipt_link=True,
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

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip().upper()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid BoA reference format.",
            )

        suffixes: list[str] = []
        if extra:
            for key in ("account_last5", "alt_account_last5"):
                val = re.sub(r"\D", "", str(extra.get(key) or ""))[-5:]
                if len(val) == 5 and val not in suffixes:
                    suffixes.append(val)
        if not suffixes:
            suffixes.append("")

        last_res: VerificationResult | None = None
        for suffix in suffixes:
            res = await self._fetch_once(ref, suffix)
            last_res = res
            if res.status != VerificationStatus.NOT_FOUND:
                return res
        assert last_res is not None
        return last_res
