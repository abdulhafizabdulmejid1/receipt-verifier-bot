from __future__ import annotations

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_banks_guide
from bot.keyboards import back_home_kb, main_menu_kb
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.config import Settings

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await message.answer(t(user.language, "banned_message"))
        return
    await message.answer(t(user.language, "welcome"), reply_markup=main_menu_kb(user.language))


@router.callback_query(F.data == "menu:home")
async def cb_home(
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
    await callback.message.edit_text(t(user.language, "welcome"), reply_markup=main_menu_kb(user.language))
    await callback.answer()


@router.callback_query(F.data == "menu:help")
async def cb_help(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    await callback.message.edit_text(
        t(user.language, "help_text", daily_limit=settings.free_daily_limit),
        reply_markup=back_home_kb(user.language),
    )
    await callback.answer()


@router.callback_query(F.data == "menu:banks")
async def cb_banks(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    await callback.message.edit_text(
        format_banks_guide(user.language, registry),
        reply_markup=back_home_kb(user.language),
        disable_web_page_preview=True,
    )
    await callback.answer()


@router.message(Command("banks"))
async def cmd_banks(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    await message.answer(
        format_banks_guide(user.language, registry),
        reply_markup=back_home_kb(user.language),
        disable_web_page_preview=True,
    )


@router.callback_query(F.data == "verify:cancel")
async def cb_cancel_verify(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    await callback.message.edit_text(
        t(user.language, "cancelled"),
        reply_markup=main_menu_kb(user.language),
    )
    await callback.answer()
