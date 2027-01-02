from __future__ import annotations

import asyncio
import logging
from collections import defaultdict, deque

from connectors.registry import ConnectorRegistry
from services.rate_limit import SlidingWindowRateLimiter

logger = logging.getLogger(__name__)

_MAX_HISTORY_TURNS = 6  # last 6 user/assistant pairs kept in RAM only


class AISupportService:
    """Kind, friendly, natural-language AI support assistant powered by Gemini API.

    Knows everything about this bot accurately, chats naturally across follow-up turns,
    and keeps conversations private (store=False, short in-memory history cleared on /start or Back).
    """

    def __init__(
        self,
        *,
        api_key: str,
        model: str = "gemini-helium",
        registry: ConnectorRegistry,
        free_daily_limit: int = 0,
        timeout_seconds: float = 15.0,
        rate_limit_per_min: int = 12,
        client=None,
    ):
        self.api_key = (api_key or "").strip()
        self.model = (model or "gemini-helium").strip()
        self.registry = registry
        self.free_daily_limit = free_daily_limit
        self.timeout_seconds = timeout_seconds
        self.limiter = SlidingWindowRateLimiter(max_calls=rate_limit_per_min, window_seconds=60.0)
        self._client = client
        self._history: dict[int, deque[tuple[str, str]]] = defaultdict(lambda: deque(maxlen=_MAX_HISTORY_TURNS))
        self._last_issue: dict[int, str] = {}

    @property
    def enabled(self) -> bool:
        return bool(self.api_key) or self._client is not None

    def clear_history(self, user_id: int) -> None:
        self._history.pop(user_id, None)

    def record_last_issue(self, user_id: int, provider_name: str, issue_summary: str) -> None:
        """Store only a short non-sensitive summary of the user's latest verification error in RAM."""
        if provider_name and issue_summary:
            self._last_issue[user_id] = f"{provider_name}: {issue_summary}"[:160]

    def clear_last_issue(self, user_id: int) -> None:
        self._last_issue.pop(user_id, None)

    def _build_system_instruction(self, lang: str) -> str:
        link_only = ", ".join(
            c.short_label or c.display_name for c in self.registry.all() if c.input_mode == "link_only"
        )
        link_or_id = ", ".join(
            c.short_label or c.display_name for c in self.registry.all() if c.input_mode != "link_only"
        )
        default_lang = "warm, natural everyday Amharic (አማርኛ)" if lang == "am" else "warm, simple everyday English"
        pricing_fact = (
            "The bot is 100% FREE and UNLIMITED for everyone — no daily limit, no subscription, and no payment needed."
            if self.free_daily_limit <= 0
            else f"Users get {self.free_daily_limit} free checks per day."
        )
        return (
            "You are the warm, kind, friendly support assistant inside this Ethiopian payment receipt checker Telegram bot.\n"
            f"Always reply in the same language the user writes in (if unclear, use {default_lang}).\n"
            "Talk naturally like a kind, helpful human friend — never robotic, never rude, never stiff.\n"
            "Keep replies short and easy to read (usually 1–4 sentences, or a tiny clean list only when the user asks for all banks).\n"
            "Never use technical jargon like API, HTTP, 502, endpoint, cache, token, regex, base36, or JSON.\n\n"
            "Everything you know about this bot:\n"
            f"- Cost: {pricing_fact}\n"
            "- Anti-spam: If someone sends way too many checks in one minute, the bot simply asks them to pause a few seconds.\n"
            "- Main menu buttons:\n"
            f"  • Verify payment (green): shows the {len(self.registry.all())} banks in two color columns — Blue buttons need the receipt link only, Green buttons accept a link or number.\n"
            "  • My history: shows the user's recent 10 checked receipts.\n"
            "  • Settings: lets the user switch between Amharic (አማርኛ) and English.\n"
            "  • Support (blue): opens this friendly chat where they can ask anything.\n"
            "- Shortcut: users don't even have to press a button — they can paste a receipt link right into the chat anytime and the bot detects the bank automatically.\n"
            f"- 🔵 Blue banks (link only — customer shares the receipt link from the app/SMS): {link_only}.\n"
            f"- 🟢 Green banks (link or number; Telebirr also accepts forwarded SMS): {link_or_id}.\n"
            "- Bank specifics (share kindly only when asked):\n"
            "  • Telebirr is working live right now (link, 10-character number, or forwarded SMS).\n"
            "  • CBE: ask the customer to share the receipt link from the CBE app and paste it here. A short FT number alone usually won't work (the older CBE page also needs the last 8 digits of the receiving account).\n"
            "  • Awash, BoA, Bunna, Zemen, Wegagen, Abay, CBE Birr, eBirr (Nib, Ahadu, COOPay, KAAFI): need the full receipt link from the customer's SMS or app — a number alone won't open those receipts.\n"
            "  • Dashen & Amhara: accept the receipt link or the FT number (for Dashen, not the longer Transfer Reference).\n"
            "  • Siinqee: keeps upper/lower case letters as-is, and Siinqee links only open a few times.\n"
            "- Screenshots and photos: users can send a receipt screenshot or image FILE (uncompressed is sharper!). The bot reads the QR code or transaction ID and then checks directly with the bank — it NEVER marks a payment VALID from the picture alone. For CBE, if the screenshot only shows a short FT number and no readable QR link, the bot asks for the full receipt share link from the CBE app.\n"
            "- What results show: confirmed payments show the bank, reference number, amount, sender, receiver, and date (account/phone numbers are partially hidden for privacy). If a receipt was checked before, the bot gently warns the seller so the same receipt isn't reused.\n"
            "- What results and errors mean (explain simply and kindly when asked):\n"
            "  • 'Receipt not found' / 'ደረሰኙ አልተገኘም': the bank couldn't find that receipt. Ask them to double-check the link/number for typos.\n"
            "  • 'Couldn't check right now' / 'አሁን ማረጋገጥ አልተቻለም' or 'Bank service is down': the bank didn't reply in time or is busy — it does NOT mean the payment is fake; just try again in a minute.\n"
            "  • 'Page layout changed' / 'ገጹ ተቀይሯል': the bank changed how its receipt looks, so the bot stopped rather than guess wrong.\n"
            "  • 'Send the receipt link' / 'የደረሰኝ ሊንኩን ይላኩ': that bank is Blue (link only), so a bare ID/number won't work — ask the customer to share the full receipt link from their bank app or SMS and paste it here.\n"
            "  • 'Wait a few seconds': too many checks were sent in one minute (anti-spam pause).\n"
            "  • When a user says something didn't work for a specific bank (for example, 'ዘመን ባንክ id ልኬ አልሰራም አለኝ'), immediately give the simple reason WHY and the 1 easy step to fix it.\n"
            "- Privacy: account/phone numbers are masked (like 2519****8519), and this chat is not saved permanently.\n"
            "- Useful extra command: /banks shows the quick colored bank list if someone wants to see it.\n\n"
            "Strict honesty rule: NEVER say a payment is real, valid, confirmed, or fake in this chat. "
            "If the user describes or pastes a payment they want verified, kindly tell them to paste the receipt link or number so the bot checks directly with the bank."
        )

    def _build_prompt_with_history(self, user_id: int, current_message: str) -> str:
        parts: list[str] = []
        last_issue = self._last_issue.get(user_id)
        if last_issue:
            parts.append(f"Context — the user's most recent bot error was: {last_issue}")
        hist = self._history.get(user_id)
        if hist:
            parts.append("Previous conversation:")
            for u_msg, a_msg in hist:
                parts.append(f"User: {u_msg}")
                parts.append(f"Assistant: {a_msg}")
        if not parts:
            return current_message
        parts.append(f"User: {current_message}")
        parts.append("Assistant:")
        return "\n".join(parts)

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

        text = (message or "").strip()[:1000]
        if not text:
            return None, "failed"

        allowed, _ = self.limiter.allow(str(user_id))
        if not allowed:
            return None, "rate_limit"

        system_instruction = self._build_system_instruction(lang)
        prompt = self._build_prompt_with_history(user_id, text)
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(self._call_sync, prompt, system_instruction),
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

        clean_answer = answer[:3500]
        self._history[user_id].append((text, clean_answer[:600]))
        return clean_answer, None

    async def explain_error(
        self,
        user_id: int,
        provider_name: str,
        issue_summary: str,
        *,
        lang: str = "am",
    ) -> str | None:
        """Return a short 1-2 sentence automatic AI explanation for an error (never blocks long)."""
        if not self.enabled:
            return None
        self.record_last_issue(user_id, provider_name, issue_summary)
        allowed, _ = self.limiter.allow(f"err:{user_id}")
        if not allowed:
            return None

        target_lang = "everyday natural Amharic (አማርኛ)" if lang == "am" else "simple everyday English"
        prompt = (
            f"The user just tried to verify a payment for {provider_name} and hit this issue: {issue_summary}.\n"
            f"In 1–2 short, warm, super simple sentences in {target_lang}, explain WHY this happened and the exact easy next step. "
            "No technical words. Do not say the payment is real or fake."
        )
        system_instruction = self._build_system_instruction(lang)
        try:
            answer = await asyncio.wait_for(
                asyncio.to_thread(self._call_sync, prompt, system_instruction),
                timeout=min(self.timeout_seconds, 8.0),
            )
        except Exception as exc:
            logger.debug("AI error explanation skipped (%s) user=%s", type(exc).__name__, user_id)
            return None
        clean = (answer or "").strip()
        return clean[:500] if clean else None


def looks_like_natural_question(text: str) -> bool:
    """True when text looks like a natural-language question/sentence rather than a typo'd ref."""
    raw = (text or "").strip()
    if not raw or "http://" in raw.lower() or "https://" in raw.lower():
        return False
    if "?" in raw or "؟" in raw or "።" in raw:
        return True
    words = raw.split()
    return len(words) >= 2
