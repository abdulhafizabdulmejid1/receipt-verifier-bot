from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx
from bs4 import BeautifulSoup

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class TelebirrConnector(ReceiptConnector):
    """Connector for Ethio Telecom Telebirr public HTML receipt page."""

    provider_id = "telebirr"
    display_name = "Telebirr"
    display_name_am = "ቴሌብር (Telebirr)"
    input_mode = "link_or_id"
    short_label = "Telebirr"
    short_label_am = "ቴሌብር"
    input_example = "https://transactioninfo.ethiotelecom.et/receipt/DLQ86J2P4M"
    input_note = "Paste the receipt link (preferred) or the 10-character transaction number (e.g. DLQ86J2P4M)."
    input_note_am = "የደረሰኝ ሊንኩን (የሚመረጥ) ወይም 10 ቁምፊ ያለውን መለያ ቁጥር (ለምሳሌ DLQ86J2P4M) ይላኩ።"
    extra_field = None

    def _extract_sms_reference(self, raw: str) -> str | None:
        pattern = self.config.get("sms_reference_regex")
        if not pattern:
            return None
        for match in re.finditer(pattern, raw, flags=re.IGNORECASE):
            candidate = match.group(1).upper()
            # Require at least one letter and one digit to avoid false positives in free text.
            if re.fullmatch(r"(?=[A-Z0-9]*[A-Z])(?=[A-Z0-9]*[0-9])[A-Z0-9]{8,16}", candidate):
                return candidate
        return None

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
        sms_ref = self._extract_sms_reference(raw)
        if sms_ref is not None:
            return sms_ref, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip().upper()))

    def matches_input(self, text: str) -> bool:
        raw = text.strip()
        if not raw:
            return False
        if re.search(self.config["url_regex"], raw, flags=re.IGNORECASE):
            return True
        if re.fullmatch(self.config["autodetect_regex"], raw.upper()):
            return True
        return self._extract_sms_reference(raw) is not None

    def _normalize_label(self, text: str) -> str:
        return re.sub(r"\s+", " ", text).strip().rstrip(":").lower()

    def _match_field_scored(self, label_text: str) -> tuple[str, int] | None:
        """Return (field_name, rank) where lower rank = higher priority, rejecting excluded terms."""
        norm = self._normalize_label(label_text)
        if not norm:
            return None
        field_labels: dict[str, list[str]] = self.config.get("field_labels", {})
        excludes: dict[str, list[str]] = self.config.get("field_exclude_terms", {})
        best: tuple[str, int] | None = None

        for field_name, aliases in field_labels.items():
            bad_terms = [self._normalize_label(x) for x in excludes.get(field_name, [])]
            if any(b and b in norm for b in bad_terms):
                continue
            for idx, alias in enumerate(aliases):
                alias_norm = self._normalize_label(alias)
                if not alias_norm:
                    continue
                if norm == alias_norm:
                    rank = idx * 2  # exact match beats substring match at same alias priority
                elif alias_norm in norm:
                    rank = idx * 2 + 1
                else:
                    continue
                if best is None or rank < best[1]:
                    best = (field_name, rank)
        return best

    def _match_field(self, label_text: str) -> str | None:
        hit = self._match_field_scored(label_text)
        return hit[0] if hit is not None else None

    def _record_best(
        self,
        best: dict[str, tuple[str, int]],
        field_name: str,
        rank: int,
        value: str,
    ) -> None:
        val = value.strip()
        if not val:
            return
        # For amount, avoid letting a 0.00 row beat a positive amount.
        if field_name == "amount":
            parsed = parse_amount(val)
            if parsed is None:
                return
            effective_rank = rank + (1000 if parsed <= 0 else 0)
        else:
            effective_rank = rank
        prev = best.get(field_name)
        if prev is None or effective_rank < prev[1]:
            best[field_name] = (val, effective_rank)

    def _extract_table_pairs(self, soup: BeautifulSoup) -> dict[str, str]:
        """Extract fields with priority ranking from vertical, horizontal, and div/span layouts."""
        best: dict[str, tuple[str, int]] = {}
        rows = soup.select(self.config.get("table_row_selector", "tr"))

        # Pass 1: Vertical key-value pairs (handles 2-col, 4-col, and label-at-i / value-at-i+1)
        for row in rows:
            cells = row.find_all(["td", "th"], recursive=False)
            if not cells:
                cells = row.find_all(["td", "th"])
            if len(cells) < 2:
                continue
            i = 0
            while i + 1 < len(cells):
                label_text = cells[i].get_text(" ", strip=True)
                value_text = cells[i + 1].get_text(" ", strip=True)
                hit = self._match_field_scored(label_text)
                if hit and value_text and self._match_field_scored(value_text) is None:
                    self._record_best(best, hit[0], hit[1], value_text)
                    i += 2
                    continue
                i += 1

        # Pass 2: Horizontal invoice-details tables (header row above value row)
        for table in soup.find_all("table"):
            t_rows = table.find_all("tr")
            for idx in range(len(t_rows) - 1):
                header_cells = t_rows[idx].find_all(["th", "td"], recursive=False)
                value_cells = t_rows[idx + 1].find_all(["td", "th"], recursive=False)
                if len(header_cells) < 2 or len(value_cells) != len(header_cells):
                    continue
                matched_headers = [self._match_field_scored(c.get_text(" ", strip=True)) for c in header_cells]
                if sum(1 for m in matched_headers if m) < 2:
                    continue
                for hit, val_cell in zip(matched_headers, value_cells):
                    if hit is None:
                        continue
                    val_text = val_cell.get_text(" ", strip=True)
                    if val_text:
                        self._record_best(best, hit[0], hit[1], val_text)

        # Pass 3: Fallback for modern div/span/p label-value layouts (lower priority than tables)
        if not {"amount", "sender_name", "receiver_name"}.issubset(best.keys()):
            for el in soup.find_all(["td", "th", "div", "span", "label", "strong", "b", "p", "dt"]):
                if el.find(["table", "tr"]):
                    continue
                txt = el.get_text(" ", strip=True)
                if not txt or len(txt) > 90:
                    continue
                hit = self._match_field_scored(txt)
                if not hit:
                    continue
                field_name, rank = hit
                if field_name in best:
                    continue
                # Case A: "Label: Value" inside same element
                if ":" in txt:
                    _, after = txt.split(":", 1)
                    after = after.strip()
                    if after and len(after) <= 120:
                        self._record_best(best, field_name, rank + 50, after)
                        continue
                # Case B: Value lives in the next sibling element
                sib = el.find_next_sibling()
                if sib is not None:
                    sib_txt = sib.get_text(" ", strip=True)
                    if sib_txt and len(sib_txt) <= 120 and self._match_field_scored(sib_txt) is None:
                        self._record_best(best, field_name, rank + 50, sib_txt)

        return {k: v[0] for k, v in best.items()}

    def parse_html(self, reference: str, html: str, *, response_time_ms: float | None = None) -> VerificationResult:
        """Parse Telebirr HTML receipt. Never returns VALID unless required fields are present."""
        if not html or not html.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty HTML response received from Telebirr.",
            )

        lower_html = html.lower()
        for phrase in self.config.get("not_found_phrases", []):
            if phrase.lower() in lower_html:
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    message="Receipt not found on Telebirr.",
                )

        soup = BeautifulSoup(html, "html.parser")
        extracted = self._extract_table_pairs(soup)

        amount = parse_amount(extracted.get("amount"))
        sender_name = extracted.get("sender_name")
        sender_account = extracted.get("sender_account")
        receiver_name = extracted.get("receiver_name")
        receiver_account = extracted.get("receiver_account")
        raw_status = extracted.get("raw_status")
        tx_date = extracted.get("transaction_date")

        has_sender = bool(sender_name or sender_account)
        has_receiver = bool(receiver_name or receiver_account)
        if amount is None or amount <= 0 or not has_sender or not has_receiver:
            title_txt = soup.title.get_text(" ", strip=True)[:60] if soup.title else ""
            tr_count = len(soup.find_all("tr"))
            has_captcha = "captcha" in lower_html or "recaptcha" in lower_html or "turnstile" in lower_html
            logger.warning(
                "Telebirr parser missing required fields ref=%s len=%d title=%r tr=%d captcha=%s found=%s",
                reference,
                len(html),
                title_txt,
                tr_count,
                has_captcha,
                sorted(extracted.keys()),
            )
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message=(
                    f"Telebirr layout mismatch (len={len(html)}, tr={tr_count}, "
                    f"captcha={has_captcha}, found={sorted(extracted.keys())})."
                ),
            )

        if raw_status:
            st_low = raw_status.strip().lower()
            if any(bad in st_low for bad in self.config.get("failed_statuses", [])):
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    raw_status=raw_status,
                    error_code="tx_failed",
                    response_time_ms=response_time_ms,
                    message=f"Transaction status is {raw_status}.",
                )
            completed = self.config.get("completed_statuses", [])
            if completed and not any(ok in st_low for ok in completed):
                return VerificationResult(
                    status=VerificationStatus.CHANGED_PAGE,
                    provider=self.provider_id,
                    reference=reference,
                    raw_status=raw_status,
                    error_code="unknown_status",
                    response_time_ms=response_time_ms,
                    message=f"Unrecognized transaction status: {raw_status}.",
                )

        currency = self.config.get("default_currency", "ETB")
        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=reference,
            amount=amount,
            currency=currency,
            sender_name=sender_name,
            sender_account=sender_account,
            receiver_name=receiver_name,
            receiver_account=receiver_account,
            transaction_date=tx_date,
            raw_status=raw_status,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip().upper()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Telebirr reference format.",
            )

        url = self.config["receipt_url_template"].format(reference=ref)
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(url)
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.warning("Telebirr timeout ref=%s elapsed=%.0fms err=%s", ref, elapsed_ms, type(exc).__name__)
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                message=f"Telebirr request timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.warning("Telebirr transport error ref=%s elapsed=%.0fms err=%s", ref, elapsed_ms, type(exc).__name__)
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                message=f"Telebirr connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("Telebirr HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)

        if response.status_code == 404:
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="http_404",
                response_time_ms=elapsed_ms,
                message="Receipt not found on Telebirr.",
            )

        if response.status_code == 429:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="rate_limited",
                response_time_ms=elapsed_ms,
                message="Telebirr rate-limited requests (HTTP 429).",
                counts_as_provider_failure=False,
            )

        if response.status_code >= 500:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Telebirr returned HTTP {response.status_code}.",
                counts_as_provider_failure=True,
            )

        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                message=f"Unexpected HTTP {response.status_code} from Telebirr.",
                counts_as_provider_failure=True,
            )

        return self.parse_html(ref, response.text, response_time_ms=elapsed_ms)
