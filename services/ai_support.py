from __future__ import annotations

import asyncio
import logging

from connectors.registry import ConnectorRegistry
from services.rate_limit import SlidingWindowRateLimiter

logger = logging.getLogger(__name__)


class AISupportService:
    """Friendly, natural-language AI support assistant powered by Gemini API.

    Safety rules:
      - Never verifies a payment or claims a receipt is valid on its own.
      - Never leaks secrets, tokens, or technical jargon (no HTTP codes, APIs, endpoints).
      - Uses store=False so customer questions aren't retained server-side.
      - Gracefully returns None when GEMINI_API_KEY is not configured.
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-helium",
        registry: ConnectorRegistry,
        free_daily_limit: int = 5,
        timeout_seconds: float = 15.0,
        rate_limit_per_min: int = 10,
        client=None,
    ):
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-helium").strip()
        self.registry = registry
        self.free_daily_limit = free_daily_limit
        self.timeout_seconds = timeout_seconds
        self.limiter = SlidingWindowRateLimiter(max_calls=rate_limit_per_min, window_seconds=60.0)
        self._client = client

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) or self._client is not None

    def _build_system_instruction(self, lang: str) -> str:
        link_only = ", ".join(c.short_label or c.display_name for c in self.registry.all() if c.input_mode == "link_only")
        link_or_id = ", ".join(c.short_label or c.display_name for c in self.registry.all() if c.input_mode == "link_or_id")
        preferred_lang = "everyday natural Amharic (አማርኛ)" if lang == "am" else "simple everyday English"
        return (
            "You are the friendly helper inside an Ethiopian payment receipt checker Telegram bot.\n"
            f"Reply in the same language the user wrote in (default to {preferred_lang}).\n"
            "Keep answers short (2–5 sentences), warm, clear, and completely natural — like a helpful friend.\n"
            "Never use technical words like API, HTTP, 502, endpoint, cache, token, regex, or base36.\n\n"
            "Accurate facts about this bot:\n"
            f"- 🔵 Link only (customer must share the full receipt link from their bank app or SMS): {link_only}.\n"
            f"- 🟢 Link or number (link or short transaction number works; Telebirr also accepts forwarded SMS): {link_or_id}.\n"
            "- Telebirr is confirmed working live. Other banks need a fresh customer receipt link.\n"
            "- For CBE, tell the seller to ask the customer to share the receipt link from the CBE app and paste it here. A short FT number alone usually won't work (the older CBE page also asks for the last 8 digits of the receiving account).\n"
            "- Photos, screenshots, and QR codes are NOT scanned — users always paste the link or number as text.\n"
            "- Settings lets users switch between Amharic and English, and save an expected amount or receiver name/account to catch mismatches.\n"
            f"- Free plan allows {self.free_daily_limit} checks per day; paid plan is unlimited (contact admin).\n\n"
            "Strict rule: NEVER claim a payment is valid, real, fake, or confirmed. "
            "If the user wants a receipt checked, tell them to tap 'Verify payment' or paste the receipt link here so the bot checks directly with the bank."
        )

    def _get_client(self):
        if self._client is None:
            from google import genai

            self._client = genai.Client(api_key=self.api_key)
        return self._client

    def _call_sync(self, prompt: str, system_instruction: str) -> str:
        client = self._get_client()
        interaction = client.interactions.create(
            model=self.model,
            system_instruction=system_instruction,
            input=prompt,
            store=False,
        )
        return (getattr(interaction, "output_text", None) or "").strip()

    async def reply(self, user_id: int, message: str, *, lang: str = "am") -> tuple[str | None, str | None]:
        """Return (answer_text, error_kind). error_kind is None | 'disabled' | 'rate_limit' | 'failed'."""
        if not self.enabled:
            return None, "disabled"

        text = (message or "").strip()
        if not text:
            return None, "failed"

        allowed, _ = self.limiter.allow(str(user_id))
        if not allowed:
            return None, "rate_limit"

        system_instruction = self._build_system_instruction(lang)
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(self._call_sync, text[:1000], system_instruction),
                timeout=self.timeout_seconds,
            )
        except asyncio.TimeoutError:
            logger.warning("Gemini support timed out for user=%s", user_id)
            return None, "failed"
        except Exception as exc:
            logger.warning("Gemini support failed (%s) for user=%s", type(exc).__name__, user_id)
            return None, "failed"

        if not answer:
            return None, "failed"
        # Trim defensively for Telegram message limit (4096 chars)
        return answer[:3500], None


def looks_like_natural_question(text: str) -> bool:
    """True when text looks like a natural-language question/sentence rather than a typo'd ref."""
    raw = (text or "").strip()
    if not raw or "http://" in raw.lower() or "https://" in raw.lower():
        return False
    if "?" in raw or "؟" in raw or "።" in raw:
        return True
    words = raw.split()
    return len(words) >= 3
