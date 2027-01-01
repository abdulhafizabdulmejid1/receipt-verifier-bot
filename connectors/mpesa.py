from __future__ import annotations

import base64
import logging
import re
import time
from typing import Any
from urllib.parse import quote

import httpx

from services.pdf_utils import MAX_PDF_BYTES, extract_pdf_text

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)

_ETHIOPIC_RE = re.compile(r"[\u1200-\u139F\u2D80-\u2DDF\uAB00-\uAB2F]+")
_DATE_TIME_RE = re.compile(r"(\d{4}-\d{2}-\d{2})\s+(\d{2}:\d{2}(?::\d{2})?)")

_FIELD_LABELS: list[tuple[str, str]] = sorted(
    [
        ("PAYER NAME", "sender_name"),
        ("SENDER NAME", "sender_name"),
        ("BUYER NAME", "sender_name"),
        ("PAYER PHONE NUMBER", "sender_account"),
        ("SENDER NUMBER", "sender_account"),
        ("BUYER PHONE NUMBER", "sender_account"),
        ("RECEIVER NAME", "receiver_name"),
        ("RECEIVER BUSINESS NAME", "receiver_name"),
        ("RECEIVER NUMBER", "receiver_account"),
        ("RECEIVER ACCOUNT NUMBER", "receiver_account"),
        ("RECEIVER BUSINESS NUMBER", "receiver_account"),
        ("TRANSACTION ID", "reference"),
        ("SERVICE FEE", "service_fee"),
        ("+ 15% VAT", "vat"),
        ("DISCOUNT", "discount"),
        ("TOTAL AMOUNT IN WORDS", "stop"),
        ("TOTAL", "total"),
        ("PAYMENT METHOD", "stop"),
        ("TRANSACTION TYPE", "tx_type"),
        ("PAYMENT CHANNEL", "stop"),
        ("PAYMENT REASON", "stop"),
        ("TRANSACTION STATUS", "raw_status"),
        ("SETTLED AMOUNT", "receipt_header"),
        ("RECEIPT NO", "stop"),
        ("PAYMENT DATE", "stop"),
        ("BANK NAME", "stop"),
        ("TRANSACTION INFORMATION", "stop"),
        ("TRANSACTION DETAIL", "stop"),
        ("SCAN TO VERIFY", "stop"),
        ("THANK YOU", "stop"),
    ],
    key=lambda x: len(x[0]),
    reverse=True,
)


def _split_labels(line: str) -> list[tuple[str, str]]:
    upper = line.upper()
    hits: list[tuple[int, int, str]] = []
    for label, field in _FIELD_LABELS:
        start = 0
        while True:
            at = upper.find(label, start)
            if at == -1:
                break
            end = at + len(label)
            start = at + 1
            if at > 0 and upper[at - 1].isalnum() and label[0].isalnum():
                continue
            if end < len(upper) and upper[end].isalnum():
                continue
            hits.append((at, end, field))
    hits.sort(key=lambda h: (h[0], -h[1]))
    chosen: list[tuple[int, int, str]] = []
    last_end = -1
    for h in hits:
        if h[0] < last_end:
            continue
        chosen.append(h)
        last_end = h[1]
    out: list[tuple[str, str]] = []
    for i, (_, end, field) in enumerate(chosen):
        nxt = chosen[i + 1][0] if i + 1 < len(chosen) else len(line)
        val = line[end:nxt].strip(" /:|-\t")
        out.append((field, val))
    return out


class MPesaConnector(ReceiptConnector):
    """Connector for M-Pesa Ethiopia (Safaricom) PDF-in-JSON receipt endpoint."""

    provider_id = "mpesa"
    display_name = "M-Pesa Ethiopia"
    display_name_am = "ኤም-ፔሳ (M-Pesa)"
    input_mode = "link_or_id"
    short_label = "M-Pesa"
    short_label_am = "ኤም-ፔሳ"
    input_example = "https://m-pesabusiness.safaricom.et/api/receipt/getReceipt?trxNo=..."
    input_note = "Paste the receipt link (preferred) or the M-Pesa receipt/trxNo ID."
    input_note_am = "የደረሰኝ ሊንኩን (የሚመረጥ) ወይም የኤም-ፔሳ trxNo መለያ ቁጥሩን ይላኩ።"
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
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip().upper()))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], text.strip(), flags=re.IGNORECASE))

    def parse_pdf_text(self, reference: str, raw_text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        lines: list[str] = []
        for raw_line in raw_text.splitlines():
            cleaned = re.sub(r"\s+", " ", _ETHIOPIC_RE.sub(" ", raw_line)).strip()
            if cleaned:
                lines.append(cleaned)

        values: dict[str, str] = {}
        header_date: str | None = None
        header_settled: float | None = None
        header_ref: str | None = None

        for i, line in enumerate(lines):
            for field, val in _split_labels(line):
                if field == "stop":
                    continue
                if field == "receipt_header":
                    candidate_row = val or (lines[i + 1] if i + 1 < len(lines) else "")
                    dm = _DATE_TIME_RE.search(candidate_row)
                    if dm and header_date is None:
                        header_date = f"{dm.group(1)} {dm.group(2)}"
                        before = candidate_row[: dm.start()].replace(" ", "").upper()
                        if re.fullmatch(r"[A-Z0-9]{6,20}", before):
                            header_ref = before
                        header_settled = parse_amount(candidate_row[dm.end() :])
                    continue
                if val and val not in {"-", "---", "- - -", "null", "N/A"} and field not in values:
                    values[field] = val

        ref_no = (values.get("reference") or "").split()[0].upper() if values.get("reference") else (header_ref or reference)
        total = parse_amount(values.get("total"))
        amount = header_settled if (header_settled is not None and header_settled > 0) else total
        sender_name = values.get("sender_name")
        sender_account = values.get("sender_account")
        receiver_name = values.get("receiver_name")
        receiver_account = values.get("receiver_account")
        if header_date is None:
            dm = _DATE_TIME_RE.search(" ".join(lines))
            if dm:
                header_date = f"{dm.group(1)} {dm.group(2)}"

        if amount is None or amount <= 0 or not (sender_name or sender_account or receiver_name or receiver_account):
            logger.warning("M-Pesa PDF parser missing fields ref=%s found=%s", reference, sorted(values.keys()))
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="M-Pesa receipt PDF could not be parsed safely.",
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
            transaction_date=header_date,
            raw_status=values.get("raw_status") or values.get("tx_type"),
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    def parse_json(self, reference: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        if not isinstance(payload, dict) or not payload:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty or unexpected JSON response from M-Pesa.",
            )

        code = str(payload.get("responseCode", "")).strip()
        desc = str(payload.get("responseDescription", "")).strip()
        desc_low = desc.lower()

        if code in set(self.config.get("not_found_codes", [])) or any(
            p in desc_low for p in self.config.get("not_found_phrases", [])
        ):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=reference,
                error_code="not_found",
                response_time_ms=response_time_ms,
                message=desc or "M-Pesa receipt not found.",
            )

        if code != "0":
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=reference,
                error_code=f"code_{code or 'unknown'}",
                response_time_ms=response_time_ms,
                message=f"M-Pesa returned code {code}: {desc}",
                counts_as_provider_failure=True,
            )

        b64_raw = payload.get("base64Data")
        if not isinstance(b64_raw, str) or not b64_raw.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="missing_pdf",
                response_time_ms=response_time_ms,
                message="M-Pesa response did not contain base64Data PDF.",
            )

        try:
            pdf_bytes = base64.b64decode(re.sub(r"\s+", "", b64_raw), validate=True)
        except Exception:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="bad_base64",
                response_time_ms=response_time_ms,
                message="Invalid base64 PDF payload from M-Pesa.",
            )

        if len(pdf_bytes) > MAX_PDF_BYTES or not pdf_bytes.startswith(b"%PDF-"):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="not_pdf",
                response_time_ms=response_time_ms,
                message="Decoded M-Pesa payload was not a valid PDF.",
            )

        text = extract_pdf_text(pdf_bytes)
        if not text:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="pdf_empty",
                response_time_ms=response_time_ms,
                message="Could not extract text from M-Pesa PDF.",
            )
        return self.parse_pdf_text(reference, text, response_time_ms=response_time_ms)

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip().upper()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid M-Pesa reference format.",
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
                message=f"M-Pesa request timed out after {elapsed_ms / 1000:.1f}s.",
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
                message=f"M-Pesa connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("M-Pesa HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)
        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on M-Pesa.",
            )
        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"M-Pesa returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )
        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from M-Pesa.",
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
                message="M-Pesa endpoint did not return valid JSON.",
            )
        return self.parse_json(ref, payload, response_time_ms=elapsed_ms)
