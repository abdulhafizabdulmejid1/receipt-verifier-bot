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

_LABELS = sorted(
    [
        "Reference No",
        "Payer Account",
        "Payer Name",
        "Transaction Date",
        "Currency",
        "Transaction Description",
        "Receiver Account",
        "Receiver Name",
        "Transferred Amount",
        "Charge Amount",
        "VAT Amount",
        "Disaster Fund",
        "Total Amount",
        "Amount in Words",
        "Amount",
        "Transaction Details",
        "Customer Information",
        "Company Address & Other Information",
        "Customer Name",
        "Customer Phone",
        "VAT Registration No",
        "Address Line",
        "Address",
        "Region",
        "City",
        "TIN",
        "Branch",
        "Phone",
        "Email",
        "Website",
    ],
    key=len,
    reverse=True,
)
_LABEL_RE = re.compile(r"(?<![a-z])(" + "|".join(re.escape(x) for x in _LABELS) + r")")


def _val(v: str | None) -> str | None:
    if v is None:
        return None
    s = re.sub(r"\s+", " ", v.lstrip(" :")).strip()
    if not s or re.fullmatch(r"-+|null|n/?a", s, flags=re.IGNORECASE):
        return None
    return s


class SiinqeeConnector(ReceiptConnector):
    """Connector for Siinqee Bank public HTML/PDF receipt page.

    Siinqee references are CASE-SENSITIVE and links have limited opens (~5x),
    so retries are disabled (`max_retries=0`) to avoid burning opens.
    """

    provider_id = "siinqee"
    display_name = "Siinqee Bank"
    display_name_am = "ሲንቄ ባንክ (Siinqee)"
    input_mode = "link_or_id"
    short_label = "Siinqee"
    short_label_am = "ሲንቄ"
    input_example = "https://receipts.siinqeebank.com:871/generate/<16-char>"
    input_note = "Send the receipt link or the exact code with its original upper and lower case letters (Siinqee links can only be opened a few times)."
    input_note_am = "የደረሰኝ ሊንኩን ወይም ኮዱን አቢይ እና ትንሽ ፊደላቱን ሳይቀይሩ ይላኩ (የሲንቄ ሊንክ ጥቂት ጊዜ ብቻ ነው የሚከፈተው)።"
    extra_field = None

    def __init__(self, **kwargs: Any):
        kwargs["max_retries"] = 0
        kwargs.pop("enable_legacy_endpoint", None)
        super().__init__(**kwargs)

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None
        url_match = re.search(self.config["url_regex"], raw)
        if url_match:
            return url_match.group(1), {}  # preserve exact case!
        if self.validate_reference(raw):
            return raw, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip()))

    def parse_text(self, reference: str, text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not text or not re.search(r"transaction\s+is\s+successful", text, flags=re.IGNORECASE):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="unconfirmed",
                response_time_ms=response_time_ms,
                message="Siinqee Bank page did not confirm 'Transaction is successful'.",
            )

        matches = list(_LABEL_RE.finditer(text[:50_000]))
        fields: dict[str, str] = {}
        for i, m in enumerate(matches):
            lbl = m.group(1)
            end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
            if lbl not in fields:
                v = _val(text[m.end() : end])
                if v:
                    fields[lbl] = v

        ref_no = (fields.get("Reference No") or "").split()[0] if fields.get("Reference No") else ""
        if not ref_no or ref_no != reference:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="reference_mismatch",
                response_time_ms=response_time_ms,
                message="Siinqee Bank receipt reference did not match requested reference.",
            )

        amount = parse_amount(fields.get("Transferred Amount") or fields.get("Amount"))
        sender_name = fields.get("Payer Name")
        receiver_name = fields.get("Receiver Name")
        if amount is None or amount <= 0 or not (sender_name or receiver_name):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref_no,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Siinqee Bank receipt missing required fields.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_no,
            amount=amount,
            currency=fields.get("Currency") or self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=fields.get("Payer Account"),
            receiver_name=receiver_name,
            receiver_account=fields.get("Receiver Account"),
            transaction_date=fields.get("Transaction Date"),
            raw_status=fields.get("Transaction Description") or "Successful",
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()  # case-sensitive!
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Siinqee Bank reference (case-sensitive 16 chars).",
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
                message=f"Siinqee Bank timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"Siinqee Bank connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Siinqee HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Siinqee Bank.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Siinqee Bank returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Siinqee Bank.",
                counts_as_provider_failure=True,
            )

        if response.content.startswith(b"%PDF"):
            txt = extract_pdf_text(response.content)
        else:
            soup = BeautifulSoup(response.text, "html.parser")
            for tag in soup(["script", "style"]):
                tag.decompose()
            txt = soup.get_text("\n")
        return self.parse_text(ref, txt, response_time_ms=elapsed_ms)
