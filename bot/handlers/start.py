from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.filters import Command, CommandStart
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_banks_guide
from bot.keyboards import back_home_kb, main_menu_kb
from bot.states import SupportFlow
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.ai_support import AISupportService
from services.config import Settings

router = Router(name="start")


@router.message(CommandStart())
async def cmd_start(
    message: Message,
    state: FSMContext,
    db: Database,
    ai_support: AISupportService,
    settings: Settings,
) -> None:
    await state.clear()
    ai_support.clear_history(message.from_user.id)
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
    ai_support: AISupportService,
    settings: Settings,
) -> None:
    await state.clear()
    ai_support.clear_history(callback.from_user.id)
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
    ai_support: AISupportService,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await callback.answer(t(user.language, "banned_message"), show_alert=True)
        return
    ai_support.clear_history(user.user_id)
    await state.set_state(SupportFlow.chatting)
    prompt_key = "support_intro_ai" if ai_support.enabled else "support_intro_no_ai"
    await callback.message.edit_text(
        t(user.language, prompt_key),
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


@router.message(SupportFlow.chatting, F.text, ~F.text.startswith("/"))
async def msg_support_chat(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    ai_support: AISupportService,
    verifier,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await state.clear()
        await message.answer(t(user.language, "banned_message"))
        return

    raw_text = (message.text or "").strip()
    if not raw_text:
        return

    # If they paste a real receipt link/ID inside Support chat, verify it immediately!
    if registry.auto_detect(raw_text) is not None:
        from bot.handlers.verify import _handle_reference_input

        await _handle_reference_input(
            message,
            state,
            selected_provider=None,
            db=db,
            registry=registry,
            verifier=verifier,
            settings=settings,
            ai_support=ai_support,
        )
        return

    thinking = await message.answer(t(user.language, "support_thinking"))
    answer, err = await ai_support.reply(user.user_id, raw_text, lang=user.language)
    if answer:
        reply_text = html.escape(answer)
    elif err == "rate_limit":
        reply_text = t(user.language, "support_rate_limited")
    elif err == "disabled":
        reply_text = t(user.language, "support_intro_no_ai")
    else:
        reply_text = t(user.language, "support_failed")

    try:
        await thinking.edit_text(reply_text, reply_markup=back_home_kb(user.language))
    except Exception:
        await message.answer(reply_text, reply_markup=back_home_kb(user.language))
