from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from connectors.registry import ConnectorRegistry
from locales import t


def main_menu_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_verify"),
                    callback_data="menu:verify",
                    style="success",
                )
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_history"), callback_data="menu:history"),
                InlineKeyboardButton(text=t(lang, "btn_settings"), callback_data="menu:settings"),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_help"),
                    callback_data="menu:help",
                    style="primary",
                )
            ],
        ]
    )


def provider_kb(registry: ConnectorRegistry, lang: str) -> InlineKeyboardMarkup:
    """Clean 2-column color groups: GREEN (Link / ID) paired together, then BLUE (Link only) paired together."""
    all_conns = registry.all()
    link_or_id = [c for c in all_conns if c.input_mode != "link_only"]
    link_only = [c for c in all_conns if c.input_mode == "link_only"]

    def _pair_rows(conns: list) -> list[list[InlineKeyboardButton]]:
        btns = [
            InlineKeyboardButton(
                text=c.get_short_label(lang),
                callback_data=f"provider:{c.provider_id}",
                style=c.get_button_style(),
            )
            for c in conns
        ]
        return [btns[i : i + 2] for i in range(0, len(btns), 2)]

    rows: list[list[InlineKeyboardButton]] = []
    rows.extend(_pair_rows(link_or_id))  # Green (Link / ID) — 3 neat rows of 2
    rows.extend(_pair_rows(link_only))   # Blue (Link only) — compact 2-column grid
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def cancel_kb(lang: str, callback_data: str = "verify:cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_cancel"),
                    callback_data=callback_data,
                    style="danger",
                )
            ]
        ]
    )


def settings_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t(lang, "btn_lang_am"), callback_data="lang:am"),
                InlineKeyboardButton(text=t(lang, "btn_lang_en"), callback_data="lang:en"),
            ],
            [InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="menu:home")],
        ]
    )


def back_home_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="menu:home")]]
    )


def admin_providers_kb(registry: ConnectorRegistry, down_providers: set[str], lang: str) -> InlineKeyboardMarkup:
    rows: list[list[InlineKeyboardButton]] = []
    for conn in registry.all():
        if conn.provider_id in down_providers:
            rows.append(
                [
                    InlineKeyboardButton(
                        text=t(lang, "btn_reset_provider", provider=conn.get_display_name(lang)),
                        callback_data=f"admin:reset:{conn.provider_id}",
                        style="primary",
                    )
                ]
            )
    return InlineKeyboardMarkup(inline_keyboard=rows)
