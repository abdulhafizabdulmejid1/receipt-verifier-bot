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
    """Two clean color-coded columns: left column = BLUE (Link only), right column = GREEN (Link / ID)."""
    all_conns = registry.all()
    link_only = [c for c in all_conns if c.input_mode == "link_only"]
    link_or_id = [c for c in all_conns if c.input_mode != "link_only"]

    rows: list[list[InlineKeyboardButton]] = []
    max_len = max(len(link_only), len(link_or_id), 0)
    for i in range(max_len):
        row: list[InlineKeyboardButton] = []
        if i < len(link_only):
            conn = link_only[i]
            row.append(
                InlineKeyboardButton(
                    text=conn.get_short_label(lang),
                    callback_data=f"provider:{conn.provider_id}",
                    style=conn.get_button_style(),  # "primary" (blue)
                )
            )
        if i < len(link_or_id):
            conn = link_or_id[i]
            row.append(
                InlineKeyboardButton(
                    text=conn.get_short_label(lang),
                    callback_data=f"provider:{conn.provider_id}",
                    style=conn.get_button_style(),  # "success" (green)
                )
            )
        rows.append(row)

    rows.append(
        [InlineKeyboardButton(text=t(lang, "btn_autodetect"), callback_data="provider:auto")]
    )
    rows.append([InlineKeyboardButton(text=t(lang, "btn_back"), callback_data="menu:home")])
    return InlineKeyboardMarkup(inline_keyboard=rows)


def extra_field_kb(lang: str, *, allow_skip: bool = True) -> InlineKeyboardMarkup:
    buttons: list[InlineKeyboardButton] = []
    if allow_skip:
        buttons.append(InlineKeyboardButton(text=t(lang, "btn_skip"), callback_data="extra:skip"))
    buttons.append(
        InlineKeyboardButton(
            text=t(lang, "btn_cancel"),
            callback_data="verify:cancel",
            style="danger",
        )
    )
    return InlineKeyboardMarkup(inline_keyboard=[buttons])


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
            [
                InlineKeyboardButton(text=t(lang, "btn_set_amount"), callback_data="seller:amount"),
                InlineKeyboardButton(text=t(lang, "btn_set_receiver"), callback_data="seller:receiver"),
            ],
            [
                InlineKeyboardButton(
                    text=t(lang, "btn_clear_seller"),
                    callback_data="seller:clear",
                    style="danger",
                )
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
