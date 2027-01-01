from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _html_to_lines(html: str) -> list[str]:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    raw_text = soup.get_text("\n")
    return [line.strip() for line in raw_text.splitlines() if line.strip()]


def _find_value(lines: list[str], label: str, start_index: int = 0) -> str | None:
    lower_label = label.lower()
    # Pass 1: exact label line -> next line
    for i in range(start_index, len(lines)):
        low = lines[i].strip().lower()
        if low in {lower_label, f"{lower_label}:", f"{lower_label}="}:
            j = i + 1
            if j < len(lines) and lines[j] == ":":
                j += 1
            if j < len(lines):
                return lines[j]

    # Pass 2: label: value on the same line
    pat = re.compile(re.escape(label) + r"\s*[:=]\s*(.+)$", re.IGNORECASE)
    for i in range(start_index, len(lines)):
        m = pat.search(lines[i])
        if m:
            return m.group(1).strip()

    # Pass 3: label without trailing words -> next line
    tail_pat = re.compile(r"^.*?" + re.escape(label), re.IGNORECASE)
    for i in range(start_index, len(lines)):
        if lower_label in lines[i].lower():
            remainder = tail_pat.sub("", lines[i]).strip().lower()
            if remainder and not remainder.startswith(":"):
                continue
            j = i + 1
            if j < len(lines) and lines[j] == ":":
                j += 1
            if j < len(lines):
                return lines[j]
    return None


class AwashConnector(ReceiptConnector):
    """Connector for Awash Bank / AwashPay public HTML receipt link.

    AwashPay URLs carry a two-part share token (`-{BASE36}-{COUNTER}`) from the SMS/QR.
    The visible numeric Transaction ID printed on the mobile app screen is NOT that token
    and cannot look up a receipt directly.
    """

    provider_id = "awash"
    display_name = "Awash Bank"
    display_name_am = "አዋሽ ባንክ (Awash)"
    input_mode = "link_only"
    short_label = "Awash"
    short_label_am = "አዋሽ"
    input_example = "https://awashpay.awashbank.com:8225/-<base36>-<counter>"
    input_note = "Link only: the SMS/app share link carries a required counter token. A bare numeric Transaction ID will not work."
    input_note_am = "ሊንክ ብቻ፡ ከSMS/መተግበሪያው የሚመጣው ሙሉ የደረሰኝ ሊንክ የግድ ያስፈልጋል። ቁጥሩ ብቻውን አይሰራም።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1).lstrip("-"), {}
        cleaned = raw.lstrip("-")
        if self.validate_reference(cleaned):
            return cleaned, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip().lstrip("-")))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def _is_bare_numeric_id(self, ref: str) -> bool:
        return ref.isdigit()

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
                suggest_receipt_link=True,
                message="Receipt not found on Awash Bank.",
            )

        lines = _html_to_lines(html)
        sender_name = _find_value(lines, "Sender Name") or _find_value(lines, "Customer Name")
        sender_account = (
            _find_value(lines, "Sender Account")
            or _find_value(lines, "Source Account")
            or _find_value(lines, "Account No")
        )
        receiver_name = (
            _find_value(lines, "Receiver Name")
            or _find_value(lines, "Beneficiary name")
            or _find_value(lines, "Merchant")
            or _find_value(lines, "Recipient")
        )
        receiver_account = (
            _find_value(lines, "Receiver Account")
            or _find_value(lines, "Beneficiary Account")
            or _find_value(lines, "Till Number")
            or _find_value(lines, "Recipient")
            or _find_value(lines, "Phone Number")
        )
        tx_date = _find_value(lines, "Transaction Date") or _find_value(lines, "Transaction Time")
        tx_id = _find_value(lines, "Transaction ID") or reference
        tx_type = _find_value(lines, "Transaction Type") or _find_value(lines, "Transaction type")
        amount = parse_amount(_find_value(lines, "Amount"))

        if (
            amount is None
            or amount <= 0
            or not sender_name
            or not sender_account
            or not (receiver_name or receiver_account)
            or not tx_date
        ):
            logger.warning("Awash parser missing required fields ref=%s len=%d", reference, len(html))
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
            reference=tx_id,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=tx_date,
            raw_status=tx_type,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip().lstrip("-")
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid Awash receipt link/token.",
            )

        # Bare numeric Transaction IDs (e.g. 261227100913336) cannot open AwashPay receipts;
        # guide the seller honestly without wasting a request that always returns "Invalid receipt id".
        if self._is_bare_numeric_id(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="token_required",
                suggest_receipt_link=True,
                message="Awash requires the full SMS share link (awashpay.awashbank.com:8225/-...-...); numeric ID alone cannot be verified.",
            )

        # AwashPay's nginx requires the leading "-" on every share token.
        url = self.config["receipt_url_template"].format(reference=quote(ref, safe="-_"))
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
                suggest_receipt_link=True,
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
                suggest_receipt_link=True,
                message=f"Unexpected HTTP {response.status_code} from Awash Bank.",
                counts_as_provider_failure=True,
            )
        return self.parse_html(ref, response.text, response_time_ms=elapsed_ms)
