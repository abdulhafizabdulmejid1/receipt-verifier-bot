from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)

_LABEL_MAP = {
    "sender_name": ("sender name", "payer name", "payer", "sender", "from"),
    "sender_account": ("sender ebirr no", "sender account", "payer account", "from account", "phone", "mobile", "phone number"),
    "receiver_name": ("receiver name", "beneficiary", "payee", "receiver", "to"),
    "receiver_account": ("receiver account/mobile", "receiver account", "to account", "payee account"),
    "amount": ("transferred amount", "transfer amount", "amount"),
    "transaction_date": ("transaction date", "date", "time"),
    "reference": ("receipt no", "transaction reference", "transaction id", "reference", "ref"),
    "raw_status": ("transaction status", "status"),
}


class EBIRRBaseConnector(ReceiptConnector):
    """Shared HTML receipt connector for the eBirr platform (`https://receipt.ebirr.com/{tenant}/{token}`).

    Supports eBirr partner banks: Nib, Ahadu, KAAFI, COOPay-eBirr (Coopbank), Wegagen, and legacy Siinqee.
    Always rebuilds the URL on the fixed `receipt.ebirr.com` host (prevents SSRF).
    """

    tenant: str | None = None
    input_mode = "link_only"
    input_note = "Send the receipt link."
    input_note_am = "የደረሰኝ ሊንኩን ይላኩ።"
    extra_field = None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = (text or "").strip()
        if not raw:
            return None
        m = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if m:
            tenant = self.tenant or m.group(1).lower()
            token = m.group(2) if m.lastindex and m.lastindex >= 2 else m.group(1)
            return f"{tenant}/{token}", {}
        if self.validate_reference(raw):
            return raw, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip(), flags=re.IGNORECASE))

    def matches_input(self, text: str) -> bool:
        return bool(re.search(self.config["url_regex"], (text or "").strip(), flags=re.IGNORECASE))

    def _parse_fields(self, html_text: str) -> dict[str, str]:
        soup = BeautifulSoup(html_text, "html.parser")
        found: dict[str, str] = {}

        def _record(label: str, val: str) -> None:
            norm = re.sub(r"\s+", " ", label).strip().rstrip(":.").lower()
            v = re.sub(r"\s+", " ", val).strip()
            if not norm or not v:
                return
            for field, aliases in _LABEL_MAP.items():
                if field in found:
                    continue
                if any(norm == a or a in norm for a in aliases):
                    found[field] = v
                    return

        for row in soup.find_all("tr"):
            cells = row.find_all(["td", "th"])
            if len(cells) >= 2:
                _record(cells[0].get_text(" ", strip=True), cells[1].get_text(" ", strip=True))
                if len(cells) >= 4:
                    _record(cells[2].get_text(" ", strip=True), cells[3].get_text(" ", strip=True))

        # Bilingual/grid layout fallback ("DATE:" / "RECEIPT NO:" / "Label: value")
        if not {"amount", "sender_name", "receiver_name"}.issubset(found.keys()):
            for el in soup.find_all(["div", "span", "p", "li", "dt"]):
                if el.find(["table", "tr"]):
                    continue
                txt = el.get_text(" ", strip=True)
                if ":" in txt and len(txt) <= 120:
                    lbl, val = txt.split(":", 1)
                    _record(lbl, val)
                elif len(txt) <= 50:
                    sib = el.find_next_sibling()
                    if sib is not None:
                        _record(txt, sib.get_text(" ", strip=True))
        return found

    def parse_html(self, reference: str, html_text: str, *, response_time_ms: float | None = None) -> VerificationResult:
        if not html_text or not html_text.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty HTML body from eBirr.",
            )

        low = html_text.lower()
        for phrase in self.config.get("not_found_phrases", []):
            if phrase.lower() in low:
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    message="Receipt not found on eBirr.",
                )

        fields = self._parse_fields(html_text)
        amount = parse_amount(fields.get("amount"))
        sender = fields.get("sender_name") or fields.get("sender_account")
        receiver = fields.get("receiver_name") or fields.get("receiver_account")
        tx_date = fields.get("transaction_date")
        ref_out = fields.get("reference") or reference

        if amount is None or amount <= 0 or not (sender or receiver) or not (tx_date or fields.get("reference")):
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message=f"eBirr HTML layout mismatch (found={sorted(fields.keys())}).",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=ref_out,
            amount=amount,
            currency=self.config.get("default_currency", "ETB"),
            sender_name=fields.get("sender_name"),
            sender_account=fields.get("sender_account"),
            receiver_name=fields.get("receiver_name"),
            receiver_account=fields.get("receiver_account"),
            transaction_date=tx_date,
            raw_status=fields.get("raw_status"),
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()
        if not self.validate_reference(ref) or "/" not in ref:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid eBirr receipt link format.",
            )
        tenant, token = ref.split("/", 1)
        url = self.config["receipt_url_template"].format(tenant=tenant.lower(), token=token)
        t0 = time.perf_counter()
        try:
            resp = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"eBirr timeout ({type(exc).__name__}).",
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
                message=f"eBirr connection error ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        if resp.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on eBirr.",
            )
        if resp.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{resp.status_code}",
                response_time_ms=elapsed_ms,
                message=f"eBirr returned HTTP {resp.status_code}.",
                counts_as_provider_failure=True,
            )
        return self.parse_html(ref, resp.text, response_time_ms=elapsed_ms)


class EBirrConnector(EBIRRBaseConnector):
    provider_id = "ebirr"
    display_name = "eBirr"
    display_name_am = "ኢ-ብር (eBirr)"
    short_label = "eBirr"
    short_label_am = "ኢ-ብር"
    input_example = "https://receipt.ebirr.com/<tenant>/<token>"
