from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx
from bs4 import BeautifulSoup

from services.pdf_utils import extract_pdf_text

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)

_LABELS = [
    "Sender Name:",
    "Sender Account Number:",
    "Transaction Channel:",
    "Service Type:",
    "Narrative:",
    "Receiver Name:",
    "Beneficiary Bank Name:",
    "Institution Name:",
    "Instituton Name:",
    "Receiver Account Number:",
    "Transaction Reference:",
    "Transfer Reference:",
    "Transaction Date:",
    "Transaction Amount",
    "Service Charge",
    "Excise Tax (15%):",
    "DRRF Fee",
    "VAT (15%):",
    "Penalty Fee",
    "Income Tax Fee",
    "Tax",
    "Interest Fee",
    "Stamp Duty",
    "Discount Amount",
    "Total",
]


def _flatten_html(html: str) -> str:
    soup = BeautifulSoup(html, "html.parser")
    for tag in soup(["script", "style"]):
        tag.decompose()
    return re.sub(r"\s+", " ", soup.get_text(" ")).strip()


class DashenConnector(ReceiptConnector):
    """Connector for Dashen Bank public receipt page (`receipts.dashenbanksc.com`)."""

    provider_id = "dashen"
    display_name = "Dashen Bank"
    display_name_am = "ዳሸን ባንክ (Dashen)"
    input_mode = "link_or_id"
    short_label = "Dashen"
    short_label_am = "ዳሸን"
    input_example = "https://receipts.dashenbanksc.com/receipt/B22W..."
    input_note = "Paste the receipt link (preferred) or the FT reference (not the longer Transfer Reference)."
    input_note_am = "የደረሰኝ ሊንኩን (የሚመረጥ) ወይም የFT መለያ ቁጥሩን ይላኩ (ረጅሙን Transfer Reference አይደለም)።"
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

    def parse_text(self, reference: str, text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not text or "Dashen Bank" not in text:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Dashen Bank receipt layout unrecognized.",
            )

        found = sorted(
            [(label, text.find(label)) for label in _LABELS if text.find(label) != -1],
            key=lambda x: x[1],
        )
        values: dict[str, str] = {}
        for i, (label, idx) in enumerate(found):
            v_start = idx + len(label)
            v_end = len(text)
            for j in range(i + 1, len(found)):
                if found[j][1] >= v_start:
                    v_end = found[j][1]
                    break
            values[label] = text[v_start:v_end].strip()

        amount_raw = values.get("Transaction Amount", "")
        etb_idx = amount_raw.find("ETB")
        amount = parse_amount(amount_raw[etb_idx + 3 :]) if etb_idx != -1 else None
        sender_name = values.get("Sender Name:")
        receiver_name = values.get("Receiver Name:")
        ref_no = values.get("Transaction Reference:") or reference

        date_raw = values.get("Transaction Date:")
        tx_date = None
        if date_raw:
            dm = re.search(
                r"[A-Z][a-z]{2}\s+\d{1,2},\s+\d{4},?\s+\d{1,2}:\d{2}:\d{2}\s*(?:am|pm)",
                date_raw,
                flags=re.IGNORECASE,
            )
            tx_date = dm.group(0) if dm else date_raw

        if amount is None or amount <= 0 or not sender_name or not receiver_name or not values.get("Transaction Reference:"):
            logger.warning("Dashen parser missing required fields ref=%s keys=%s", reference, sorted(values.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Dashen Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=values.get("Sender Account Number:"),
            receiver_name=receiver_name,
            receiver_account=values.get("Receiver Account Number:"),
            transaction_date=tx_date,
            raw_status=values.get("Service Type:"),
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
                message="Invalid Dashen Bank FT Ref format.",
            )
        url = self.config["receipt_url_template"].format(reference=quote(ref, safe=""))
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
                message=f"Dashen Bank timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"Dashen Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Dashen HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code in {400, 404}:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message="Dashen Bank has no receipt for this reference (use the FT Ref).",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Dashen Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Dashen Bank.",
                counts_as_provider_failure=True,
            )

        if response.content.startswith(b"%PDF"):
            txt = extract_pdf_text(response.content)
        else:
            txt = _flatten_html(response.text)
        return self.parse_text(ref, txt, response_time_ms=elapsed_ms)
