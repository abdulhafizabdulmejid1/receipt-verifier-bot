from __future__ import annotations

import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from services.pdf_utils import extract_pdf_text

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)

_LABELS = [
    "Invoice No.:",
    "Payer name:",
    "Payer account no.:",
    "Payer TIN:",
    "Recipient name:",
    "Recipient account no.:",
    "Payment order number:",
    "Reference No:",
    "Transaction status:",
    "Settled Amount",
    "Service Charge",
    "VAT 15%",
    "Total Amount Paid",
    "Total amount in word:",
    "Payment reason:",
]


def _before_ethiopic(raw: str) -> str:
    out: list[str] = []
    for ch in raw:
        if 0x1200 <= ord(ch) <= 0x139F:
            break
        out.append(ch)
    return "".join(out).strip()


def _extract_fields(text: str) -> dict[str, str]:
    hits: list[tuple[str, int, int]] = []
    pos = 0
    for label in _LABELS:
        idx = text.find(label, pos)
        if idx == -1:
            continue
        hits.append((label, idx, idx + len(label)))
        pos = idx + len(label)
    out: dict[str, str] = {}
    for i, (label, _, end) in enumerate(hits):
        nxt = hits[i + 1][1] if i + 1 < len(hits) else len(text)
        raw = text[end : min(nxt, end + 800)]
        val = _before_ethiopic(raw)[:200].strip()
        if val:
            out[label] = val
    return out


def _etb_amount(val: str | None) -> float | None:
    if not val:
        return None
    at = val.find("ETB")
    return parse_amount(val[at + 3 :] if at != -1 else val)


def _split_account_bank(val: str | None) -> str | None:
    if not val:
        return None
    m = re.match(r"^([0-9*Xx]{4,30})", val.strip())
    return m.group(1) if m else val.strip()


class ZemenConnector(ReceiptConnector):
    """Connector for Zemen Bank public shared receipt PDF."""

    provider_id = "zemen"
    display_name = "Zemen Bank"
    display_name_am = "ዘመን ባንክ (Zemen)"
    input_mode = "link_only"
    short_label = "Zemen"
    short_label_am = "ዘመን"
    input_example = "https://share.zemenbank.com/ft/<24-char>/pdf"
    input_note = "Ask the customer for the full receipt link shared from Zemen Bank and paste it here."
    input_note_am = "ከዘመን ባንክ የተጋራውን ሙሉ የደረሰኝ ሊንክ ከደንበኛው ተቀብለው እዚህ ይለጥፉ።"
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

    def parse_pdf_text(self, lookup: str, raw_text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not raw_text or "Zemen Bank" not in raw_text:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=lookup,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Zemen Bank PDF layout unrecognized.",
            )

        v = _extract_fields(raw_text)
        ref_no = (v.get("Reference No:") or "").split()[0] if v.get("Reference No:") else ""
        expected_ref = lookup.replace(" ", "").upper()
        if len(expected_ref) > 16:
            expected_ref = expected_ref[-16:]

        amount = _etb_amount(v.get("Settled Amount"))
        sender_name = v.get("Payer name:")
        sender_account = v.get("Payer account no.:")
        receiver_name = v.get("Recipient name:")
        receiver_account = _split_account_bank(v.get("Recipient account no.:"))
        dm = re.search(r"Date\s{0,3}[:\u1361]\s{0,3}(\d{1,2}-[A-Za-z]{3}-\d{4})", raw_text[:2000])
        tx_date = dm.group(1) if dm else None

        if (
            not ref_no
            or ref_no.upper() != expected_ref
            or amount is None
            or amount <= 0
            or not (sender_name or receiver_name)
        ):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=lookup,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Zemen Bank PDF missing required fields or reference mismatch.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=tx_date,
            raw_status=v.get("Transaction status:"),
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
                suggest_receipt_link=True,
                message="Invalid Zemen Bank share token/URL.",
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
                message=f"Zemen Bank timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"Zemen Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Zemen HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=True,
                message="Transaction not found on Zemen Bank. Send the full share link or QR.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Zemen Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code == 200:
            ct = response.headers.get("content-type", "").lower()
            if "pdf" in ct or response.content.startswith(b"%PDF"):
                text = extract_pdf_text(response.content)
                if not text:
                    return VerificationResult(
                        status=VerificationStatus.CHANGED_PAGE,
                        provider=self.provider_id,
                        reference=ref,
                        error_code="pdf_empty",
                        response_time_ms=elapsed_ms,
                        message="Could not extract text from Zemen Bank PDF.",
                    )
                return self.parse_pdf_text(ref, text, response_time_ms=elapsed_ms)
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref,
                error_code="schema_changed",
                response_time_ms=elapsed_ms,
                message="Unexpected Zemen Bank response format.",
            )
        return VerificationResult(
            status=VerificationStatus.PROVIDER_ERROR,
            provider=self.provider_id,
            reference=ref,
            error_code=f"http_{response.status_code}",
            response_time_ms=elapsed_ms,
            message=f"Unexpected HTTP {response.status_code} from Zemen Bank.",
            counts_as_provider_failure=True,
        )
