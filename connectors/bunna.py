from __future__ import annotations

import base64
import logging
import re
import time
from typing import Any
from urllib.parse import quote, unquote

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _canonical_token(raw: str) -> str:
    t = unquote(raw.strip()).replace(" ", "+").replace("-", "+").replace("_", "/")
    rem = len(t) % 4
    if rem:
        t += "=" * (4 - rem)
    return t


def _valid_bunna_token(raw: str) -> str | None:
    if not raw or len(raw) > 1024:
        return None
    padded = _canonical_token(raw)
    if len(padded) % 4 != 0 or not re.fullmatch(r"[A-Za-z0-9+/]+={0,2}", padded):
        return None
    try:
        data = base64.b64decode(padded, validate=True)
    except Exception:
        return None
    if len(data) < 16 or len(data) > 256:
        return None
    if base64.b64encode(data).decode("ascii") != padded:
        return None
    return padded


class BunnaConnector(ReceiptConnector):
    """Connector for Bunna Bank public advice JSON endpoint.

    Requires the full receipt link/QR token (`online.bunnabanksc.com/receipt/#/...`).
    Exact schema verified from MIT 1RB/cheki reference.
    """

    provider_id = "bunna"
    display_name = "Bunna Bank"
    display_name_am = "ቡና ባንክ (Bunna)"
    input_mode = "link_only"
    short_label = "Bunna"
    short_label_am = "ቡና"
    input_example = "https://online.bunnabanksc.com/receipt/#/<token>"
    input_note = "Link only: paste the full Bunna receipt link from the customer's SMS or app."
    input_note_am = "ሊንክ ብቻ፡ ከደንበኛው SMS ወይም መተግበሪያ ሙሉ የቡና ባንክ ደረሰኝ ሊንክ ይለጥፉ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            tok = _valid_bunna_token(url_match.group(1))
            if tok:
                return tok, {}
        tok = _valid_bunna_token(raw)
        if tok:
            return tok, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return _valid_bunna_token(reference) is not None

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
                message="Empty or unexpected JSON from Bunna Bank.",
            )

        status = str(payload.get("status") or "").strip().upper()
        message = str(payload.get("message") or "").strip()

        if status == "FAILURE":
            # Bunna returns FAILURE for unknown tokens AND internal errors; never claim NOT FOUND as proof.
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=reference,
                error_code="upstream_error",
                response_time_ms=response_time_ms,
                suggest_receipt_link=True,
                message=f"Bunna Bank error: {message or 'FAILURE'}",
                counts_as_provider_failure=False,
            )

        if status != "SUCCESS":
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message=f"Unexpected Bunna Bank status: {status}",
            )

        row = payload.get("receipt")
        if not isinstance(row, dict):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Bunna Bank response missing receipt object.",
            )

        amount = parse_amount(row.get("amount"))
        sender_name = str(row.get("drAccountName") or "").strip() or None
        sender_account = str(row.get("drAccount") or "").strip() or None
        receiver_name = str(row.get("crAccountName") or "").strip() or None
        receiver_account = str(row.get("crAccount") or "").strip() or None
        ref_no = str(row.get("tranId") or "").strip() or reference
        raw_date = str(row.get("tranDate") or "").strip() or None
        if raw_date:
            m = re.match(r"^(\d{4}-\d{2}-\d{2})(?:[ T]00:00(?::00(?:\.0+)?)?)?$", raw_date)
            if m:
                raw_date = m.group(1)

        if amount is None or amount <= 0 or not (sender_name or receiver_name or sender_account or receiver_account):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Bunna Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=str(row.get("currency") or self.config.get("default_currency", "ETB")),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=raw_date,
            raw_status=str(row.get("typeOfService") or row.get("tranType") or "").strip() or None,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        token = _valid_bunna_token(reference)
        if not token:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=reference.strip(),
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid Bunna Bank receipt token. Paste the full receipt link or QR.",
            )
        url = self.config["api_url_template"].format(reference=quote(token, safe=""))
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16] + "...",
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
                reference=token[:16] + "...",
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"Bunna Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Bunna HTTP %d elapsed=%.0fms", response.status_code, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=token[:16] + "...",
                error_code="http_404",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=True,
                message="Receipt not found on Bunna Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16] + "...",
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Bunna Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16] + "...",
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
                reference=token[:16] + "...",
                error_code="invalid_json",
                response_time_ms=elapsed_ms,
                message="Bunna Bank did not return valid JSON.",
            )
        return self.parse_json(token, payload, response_time_ms=elapsed_ms)
