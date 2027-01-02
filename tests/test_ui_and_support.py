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
        assert len(bank_btns) == 13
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

    assert looks_like_natural_question("Why is CBE not working?") is True
    assert looks_like_natural_question("FT26350FQCGM") is False
    assert looks_like_natural_question("https://mbreciept.cbe.com.et/abc123") is False
