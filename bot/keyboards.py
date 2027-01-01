from __future__ import annotations

from aiogram.types import InlineKeyboardButton, InlineKeyboardMarkup

from connectors.registry import ConnectorRegistry
from locales import t


def main_menu_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [InlineKeyboardButton(text=t(lang, "btn_verify"), callback_data="menu:verify")],
            [
                InlineKeyboardButton(text=t(lang, "btn_banks"), callback_data="menu:banks"),
                InlineKeyboardButton(text=t(lang, "btn_history"), callback_data="menu:history"),
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_settings"), callback_data="menu:settings"),
                InlineKeyboardButton(text=t(lang, "btn_help"), callback_data="menu:help"),
            ],
        ]
    )


def provider_kb(registry: ConnectorRegistry, lang: str) -> InlineKeyboardMarkup:
    buttons = [
        InlineKeyboardButton(
            text=f"{conn.get_short_label(lang)} · {conn.get_mode_badge(lang)}",
            callback_data=f"provider:{conn.provider_id}",
        )
        for conn in registry.all()
    ]
    rows: list[list[InlineKeyboardButton]] = [
        buttons[i : i + 2] for i in range(0, len(buttons), 2)
    ]
    rows.append(
        [InlineKeyboardButton(text=t(lang, "btn_autodetect"), callback_data="provider:auto")]
    )
    rows.append(
        [
            InlineKeyboardButton(text=t(lang, "btn_banks"), callback_data="menu:banks"),
            InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="menu:home"),
        ]
    )
    return InlineKeyboardMarkup(inline_keyboard=rows)


def extra_field_kb(lang: str, *, allow_skip: bool = True) -> InlineKeyboardMarkup:
    buttons: list[InlineKeyboardButton] = []
    if allow_skip:
        buttons.append(InlineKeyboardButton(text=t(lang, "btn_skip"), callback_data="extra:skip"))
    buttons.append(InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data="verify:cancel"))
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


def cancel_kb(lang: str, callback_data: str = "verify:cancel") -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[[InlineKeyboardButton(text=t(lang, "btn_cancel"), callback_data=callback_data)]]
    )


def settings_kb(lang: str) -> InlineKeyboardMarkup:
    return InlineKeyboardMarkup(
        inline_keyboard=[
            [
                InlineKeyboardButton(text=t(lang, "btn_lang_am"), callback_data="lang:am"),
                InlineKeyboardButton(text=t(lang, "btn_lang_en"), callback_data="lang:en"),
            ],
            [
                InlineKeyboardButton(text=t(lang, "btn_set_amount"), callback_data="seller:amount"),
                InlineKeyboardButton(text=t(lang, "btn_set_receiver"), callback_data="seller:receiver"),
            ],
            [InlineKeyboardButton(text=t(lang, "btn_clear_seller"), callback_data="seller:clear")],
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
                    )
                ]
            )
    return InlineKeyboardMarkup(inline_keyboard=rows)
