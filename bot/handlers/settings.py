from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_settings_text
from bot.keyboards import cancel_kb, settings_kb
from bot.states import SettingsFlow
from db.session import Database
from locales import t
from services.config import Settings
from services.masking import mask_account

router = Router(name="settings")


async def _safe_edit(message, text: str, reply_markup) -> None:
    try:
        await message.edit_text(text, reply_markup=reply_markup)
    except TelegramBadRequest as exc:
        if "message is not modified" not in str(exc).lower():
            raise


@router.callback_query(F.data == "menu:settings")
async def cb_settings(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await callback.answer(t(user.language, "banned_message"), show_alert=True)
        return
    await _safe_edit(
        callback.message,
        format_settings_text(user.language, user, db, settings.free_daily_limit),
        settings_kb(user.language),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("lang:"))
async def cb_set_language(
    callback: CallbackQuery,
    db: Database,
    settings: Settings,
) -> None:
    lang = callback.data.split(":", 1)[1]
    if lang not in {"am", "en"}:
        await callback.answer()
        return
    user = db.set_language(callback.from_user.id, lang)
    await _safe_edit(
        callback.message,
        format_settings_text(user.language, user, db, settings.free_daily_limit),
        settings_kb(user.language),
    )
    await callback.answer(t(user.language, "lang_updated"))


@router.callback_query(F.data == "seller:amount")
async def cb_ask_amount(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    await state.set_state(SettingsFlow.waiting_expected_amount)
    await callback.message.edit_text(
        t(user.language, "ask_expected_amount"),
        reply_markup=cancel_kb(user.language, callback_data="menu:settings"),
    )
    await callback.answer()


@router.message(SettingsFlow.waiting_expected_amount, F.text)
async def msg_save_amount(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    raw = (message.text or "").strip().replace(",", "")
    try:
        val = float(raw)
    except ValueError:
        await message.answer(
            t(user.language, "invalid_expected_amount"),
            reply_markup=cancel_kb(user.language, callback_data="menu:settings"),
        )
        return

    if val < 0:
        await message.answer(
            t(user.language, "invalid_expected_amount"),
            reply_markup=cancel_kb(user.language, callback_data="menu:settings"),
        )
        return

    await state.clear()
    if val == 0:
        user = db.set_seller_check(user.user_id, expected_amount=None)
        await message.answer(
            t(user.language, "expected_amount_cleared"),
            reply_markup=settings_kb(user.language),
        )
        return

    user = db.set_seller_check(user.user_id, expected_amount=val)
    await message.answer(
        t(user.language, "expected_amount_saved", value=f"{val:,.2f} ETB"),
        reply_markup=settings_kb(user.language),
    )


@router.callback_query(F.data == "seller:receiver")
async def cb_ask_receiver(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    await state.set_state(SettingsFlow.waiting_expected_receiver)
    await callback.message.edit_text(
        t(user.language, "ask_expected_receiver"),
        reply_markup=cancel_kb(user.language, callback_data="menu:settings"),
    )
    await callback.answer()


@router.message(SettingsFlow.waiting_expected_receiver, F.text)
async def msg_save_receiver(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    raw = (message.text or "").strip()
    await state.clear()

    if raw in {"-", "0", ""}:
        user = db.set_seller_check(user.user_id, expected_receiver=None)
        await message.answer(
            t(user.language, "expected_receiver_cleared"),
            reply_markup=settings_kb(user.language),
        )
        return

    user = db.set_seller_check(user.user_id, expected_receiver=raw[:128])
    display = mask_account(raw) if raw.replace(" ", "").replace("+", "").isdigit() else raw
    await message.answer(
        t(user.language, "expected_receiver_saved", value=html.escape(display)),
        reply_markup=settings_kb(user.language),
    )


@router.callback_query(F.data == "seller:clear")
async def cb_clear_seller(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.set_seller_check(callback.from_user.id, expected_amount=None, expected_receiver=None)
    await _safe_edit(
        callback.message,
        format_settings_text(user.language, user, db, settings.free_daily_limit),
        settings_kb(user.language),
    )
    await callback.answer(t(user.language, "seller_cleared"))
