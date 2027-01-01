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


class AbayConnector(ReceiptConnector):
    """Connector for Abay Bank public HTML receipt page (`abaymobile.com.et/info/{token}`)."""

    provider_id = "abay"
    display_name = "Abay Bank"
    display_name_am = "አባይ ባንክ (Abay)"
    input_mode = "link_only"
    short_label = "Abay"
    short_label_am = "አባይ"
    input_example = "https://abaymobile.com.et/info/<27-char>"
    input_note = "Link only: paste the full Abay share link containing the 27-character token."
    input_note_am = "ሊንክ ብቻ፡ ባለ 27 ቁምፊ ቶከን ያለውን ሙሉ የአባይ ባንክ ሊንክ ይለጥፉ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            return url_match.group(1).upper(), {}
        candidate = re.sub(r"\s+", "", raw).upper()
        if self.validate_reference(candidate):
            return candidate, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], re.sub(r"\s+", "", reference).upper()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def parse_html(self, token: str, html: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if "Abay Bank" not in html or "Transaction Details" not in html:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=token,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Abay Bank receipt HTML layout unrecognized.",
            )

        start = html.find("Transaction Details")
        end = html.find("</table>", start)
        block = html[start : end + 8 if end != -1 else start + 25_000]
        soup = BeautifulSoup(block, "html.parser")
        fields: dict[str, str] = {}
        for row in soup.find_all("tr"):
            cells = [c.get_text(" ", strip=True) for c in row.find_all(["td", "th"])]
            cells = [c for c in cells if c]
            if len(cells) != 2:
                continue
            key = re.sub(r"[^a-z0-9%]", "", cells[0].lower())
            if key and key not in fields:
                fields[key] = cells[1][:200]

        ref_no = re.sub(r"\s+", "", fields.get("referenceno", "")).upper()
        if not ref_no or ref_no != token[:16].upper():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=token,
                error_code="reference_mismatch",
                response_time_ms=response_time_ms,
                message="Abay Bank receipt reference did not match link token.",
            )

        amount = parse_amount(fields.get("amount"))
        sender_name = fields.get("payername")
        receiver_name = fields.get("receivername")
        if amount is None or amount <= 0 or not (sender_name or receiver_name):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref_no,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Abay Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=fields.get("payeraccount"),
            receiver_name=receiver_name,
            receiver_account=fields.get("receiveraccount"),
            transaction_date=fields.get("date"),
            raw_status=fields.get("type"),
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        token = re.sub(r"\s+", "", reference).upper()
        if not self.validate_reference(token):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=token,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Abay Bank requires the full abaymobile.com.et/info/... link (27-char token).",
            )
        url = self.config["receipt_url_template"].format(reference=quote(token, safe=""))
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16],
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"Abay Bank timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16],
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"Abay Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Abay HTTP %d elapsed=%.0fms", response.status_code, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=token[:16],
                error_code="http_404",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=True,
                message="Receipt not found on Abay Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16],
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Abay Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=token[:16],
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Abay Bank.",
                counts_as_provider_failure=True,
            )
        return self.parse_html(token, response.text, response_time_ms=elapsed_ms)
