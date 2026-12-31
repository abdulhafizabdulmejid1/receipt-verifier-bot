from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class AwashConnector(ReceiptConnector):
    """Connector for Awash Bank / AwashPay public HTML receipt link."""

    provider_id = "awash"
    display_name = "Awash Bank"
    display_name_am = "አዋሽ ባንክ (Awash)"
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

    def _match_field(self, label_text: str) -> str | None:
        norm = re.sub(r"\s+", " ", label_text).strip().rstrip(":").lower()
        for field_name, aliases in self.config.get("field_labels", {}).items():
            for alias in aliases:
                if alias.lower() == norm or alias.lower() in norm:
                    return field_name
        return None

    def parse_html(self, reference: str, html: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not html or not html.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty HTML response from Awash Bank.",
            )
        low = html.lower()
        if any(p in low for p in self.config.get("not_found_phrases", [])):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=reference,
                error_code="not_found",
                response_time_ms=response_time_ms,
                message="Receipt not found on Awash Bank.",
            )

        soup = BeautifulSoup(html, "html.parser")
        extracted: dict[str, str] = {}
        for row in soup.select("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            label = cells[0].get_text(" ", strip=True)
            value = cells[1].get_text(" ", strip=True)
            field = self._match_field(label)
            if field and value and field not in extracted:
                extracted[field] = value

        amount = parse_amount(extracted.get("amount"))
        sender_name = extracted.get("sender_name")
        sender_account = extracted.get("sender_account")
        receiver_name = extracted.get("receiver_name")
        receiver_account = extracted.get("receiver_account")

        if amount is None or not (sender_name or sender_account) or not (receiver_name or receiver_account):
            logger.warning("Awash parser missing required fields for %s (found: %s)", reference, sorted(extracted.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Awash receipt page layout could not be parsed safely.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=reference,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=extracted.get("transaction_date"),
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
                message="Invalid Awash receipt link/token.",
            )
        # AwashPay's nginx returns 403 Forbidden if the path does not start with "-".
        path_ref = ref if ref.startswith("-") else f"-{ref}"
        url = self.config["receipt_url_template"].format(reference=path_ref)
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
                message=f"Awash request timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"Awash connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Awash HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Awash Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Awash returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Awash Bank.",
                counts_as_provider_failure=True,
            )
        return self.parse_html(ref, response.text, response_time_ms=elapsed_ms)
