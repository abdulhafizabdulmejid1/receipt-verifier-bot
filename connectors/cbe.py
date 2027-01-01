from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus, parse_amount

logger = logging.getLogger(__name__)


class CBEConnector(ReceiptConnector):
    """Connector for Commercial Bank of Ethiopia (CBE).

    Uses CBE's official receipt viewer JSON endpoint:
        GET https://mbreciept.cbe.com.et/api/receipt/{reference}

    Schema verified directly from CBE's live frontend bundle (`LoI3fl8i.js`):
        payment.{payer, payerAccount, receiver, receiverAccount, dateTime,
                 referenceNo, amount, status, thirdPartyStatus, statusDesc,
                 otherBank, merchant, billPayment}

    Sellers are NEVER asked to type account digits they cannot know.
    If the user pastes a full receipt URL, the reference and any suffix are extracted automatically.
    """

    provider_id = "cbe"
    display_name = "CBE"
    display_name_am = "የኢትዮጵያ ንግድ ባንክ (CBE)"
    input_mode = "link_only"
    short_label = "CBE"
    short_label_am = "CBE"
    input_example = "https://mbreciept.cbe.com.et/<ReceiptID>"
    input_note = "Link only: ask the customer to share the full receipt link from the CBE app. A bare FT code alone usually returns HTTP 502 (the legacy PDF page needs the last 8 digits of the receiving account)."
    input_note_am = "ሊንክ ብቻ፡ ደንበኛው ከCBE መተግበሪያው ሙሉ የደረሰኝ ሊንኩን እንዲልክልዎት ይጠይቁና እዚህ ይለጥፉ። አጭር FT ቁጥር ብቻውን አብዛኛውን ጊዜ 502 ይመልሳል።"
    extra_field = None  # Never prompt seller for customer account digits.

    def __init__(self, *, enable_legacy_endpoint: bool = False, **kwargs: Any):
        super().__init__(**kwargs)
        self.enable_legacy_endpoint = enable_legacy_endpoint

    def _extract_url_id(self, raw: str) -> tuple[str, dict[str, str]] | None:
        # 1. Legacy apps.cbe.com.et URL (may embed FT + last 8 account digits in ?id=...)
        legacy_match = re.search(self.config["legacy_url_regex"], raw, flags=re.IGNORECASE)
        if legacy_match:
            ref = legacy_match.group(1).upper()
            extra: dict[str, str] = {}
            if legacy_match.group(2):
                extra["account_last8"] = legacy_match.group(2)
            return ref, extra

        # 2. Modern mbreciept.cbe.com.et URL variant with ?id=... (any parameter order)
        query_pat = self.config.get("query_url_regex")
        if query_pat:
            q_match = re.search(query_pat, raw, flags=re.IGNORECASE)
            if q_match:
                return q_match.group(1), {}

        # 3. Modern mbreciept.cbe.com.et/<RECEIPT_ID> or /api/receipt/<RECEIPT_ID> (preserve exact case)
        url_match = re.search(self.config["url_regex"], raw, flags=re.IGNORECASE)
        if url_match:
            token = url_match.group(1)
            if token.lower() not in {"api", "receipt", "_nuxt"}:
                return token, {}
        return None

    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        raw = text.strip()
        if not raw:
            return None

        url_hit = self._extract_url_id(raw)
        if url_hit is not None:
            return url_hit

        # 4. Combined FT reference + 8 account digits (if already pasted together)
        combined = re.fullmatch(self.config["ft_with_account_regex"], raw.upper())
        if combined:
            return combined.group(1), {"account_last8": combined.group(2)}

        # 5. Raw FT reference
        upper = raw.upper()
        if re.fullmatch(self.config["ft_reference_regex"], upper):
            return upper, {}

        # 6. Forwarded CBE SMS containing an FT reference without another bank's URL
        if "http://" not in raw.lower() and "https://" not in raw.lower():
            sms_ft = re.search(r"\b(FT[A-Z0-9]{8,14})\b", raw, flags=re.IGNORECASE)
            if sms_ft:
                candidate = sms_ft.group(1).upper()
                if re.search(r"\d", candidate[2:]):
                    return candidate, {}

        # 7. Direct receipt ID token (when user selected CBE)
        if self.validate_reference(raw):
            return raw, {}
        return None

    def validate_reference(self, reference: str) -> bool:
        return bool(re.fullmatch(self.config["reference_regex"], reference.strip()))

    def matches_input(self, text: str) -> bool:
        raw = text.strip()
        if not raw:
            return False
        if self._extract_url_id(raw) is not None:
            return True
        upper = raw.upper()
        if re.fullmatch(self.config["ft_reference_regex"], upper):
            return True
        if re.fullmatch(self.config["ft_with_account_regex"], upper):
            return True
        if "http://" not in raw.lower() and "https://" not in raw.lower():
            sms_ft = re.search(r"\b(FT[A-Z0-9]{8,14})\b", raw, flags=re.IGNORECASE)
            if sms_ft and re.search(r"\d", sms_ft.group(1)[2:]):
                return True
        return False

    def needs_extra_field(self, reference: str, extra: dict[str, Any] | None = None) -> bool:
        # Fix 1: Never ask the seller for account digits they cannot know.
        return False

    def _is_explicit_not_found_payload(self, payload: Any) -> bool:
        """True ONLY when the JSON body explicitly says the receipt does not exist."""
        if not isinstance(payload, dict):
            return False
        text = " ".join(
            str(payload.get(k, "") or "") for k in ("statusMessage", "message", "errorMessage")
        ).lower()
        return any(msg in text for msg in self.config.get("not_found_messages", []))

    def _pick_field(self, obj: dict[str, Any], field_name: str) -> Any:
        candidates: list[str] = self.config.get("json_fields", {}).get(field_name, [])
        lower_map = {k.lower(): v for k, v in obj.items()}
        for key in candidates:
            if key in obj and obj[key] not in (None, ""):
                return obj[key]
            lk = key.lower()
            if lk in lower_map and lower_map[lk] not in (None, ""):
                return lower_map[lk]
        return None

    def _unwrap_payment(self, payload: Any) -> dict[str, Any] | None:
        if not isinstance(payload, dict):
            return None
        # Real CBE response shape verified from LoI3fl8i.js: top-level {"payment": {...}, "customer": {...}}
        if isinstance(payload.get("payment"), dict):
            return payload["payment"]
        # Also handle wrapped {"data": {"payment": {...}}} or flat {"data": {...}}
        data = payload.get("data")
        if isinstance(data, dict):
            if isinstance(data.get("payment"), dict):
                return data["payment"]
            return data
        for env_key in self.config.get("envelope_keys", []):
            nested = payload.get(env_key)
            if isinstance(nested, dict):
                return nested
        return payload

    def _is_empty_like(self, value: Any) -> bool:
        if value is None:
            return True
        s = str(value).strip().lower()
        return s in {"", "null", "none"}

    def _extract_receiver_fallback(self, payment: dict[str, Any]) -> tuple[str | None, str | None]:
        """Handle merchant, interbank (otherBank), and billPayment receipts from LoI3fl8i.js."""
        for spec in self.config.get("nested_receiver_fallbacks", []):
            nested = payment.get(spec["object"])
            if not isinstance(nested, dict):
                continue
            name = nested.get(spec["name"])
            acct = nested.get(spec["account"])
            if not self._is_empty_like(name) or not self._is_empty_like(acct):
                return (
                    str(name).strip() if not self._is_empty_like(name) else None,
                    str(acct).strip() if not self._is_empty_like(acct) else None,
                )
        return None, None

    def _evaluate_cbe_status(self, payment: dict[str, Any]) -> tuple[str, str | None]:
        """Match CBE frontend's exact status logic from LoI3fl8i.js."""
        third_party = str(payment.get("thirdPartyStatus") or "").strip()
        status = str(payment.get("status") or payment.get("transactionStatus") or "").strip()
        status_desc = str(payment.get("statusDesc") or "").strip()
        display_status = status_desc or third_party or status or None

        if third_party:
            tp_up = third_party.upper()
            if tp_up == "SUCCESS":
                return "completed", display_status
            return "failed", display_status

        if status:
            st_up = status.upper()
            if st_up in {s.upper() for s in self.config.get("failed_statuses", [])}:
                return "failed", display_status
            if st_up in {s.upper() for s in self.config.get("completed_statuses", [])}:
                return "completed", display_status
            return "unknown", display_status

        if status_desc and status_desc.upper() == "FAILURE":
            return "failed", display_status

        # Per CBE's own LoI3fl8i.js: empty status without failure markers means completed receipt.
        return "completed", display_status

    def parse_json(self, reference: str, payload: Any, *, response_time_ms: float | None = None) -> VerificationResult:
        """Parse JSON from `mbreciept.cbe.com.et/api/receipt/{ref}`.

        Never returns VALID unless amount, sender, and receiver are present and parseable.
        Never returns NOT FOUND for unknown/error payloads.
        """
        if not isinstance(payload, dict) or not payload:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="empty_body",
                response_time_ms=response_time_ms,
                message="Empty or unexpected JSON response from CBE.",
            )

        if payload.get("error") is True:
            if self._is_explicit_not_found_payload(payload):
                return VerificationResult(
                    status=VerificationStatus.NOT_FOUND,
                    provider=self.provider_id,
                    reference=reference,
                    error_code="not_found",
                    response_time_ms=response_time_ms,
                    suggest_receipt_link=bool(re.fullmatch(self.config["ft_reference_regex"], reference.upper())),
                    message="Receipt not found on CBE.",
                )
            status_code = payload.get("statusCode")
            err_msg = str(payload.get("statusMessage") or payload.get("message") or "Upstream error")
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=reference,
                error_code=f"http_{status_code}" if status_code else "upstream_error",
                response_time_ms=response_time_ms,
                suggest_receipt_link=bool(re.fullmatch(self.config["ft_reference_regex"], reference.upper())),
                message=f"CBE error ({status_code}): {err_msg}",
                counts_as_provider_failure=True,
            )

        payment = self._unwrap_payment(payload)
        if payment is None:
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="Unexpected JSON structure from CBE.",
            )

        amount_raw = self._pick_field(payment, "amount")
        amount = parse_amount(amount_raw)
        currency_raw = self._pick_field(payment, "currency")
        if self._is_empty_like(currency_raw) and isinstance(amount_raw, str):
            cur_m = re.search(r"\b(ETB|USD|EUR|GBP)\b", amount_raw, flags=re.IGNORECASE)
            if cur_m:
                currency_raw = cur_m.group(1).upper()
        currency = str(currency_raw).strip().upper() if not self._is_empty_like(currency_raw) else self.config.get("default_currency", "ETB")
        sender_name = self._pick_field(payment, "sender_name")
        sender_account = self._pick_field(payment, "sender_account")
        receiver_name = self._pick_field(payment, "receiver_name")
        receiver_account = self._pick_field(payment, "receiver_account")
        tx_date = self._pick_field(payment, "transaction_date")
        ref_no = self._pick_field(payment, "reference")

        if self._is_empty_like(receiver_name) and self._is_empty_like(receiver_account):
            fb_name, fb_acct = self._extract_receiver_fallback(payment)
            receiver_name = receiver_name if not self._is_empty_like(receiver_name) else fb_name
            receiver_account = receiver_account if not self._is_empty_like(receiver_account) else fb_acct

        has_sender = (not self._is_empty_like(sender_name)) or (not self._is_empty_like(sender_account))
        has_receiver = (not self._is_empty_like(receiver_name)) or (not self._is_empty_like(receiver_account))

        state, display_status = self._evaluate_cbe_status(payment)
        if state == "failed":
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=str(ref_no or reference).strip(),
                raw_status=display_status,
                error_code="tx_failed",
                response_time_ms=response_time_ms,
                message=f"Transaction failed ({display_status}).",
            )

        if amount is None or amount <= 0 or not has_sender or not has_receiver or self._is_empty_like(tx_date):
            logger.warning(
                "CBE parser missing required fields for %s (keys: %s)",
                reference,
                sorted(payment.keys()),
            )
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=reference,
                error_code="schema_changed",
                response_time_ms=response_time_ms,
                message="CBE receipt JSON schema changed or missing required fields.",
            )

        if state == "unknown":
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=str(ref_no or reference).strip(),
                raw_status=display_status,
                error_code="unknown_status",
                response_time_ms=response_time_ms,
                message=f"Unrecognized CBE transaction status: {display_status}.",
            )

        return VerificationResult(
            status=VerificationStatus.VALID,
            provider=self.provider_id,
            reference=str(ref_no or reference).strip(),
            amount=amount,
            currency=currency,
            sender_name=str(sender_name).strip() if not self._is_empty_like(sender_name) else None,
            sender_account=str(sender_account).strip() if not self._is_empty_like(sender_account) else None,
            receiver_name=str(receiver_name).strip() if not self._is_empty_like(receiver_name) else None,
            receiver_account=str(receiver_account).strip() if not self._is_empty_like(receiver_account) else None,
            transaction_date=str(tx_date).strip() if not self._is_empty_like(tx_date) else None,
            raw_status=display_status,
            response_time_ms=response_time_ms,
        ).with_masked_accounts()

    def _should_retry_response(self, response: httpx.Response) -> bool:
        if response.status_code == 502:
            try:
                body = response.json()
                msg = str(body.get("statusMessage") or body.get("message") or "").lower()
                if "could not retrieve the transaction" in msg:
                    return False  # CBE returns this immediately for old/unknown IDs; don't waste a retry.
            except ValueError:
                pass
        return response.status_code in {500, 502, 503, 504}

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()
        is_ft = bool(re.fullmatch(self.config["ft_reference_regex"], ref.upper()))
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                suggest_receipt_link=True,
                message="Invalid CBE reference format.",
            )

        api_url = self.config["api_url_template"].format(reference=ref)
        t0 = time.perf_counter()
        try:
            response = await self.fetch_with_retries(
                api_url,
                headers={"Referer": self.config["viewer_url_template"].format(reference=ref)},
                should_retry_response=self._should_retry_response,
            )
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
        except httpx.TimeoutException as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.warning("CBE timeout ref=%s elapsed=%.0fms err=%s", ref, elapsed_ms, type(exc).__name__)
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="timeout",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=is_ft,
                message=f"CBE request timed out after {elapsed_ms / 1000:.1f}s.",
                counts_as_provider_failure=True,
            )
        except httpx.TransportError as exc:
            elapsed_ms = (time.perf_counter() - t0) * 1000.0
            logger.warning("CBE transport error ref=%s elapsed=%.0fms err=%s", ref, elapsed_ms, type(exc).__name__)
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="connect_error",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=is_ft,
                message=f"CBE connection failed ({type(exc).__name__}).",
                counts_as_provider_failure=True,
            )

        logger.info("CBE HTTP %d ref=%s elapsed=%.0fms", response.status_code, ref, elapsed_ms)

        # Fix 2: Only HTTP 404 / 400 (CBE's own LoI3fl8i.js contract) means NOT FOUND.
        if response.status_code in set(self.config.get("not_found_http_statuses", [400, 404])):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=is_ft,
                message=f"CBE explicitly reported receipt not found (HTTP {response.status_code}).",
            )

        if response.status_code == 429:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code="rate_limited",
                response_time_ms=elapsed_ms,
                message="CBE rate-limited requests (HTTP 429).",
                counts_as_provider_failure=False,
            )

        # Fix 2: 502/503/500/504 are PROVIDER ERROR — NEVER NOT FOUND!
        if response.status_code >= 500:
            err_detail = f"HTTP {response.status_code}"
            err_code = f"http_{response.status_code}"
            counts_failure = True
            try:
                body = response.json()
                if isinstance(body, dict):
                    msg = str(body.get("statusMessage") or body.get("message") or "")
                    if msg:
                        err_detail = f"HTTP {response.status_code}: {msg}"
                    if response.status_code == 502 and "could not retrieve the transaction" in msg.lower():
                        # CBE sends this same 502 for old receipts (>~1 day) & bare/unknown IDs;
                        # keep honest PROVIDER ERROR, show link tip, and don't trip circuit breaker DOWN.
                        err_code = "cbe_not_returned"
                        counts_failure = False
            except ValueError:
                pass
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=err_code,
                response_time_ms=elapsed_ms,
                suggest_receipt_link=True,
                message=err_detail,
                counts_as_provider_failure=counts_failure,
            )

        if response.status_code != 200:
            return VerificationResult(
                status=VerificationStatus.PROVIDER_ERROR,
                provider=self.provider_id,
                reference=ref,
                error_code=f"http_{response.status_code}",
                response_time_ms=elapsed_ms,
                suggest_receipt_link=is_ft,
                message=f"Unexpected HTTP {response.status_code} from CBE.",
                counts_as_provider_failure=True,
            )

        if not response.text or not response.text.strip():
            return VerificationResult(
                status=VerificationStatus.CHANGED_PAGE,
                provider=self.provider_id,
                reference=ref,
                error_code="empty_body",
                response_time_ms=elapsed_ms,
                message="CBE returned an empty body (HTTP 200).",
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
                message="CBE receipt endpoint did not return valid JSON.",
            )

        return self.parse_json(ref, payload, response_time_ms=elapsed_ms)
