from __future__ import annotations

import asyncio
import json
import logging
import re
from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Callable

import httpx

from services.masking import mask_account

logger = logging.getLogger(__name__)

CONFIGS_DIR = Path(__file__).resolve().parent / "configs"


class VerificationStatus:
    VALID = "VALID"
    NOT_FOUND = "NOT FOUND"
    MISMATCH = "MISMATCH"
    PROVIDER_ERROR = "PROVIDER ERROR"
    PROVIDER_DOWN = "PROVIDER DOWN"
    CHANGED_PAGE = "CHANGED PAGE"


@dataclass(frozen=True)
class ExtraFieldSpec:
    """Describes an optional/conditional extra input field required by a provider."""

    name: str
    prompt_key: str
    validation_regex: str
    error_key: str
    allow_skip: bool = True


@dataclass
class VerificationResult:
    """Unified verification response returned by every provider connector."""

    status: str
    provider: str
    reference: str
    amount: float | None = None
    currency: str | None = "ETB"
    sender_name: str | None = None
    sender_account: str | None = None
    receiver_name: str | None = None
    receiver_account: str | None = None
    transaction_date: str | None = None
    raw_status: str | None = None
    message: str | None = None
    error_code: str | None = None  # e.g. "timeout", "http_502", "connect_error", "rate_limited", "empty_body"
    response_time_ms: float | None = None
    suggest_receipt_link: bool = False
    from_cache: bool = False
    is_duplicate: bool = False
    duplicate_first_seen: str | None = None
    mismatches: list[tuple[str, str, str]] = field(default_factory=list)
    counts_as_provider_failure: bool = False

    def with_masked_accounts(self) -> "VerificationResult":
        self.sender_account = mask_account(self.sender_account) or None
        self.receiver_account = mask_account(self.receiver_account) or None
        return self


def parse_amount(raw: Any) -> float | None:
    """Parse monetary amounts like '1,250.50 Birr', 'ETB 500', '999.00', or 1250.5."""
    if raw is None or isinstance(raw, bool):
        return None
    if isinstance(raw, (int, float)):
        val = float(raw)
        return val if val >= 0 else None
    text = str(raw).strip()
    if not text:
        return None
    cleaned = re.sub(r"[^0-9.,]", "", text)
    if not cleaned:
        return None
    if "," in cleaned and "." not in cleaned:
        parts = cleaned.split(",")
        if len(parts[-1]) == 2 and all(p.isdigit() for p in parts):
            cleaned = "".join(parts[:-1]) + "." + parts[-1]
        else:
            cleaned = cleaned.replace(",", "")
    else:
        cleaned = cleaned.replace(",", "")
    try:
        val = float(cleaned)
    except ValueError:
        return None
    return val if val >= 0 else None


class ReceiptConnector(ABC):
    """Base interface implemented by every Ethiopian payment provider connector.

    Adding a new bank/wallet means adding one file in `connectors/` subclassing this class.
    """

    provider_id: str = ""
    display_name: str = ""
    display_name_am: str = ""
    # "link_only" | "link_or_id" | "id_only" | "qr_only"
    input_mode: str = "link_only"
    short_label: str = ""
    short_label_am: str = ""
    input_example: str = ""
    input_note: str = ""
    input_note_am: str = ""
    extra_field: ExtraFieldSpec | None = None
    DEFAULT_CONFIG: dict[str, Any] = {}

    def __init__(
        self,
        *,
        timeout_seconds: float = 8.0,
        max_retries: int = 1,
        retry_backoff_seconds: float = 0.25,
        client: httpx.AsyncClient | None = None,
        config: dict[str, Any] | None = None,
    ):
        if not self.provider_id:
            raise ValueError(f"{self.__class__.__name__} must define provider_id")
        self.timeout_seconds = timeout_seconds
        self.max_retries = max_retries
        self.retry_backoff_seconds = retry_backoff_seconds
        self._external_client = client
        self.config: dict[str, Any] = config if config is not None else self.load_config()

    @classmethod
    def load_config(cls) -> dict[str, Any]:
        """Load per-connector config JSON from `connectors/configs/{provider_id}.json`."""
        path = CONFIGS_DIR / f"{cls.provider_id}.json"
        if path.exists():
            with path.open("r", encoding="utf-8") as fh:
                return json.load(fh)
        return dict(cls.DEFAULT_CONFIG)

    def get_display_name(self, lang: str = "am") -> str:
        if lang == "am" and self.display_name_am:
            return self.display_name_am
        return self.display_name or self.provider_id.upper()

    def get_short_label(self, lang: str = "am") -> str:
        if lang == "am" and self.short_label_am:
            return self.short_label_am
        return self.short_label or self.get_display_name(lang)

    def get_input_note(self, lang: str = "am") -> str:
        if lang == "am" and self.input_note_am:
            return self.input_note_am
        return self.input_note

    def get_mode_badge(self, lang: str = "am") -> str:
        labels = {
            "link_only": ("ሊንክ ብቻ", "LINK ONLY"),
            "link_or_id": ("ሊንክ / ቁጥር", "LINK / ID"),
            "id_only": ("ቁጥር ብቻ", "ID ONLY"),
            "qr_only": ("QR ብቻ", "QR ONLY"),
        }
        am, en = labels.get(self.input_mode, ("ሊንክ ብቻ", "LINK ONLY"))
        return am if lang == "am" else en

    def get_mode_dot(self) -> str:
        dots = {
            "link_only": "🔵",
            "link_or_id": "🟢",
            "id_only": "🟢",
            "qr_only": "🟣",
        }
        return dots.get(self.input_mode, "🔵")

    def get_button_style(self) -> str:
        """Telegram Bot API button style: 'primary' (blue) for link-only, 'success' (green) for link/ID."""
        return "primary" if self.input_mode == "link_only" else "success"

    def has_receipt_url(self, text: str) -> bool:
        """Return True if raw user text contains a URL matching this connector's link pattern(s)."""
        raw = (text or "").strip()
        if not raw:
            return False
        for key in ("url_regex", "query_url_regex", "slip_url_regex", "legacy_url_regex"):
            pat = self.config.get(key)
            if pat and re.search(pat, raw, flags=re.IGNORECASE):
                return True
        return False

    @abstractmethod
    def extract_reference(self, text: str) -> tuple[str, dict[str, str]] | None:
        """Extract normalized (reference, extracted_extra_dict) from user text or URL."""

    @abstractmethod
    def validate_reference(self, reference: str) -> bool:
        """Validate normalized reference format BEFORE making any HTTP request."""

    @abstractmethod
    def matches_input(self, text: str) -> bool:
        """Return True if raw user text confidently belongs to this provider (auto-detect)."""

    def needs_extra_field(self, reference: str, extra: dict[str, Any] | None = None) -> bool:
        """Return True if the bot should prompt for this connector's extra field."""
        if self.extra_field is None:
            return False
        if extra and extra.get(self.extra_field.name):
            return False
        return True

    def validate_extra(self, value: str) -> bool:
        if self.extra_field is None:
            return True
        return bool(re.fullmatch(self.extra_field.validation_regex, value.strip()))

    @abstractmethod
    async def verify(self, reference: str, extra: dict[str, Any] | None = None) -> VerificationResult:
        """Verify a transaction reference against the provider's official receipt page."""

    async def _get_client(self) -> tuple[httpx.AsyncClient, bool]:
        if self._external_client is not None:
            return self._external_client, False
        headers = dict(self.config.get("headers", {}))
        client = httpx.AsyncClient(
            timeout=httpx.Timeout(
                connect=self.timeout_seconds,
                read=self.timeout_seconds,
                write=self.timeout_seconds,
                pool=self.timeout_seconds,
            ),
            follow_redirects=True,
            headers=headers,
        )
        return client, True

    async def fetch_with_retries(
        self,
        url: str,
        *,
        headers: dict[str, str] | None = None,
        should_retry_response: Callable[[httpx.Response], bool] | None = None,
    ) -> httpx.Response:
        """GET `url` using httpx with bounded timeouts and up to `max_retries` retries."""
        client, owns_client = await self._get_client()
        last_exc: Exception | None = None
        req_headers = dict(self.config.get("headers", {}))
        if headers:
            req_headers.update(headers)
        try:
            for attempt in range(self.max_retries + 1):
                try:
                    response = await client.get(url, headers=req_headers)
                except (httpx.TimeoutException, httpx.TransportError) as exc:
                    last_exc = exc
                    logger.warning(
                        "HTTP error on %s (attempt %d/%d): %s",
                        self.provider_id,
                        attempt + 1,
                        self.max_retries + 1,
                        type(exc).__name__,
                    )
                    if attempt < self.max_retries:
                        await asyncio.sleep(self.retry_backoff_seconds * (attempt + 1))
                        continue
                    raise

                retry_status = (
                    should_retry_response(response)
                    if should_retry_response is not None
                    else response.status_code >= 500
                )
                if retry_status and attempt < self.max_retries:
                    logger.warning(
                        "Transient HTTP %d on %s (attempt %d/%d), retrying",
                        response.status_code,
                        self.provider_id,
                        attempt + 1,
                        self.max_retries + 1,
                    )
                    await asyncio.sleep(self.retry_backoff_seconds * (attempt + 1))
                    continue
                return response

            if last_exc is not None:
                raise last_exc
            raise RuntimeError("Unexpected retry loop exit")
        finally:
            if owns_client:
                await client.aclose()
