from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from services.pdf_utils import extract_pdf_text

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


def _normalize_phone(raw_phone: str) -> str | None:
    digits = re.sub(r"\D", "", raw_phone or "")
    if len(digits) == 12 and digits.startswith("251") and digits[3] in {"7", "9"}:
        return digits
    if len(digits) == 10 and digits.startswith("0") and digits[1] in {"7", "9"}:
        return f"251{digits[1:]}"
    if len(digits) == 9 and digits[0] in {"7", "9"}:
        return f"251{digits}"
    return None


def _split_party(val: str | None) -> tuple[str | None, str | None]:
    if not val:
        return None, None
    s = val.strip()
    m = re.match(r"^(\+?[\d*Xx]{6,20})\s*-\s*(.+)$", s)
    if m:
        return m.group(2).strip(), m.group(1).strip()
    if re.fullmatch(r"[\d*Xx+\s]+", s):
        return None, s
    return s, None


class CBEBirrConnector(ReceiptConnector):
    """Connector for CBE Birr receipt PDF links (`https://cbepay1.cbe.com.et/aureceipt?TID=...&PH=...`).

    Link-only so sellers never have to ask for or type the payer's phone number separately.
    """

    provider_id = "cbebirr"
    display_name = "CBE Birr"
    display_name_am = "ሲቢኢ ብር (CBE Birr)"
    input_mode = "link_only"
    short_label = "CBE Birr"
    short_label_am = "CBE Birr"
    input_example = "https://cbepay1.cbe.com.et/aureceipt?TID=<REF>&PH=<PHONE>"
    input_note = "Send the receipt link."
    input_note_am = "የደረሰኝ ሊንኩን ይላኩ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = (text or "").strip()
        if not raw:
            return None
        m = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if m:
            tid, raw_ph = m.group(1).upper(), m.group(2)
            ph = _normalize_phone(raw_ph)
            return (f"{tid}|{ph}", {}) if ph else None
        mr = re.search(self.config["url_regex_rev"], raw, flags=re.IGNORECASE)
        if mr:
            raw_ph, tid = mr.group(1), mr.group(2).upper()
            ph = _normalize_phone(raw_ph)
            return (f"{tid}|{ph}", {}) if ph else None
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip(), flags=re.IGNORECASE))

    def matches_input(self, text: str) -> bool:
        raw = (text or "").strip()
        return bool(
            re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
            or re.search(self.config["url_regex_rev"], raw, flags=re.IGNORECASE)
        )

    def has_receipt_url(self, text: str) -> bool:
        return self.matches_input(text)

    def parse_pdf_text(self, tid: str, text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not text or not text.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=tid,
                error_code="empty_pdf",
                response_time_ms=response_time_ms,
                message="Could not extract text from CBE Birr PDF.",
            )

        def _find(pattern: str) -> str | None:
            m = re.search(pattern, text, flags=re.IGNORECASE)
            return m.group(1).strip() if m else None

        status_raw = _find(r"Transaction\s+Status\s*[:\-]?\s*([A-Za-z ]{3,30})")
        if status_raw and any(b in status_raw.lower() for b in ("fail", "cancel", "revers", "reject")):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=tid,
                raw_status=status_raw,
                error_code="tx_failed",
                response_time_ms=response_time_ms,
                message=f"Transaction status is {status_raw}.",
            )

        debit = _find(r"Debit\s+Account\s*[:\-]?\s*(.+?)(?:\n|Credit\s+Account|$)")
        credit = _find(r"Credit\s+Account\s*[:\-]?\s*(.+?)(?:\n|Receiver\s+Name|$)")
        receiver_field = _find(r"Receiver\s+Name\s*[:\-]?\s*(.+?)(?:\n|Order\s+ID|Transaction|$)")
        tx_date = _find(r"Transaction\s+Date\s*[:\-]?\s*([0-9/\-: ]{6,25}(?:AM|PM)?)")
        amt_raw = _find(r"(?:Total\s+Paid\s+Amount|Paid\s+amount|Amount)\s*[:\-]?\s*(?:ETB\s*)?([0-9,]+\.\d{2})")
        amount = parse_amount(amt_raw)
        ref_out = _find(r"Receipt\s+Number\s*[:\-]?\s*([A-Z0-9]{8,16})") or tid

        sender_name, sender_acct = _split_party(debit)
        rec_name, rec_acct = _split_party(credit)
        if receiver_field and not rec_name:
            rec_name = receiver_field

        if amount is None or amount <= 0 or not (sender_name or sender_acct) or not (rec_name or rec_acct):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=tid,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="CBE Birr PDF layout mismatch.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_out,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=sender_name,
            sender_account=sender_acct,
            receiver_name=rec_name,
            receiver_account=rec_acct,
            transaction_date=tx_date,
            raw_status=status_raw,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()
        if not self.validate_reference(ref) or "|" not in ref:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid CBE Birr link format.",
            )
        tid, phone = ref.split("|", 1)
        url = self.config["receipt_url_template"].format(tid=tid, phone=phone)
        t0 = time.perf_counter()
        try:
            resp = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=tid,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"CBE Birr timeout ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=tid,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"CBE Birr connection error ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        if resp.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=tid,
                error_code=f"http_{resp.status_code}",
                response_time_ms=elapsed_ms,
                message=f"CBE Birr returned HTTP {resp.status_code}.",
                counts_as_provider_failure=True,
            )

        # CBE Birr returns an empty Telerik ReportViewer HTML shell when TID/PH does not match.
        if not resp.content.startswith(b"%PDF"):
            body_low = (resp.text or "").lower()
            if "reportviewer" in body_low or "telerik" in body_low or "receipt not found" in body_low:
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=tid,
                    error_code="not_found",
                    response_time_ms=elapsed_ms,
                    message="Receipt not found on CBE Birr.",
                )
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=tid,
                error_code="unexpected_content",
                response_time_ms=elapsed_ms,
                message="CBE Birr did not return a PDF receipt.",
            )

        pdf_text = extract_pdf_text(resp.content)
        return self.parse_pdf_text(tid, pdf_text, response_time_ms=elapsed_ms)
