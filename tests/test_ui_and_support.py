from __future__ import annotations

from types import SimpleNamespace

import pytest

from bot.formatters import format_banks_guide, format_settings_text
from bot.handlers.verify import _link_required_message, _prompt_for_provider
from bot.keyboards import main_menu_kb, provider_kb
from connectors.registry import build_default_registry
from db.session import Database
from services.ai_support import AISupportService, looks_like_natural_question


def test_settings_text_renders_without_lang_collision():
    """Regression test: previously crashed with TypeError: t() got multiple values for argument 'lang'."""
    from bot.keyboards import settings_kb

    db = Database("sqlite:///:memory:")
    db.init()
    try:
        user = db.get_or_create_user(42, default_language="am")
        am = format_settings_text("am", user, db, 5)
        en = format_settings_text("en", user, db, 5)
        assert "አማርኛ" in am
        assert "English" in en
        assert "እቅድ" not in am
        assert "Plan" not in en
        assert "የምጠብቀው" not in am
        assert "Expected" not in en
        set_cbs = [b.callback_data for row in settings_kb("am").inline_keyboard for b in row]
        assert "seller:amount" not in set_cbs
        assert "seller:receiver" not in set_cbs
        assert "seller:clear" not in set_cbs
    finally:
        db.dispose()


def test_clean_menus_no_banks_button_and_bank_names_only():
    reg = build_default_registry()
    main_callbacks = [b.callback_data for row in main_menu_kb("am").inline_keyboard for b in row]
    assert "menu:banks" not in main_callbacks
    assert "menu:settings" in main_callbacks
    assert "menu:help" in main_callbacks

    # Bank buttons must contain ONLY the bank name and carry native blue/green Telegram styles.
    for lang in ("am", "en"):
        kb_rows = provider_kb(reg, lang).inline_keyboard
        all_cbs = [b.callback_data for row in kb_rows for b in row]
        assert "provider:auto" not in all_cbs
        bank_btns = [
            b
            for row in kb_rows
            for b in row
            if b.callback_data.startswith("provider:")
        ]
        assert len(bank_btns) == 19
        for btn in bank_btns:
            assert "link" not in btn.text.lower()
            assert "ሊንክ" not in btn.text
            assert "·" not in btn.text
            pid = btn.callback_data.split(":", 1)[1]
            expected_style = "primary" if reg.get(pid).input_mode == "link_only" else "success"
            assert btn.style == expected_style


def test_banks_guide_color_column_and_no_example_link_on_click():
    reg = build_default_registry()
    en_guide = format_banks_guide("en", reg)
    am_guide = format_banks_guide("am", reg)
    assert "🔵 <b>CBE</b> = LINK ONLY" in en_guide
    assert "🔵 <b>Bunna</b> = LINK ONLY" in en_guide
    assert "🟢 <b>Telebirr</b> = LINK / ID" in en_guide
    assert "🔵 <b>CBE</b> = ሊንክ ብቻ" in am_guide
    assert "🟢 <b>ቴሌብር</b> = ሊንክ / ቁጥር" in am_guide

    cbe = reg.get("cbe")
    tb = reg.get("telebirr")
    assert "http" not in _prompt_for_provider("en", cbe)
    assert "http" not in _prompt_for_provider("am", cbe)
    assert "🔵" in _prompt_for_provider("am", cbe)
    assert "🟢" in _prompt_for_provider("en", tb)
    assert "http" not in _link_required_message("am", cbe)


@pytest.mark.asyncio
async def test_ai_support_disabled_and_mocked_reply():
    reg = build_default_registry()
    disabled = AISupportService(api_key="", registry=reg)
    assert disabled.enabled is False
    assert await disabled.reply(1, "How does CBE work?", lang="en") == (None, "disabled")

    calls = []

    class FakeInteractions:
        def create(self, **kwargs):
            calls.append(kwargs)
            return SimpleNamespace(output_text="Ask the customer for the CBE receipt link and paste it here.")

    fake_client = SimpleNamespace(interactions=FakeInteractions())
    ai = AISupportService(api_key="test-key", model="gemini-helium", registry=reg, client=fake_client)
    ans, err = await ai.reply(1, "Why didn't my CBE code work?", lang="en")
    assert err is None
    assert "CBE receipt link" in ans
    assert calls[0]["model"] == "gemini-helium"
    assert calls[0]["store"] is False

    # Multi-turn follow-up remembers previous context, and clear_history resets it.
    ans2, err2 = await ai.reply(1, "Does this bot cost money?", lang="en")
    assert err2 is None
    assert "Previous conversation:" in calls[1]["input"]
    assert "100% FREE" in calls[0]["system_instruction"]
    ai.clear_history(1)
    await ai.reply(1, "Hi again", lang="en")
    assert "Previous conversation:" not in calls[2]["input"]

    # Last error context helps AI answer "why didn't it work?" cleanly.
    ai.record_last_issue(1, "Zemen", "sent bare ID instead of full receipt link (link-only bank)")
    await ai.reply(1, "ለምን አልሰራም?", lang="am")
    assert "Zemen" in calls[3]["input"]
    assert "link-only bank" in calls[3]["input"]

    # Automatic inline error explanation on verification failure
    note = await ai.explain_error(2, "Zemen", "sent bare ID instead of full receipt link (link-only bank)", lang="am")
    assert note is not None
    assert "Zemen" in calls[4]["input"]
    assert ai._last_issue[2].startswith("Zemen:")
    ai.clear_last_issue(1)

    assert looks_like_natural_question("Why is CBE not working?") is True
    assert looks_like_natural_question("FT26350FQCGM") is False
    assert looks_like_natural_question("https://mbreciept.cbe.com.et/abc123") is False


@pytest.mark.asyncio
async def test_bot_is_completely_free_and_unlimited_by_default(tmp_path):
    from connectors.base import VerificationResult, VerificationStatus
    from connectors.registry import ConnectorRegistry
    from services.config import Settings
    from services.verifier import VerificationService
    from tests.test_reliability_and_limits import FakeConnector

    db = Database(f"sqlite:///{tmp_path / 'free.db'}")
    db.init()
    try:
        fake = FakeConnector([VerificationResult(status=VerificationStatus.NOT_FOUND, provider="fake", reference="FK000001")])
        s = Settings(rate_limit_user_per_min=50, rate_limit_provider_per_min=50)
        assert s.free_daily_limit == 0
        svc = VerificationService(db=db, registry=ConnectorRegistry([fake]), settings=s)
        for i in range(12):  # well past old 5/day limit
            out = await svc.verify_for_user(user_id=77, provider_id="fake", reference=f"FK{i:06d}")
            assert out.blocked_reason is None
    finally:
        db.dispose()


@pytest.mark.asyncio
async def test_support_button_shows_friendly_greeting_without_bank_list():
    from unittest.mock import AsyncMock
    from bot.handlers.start import cb_help
    from services.config import Settings

    db = Database("sqlite:///:memory:")
    db.init()
    try:
        reg = build_default_registry()
        ai = AISupportService(api_key="test-key", registry=reg, client=SimpleNamespace())
        msg = SimpleNamespace(edit_text=AsyncMock())
        cb = SimpleNamespace(from_user=SimpleNamespace(id=10), message=msg, answer=AsyncMock())
        state = SimpleNamespace(set_state=AsyncMock())
        await cb_help(cb, state, db, ai, Settings())
        sent_text = msg.edit_text.call_args.args[0]
        assert "reply_markup" not in msg.edit_text.call_args.kwargs
        assert "🔵" not in sent_text
        assert "CBE" not in sent_text
        assert "😊" in sent_text
    finally:
        db.dispose()
