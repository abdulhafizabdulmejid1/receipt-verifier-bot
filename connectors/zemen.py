from __future__ import annotations

import logging
import re
import time
from typing import Any

import httpx

from .base import ReceiptConnector, VerificationResult, VerificationStatus

logger = logging.getLogger(__name__)


class ZemenConnector(ReceiptConnector):
    """Connector for Zemen Bank public shared receipt link.

    Invalid tokens return explicit HTTP 404 JSON (verified live).
    Valid links serve a PDF — until a real redacted PDF layout is verified and parsed,
    a 200 PDF response safely returns CHANGED PAGE (never a false VALID).
    """

    provider_id = "zemen"
    display_name = "Zemen Bank"
    display_name_am = "ዘመን ባንክ (Zemen)"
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

    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        ref = reference.strip()
        if not self.validate_reference(ref):
            return VerificationResult(
                status=VerificationStatus.NOT_FOUND,
                provider=self.provider_id,
                reference=ref,
                error_code="invalid_format",
                message="Invalid Zemen Bank share token/URL.",
            )
        url = self.config["api_url_template"].format(reference=ref)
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
                message="Transaction not found on Zemen Bank.",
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
                return VerificationResult(
                    status=VerificationStatus.CHANGED_PAGE,
                    provider=self.provider_id,
                    reference=ref,
                    error_code="pdf_parser_pending",
                    response_time_ms=elapsed_ms,
                    message="Zemen Bank receipt PDF exists, but PDF parsing needs a real redacted sample.",
                )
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
