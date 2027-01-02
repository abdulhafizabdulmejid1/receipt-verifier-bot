from __future__ import annotations

from aiogram import F, Router
from aiogram.exceptions import TelegramBadRequest
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.formatters import format_settings_text
from bot.keyboards import settings_kb
from db.session import Database
from locales import t
from services.config import Settings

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
