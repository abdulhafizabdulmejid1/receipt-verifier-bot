from __future__ import annotations

import html
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_verify_outcome
from bot.keyboards import cancel_kb, extra_field_kb, main_menu_kb, provider_kb
from bot.states import VerifyFlow
from connectors.base import ReceiptConnector
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.ai_support import AISupportService, looks_like_natural_question
from services.config import Settings
from services.verifier import VerificationService

logger = logging.getLogger(__name__)
router = Router(name="verify")


def _prompt_for_provider(lang: str, conn: ReceiptConnector) -> str:
    return t(
        lang,
        "ask_reference_with_format",
        dot=conn.get_mode_dot(),
        provider=html.escape(conn.get_short_label(lang)),
        badge=html.escape(conn.get_mode_badge(lang)),
        note=html.escape(conn.get_input_note(lang)),
    )


def _link_required_message(lang: str, conn: ReceiptConnector) -> str:
    return t(
        lang,
        "link_required_error",
        dot=conn.get_mode_dot(),
        provider=html.escape(conn.get_short_label(lang)),
        badge=html.escape(conn.get_mode_badge(lang)),
        note=html.escape(conn.get_input_note(lang)),
    )


async def _run_and_edit_result(
    message: Message,
    *,
    lang: str,
    user_id: int,
    provider_id: str,
    reference: str,
    extra: dict[str, str] | None,
    verifier: VerificationService,
    registry: ConnectorRegistry,
) -> None:
    """Reply 'Checking...' and always edit/update it with the result (hard-capped timeout)."""
    status_msg = await message.answer(t(lang, "checking"))
    try:
        outcome = await verifier.verify_for_user(
            user_id=user_id,
            provider_id=provider_id,
            reference=reference,
            extra=extra,
        )
        rendered = format_verify_outcome(lang, outcome, registry)
    except Exception:
        rendered = t(
            lang,
            "provider_error_detail",
            provider=html.escape(provider_id.upper()),
            reason=t(lang, "err_reason_unknown"),
        )

    try:
        await status_msg.edit_text(rendered, reply_markup=main_menu_kb(lang))
    except Exception:
        await message.answer(rendered, reply_markup=main_menu_kb(lang))


async def _handle_reference_input(
    message: Message,
    state: FSMContext,
    *,
    selected_provider: str | None,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
    ai_support: AISupportService | None = None,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await state.clear()
        await message.answer(t(user.language, "banned_message"))
        return

    raw_text = (message.text or "").strip()
    if not raw_text:
        return

    if selected_provider and selected_provider != "auto":
        conn = registry.get(selected_provider)
        if conn is None:
            await state.clear()
            await message.answer(t(user.language, "unknown_provider"), reply_markup=main_menu_kb(user.language))
            return
        # Enforce link-only providers cleanly before making any request.
        if conn.input_mode == "link_only" and not conn.has_receipt_url(raw_text):
            await message.answer(
                _link_required_message(user.language, conn),
                reply_markup=cancel_kb(user.language),
            )
            return
        extracted = conn.extract_reference(raw_text)
        if extracted is None:
            await message.answer(
                _link_required_message(user.language, conn),
                reply_markup=cancel_kb(user.language),
            )
            return
        ref, extra = extracted
    else:
        detected = registry.auto_detect(raw_text)
        if detected is None:
            # Natural-language question outside verification flow -> answer with Gemini AI if enabled.
            if ai_support is not None and ai_support.enabled and looks_like_natural_question(raw_text):
                thinking = await message.answer(t(user.language, "support_thinking"))
                answer, _ = await ai_support.reply(user.user_id, raw_text, lang=user.language)
                if answer:
                    try:
                        await thinking.edit_text(html.escape(answer), reply_markup=main_menu_kb(user.language))
                    except Exception:
                        await message.answer(html.escape(answer), reply_markup=main_menu_kb(user.language))
                    return
                try:
                    await thinking.delete()
                except Exception:
                    pass
            markup = main_menu_kb(user.language) if len(registry.all()) == 1 else provider_kb(registry, user.language)
            await message.answer(
                t(user.language, "unknown_provider"),
                reply_markup=markup,
            )
            return
        conn, ref, extra = detected
        # Even in auto-detect mode, tell the user clearly when a link-only bank got a bare ID.
        if conn.input_mode == "link_only" and not conn.has_receipt_url(raw_text):
            await message.answer(
                _link_required_message(user.language, conn),
                reply_markup=provider_kb(registry, user.language),
            )
            return

    # Format validation BEFORE asking for extra fields or making any request
    if not conn.validate_reference(ref):
        await message.answer(
            _link_required_message(user.language, conn),
            reply_markup=cancel_kb(user.language),
        )
        return

    # Ask for optional/conditional extra field if required by this provider & reference type
    if conn.extra_field is not None and conn.needs_extra_field(ref, extra):
        await state.set_state(VerifyFlow.waiting_extra)
        await state.update_data(provider_id=conn.provider_id, reference=ref, extra=extra)
        await message.answer(
            t(user.language, conn.extra_field.prompt_key, reference=html.escape(ref)),
            reply_markup=extra_field_kb(user.language, allow_skip=conn.extra_field.allow_skip),
        )
        return

    await state.clear()
    await _run_and_edit_result(
        message,
        lang=user.language,
        user_id=user.user_id,
        provider_id=conn.provider_id,
        reference=ref,
        extra=extra,
        verifier=verifier,
        registry=registry,
    )


@router.callback_query(F.data == "menu:verify")
async def cb_verify_menu(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await callback.answer(t(user.language, "banned_message"), show_alert=True)
        return
    all_conns = registry.all()
    if len(all_conns) == 1:
        conn = all_conns[0]
        await state.set_state(VerifyFlow.waiting_reference)
        await state.update_data(provider_id=conn.provider_id)
        await callback.message.edit_text(
            _prompt_for_provider(user.language, conn),
            reply_markup=cancel_kb(user.language),
        )
        await callback.answer()
        return
    await state.set_state(VerifyFlow.waiting_provider)
    await callback.message.edit_text(
        t(user.language, "choose_provider"),
        reply_markup=provider_kb(registry, user.language),
    )
    await callback.answer()


@router.callback_query(F.data.startswith("provider:"))
async def cb_select_provider(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await callback.answer(t(user.language, "banned_message"), show_alert=True)
        return
    choice = callback.data.split(":", 1)[1]
    await state.set_state(VerifyFlow.waiting_reference)
    await state.update_data(provider_id=choice)
    if choice == "auto":
        await callback.message.edit_text(
            t(user.language, "ask_reference_auto"),
            reply_markup=cancel_kb(user.language),
        )
    else:
        conn = registry.get(choice)
        if conn is None:
            await callback.answer(t(user.language, "unknown_provider"), show_alert=True)
            return
        await callback.message.edit_text(
            _prompt_for_provider(user.language, conn),
            reply_markup=cancel_kb(user.language),
        )
    await callback.answer()


@router.message(VerifyFlow.waiting_reference, F.text, ~F.text.startswith("/"))
async def msg_reference(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    ai_support: AISupportService,
    settings: Settings,
) -> None:
    data = await state.get_data()
    selected = data.get("provider_id")
    await _handle_reference_input(
        message,
        state,
        selected_provider=selected,
        db=db,
        registry=registry,
        verifier=verifier,
        settings=settings,
        ai_support=ai_support,
    )


@router.message(VerifyFlow.waiting_extra, F.text, ~F.text.startswith("/"))
async def msg_extra_value(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    data = await state.get_data()
    provider_id = data.get("provider_id")
    ref = data.get("reference")
    extra: dict[str, str] = dict(data.get("extra") or {})

    conn = registry.get(provider_id) if provider_id else None
    if conn is None or not ref or conn.extra_field is None:
        await state.clear()
        await message.answer(t(user.language, "unknown_provider"), reply_markup=main_menu_kb(user.language))
        return

    value = (message.text or "").strip()
    if not conn.validate_extra(value):
        await message.answer(
            t(user.language, conn.extra_field.error_key),
            reply_markup=extra_field_kb(user.language, allow_skip=conn.extra_field.allow_skip),
        )
        return

    extra[conn.extra_field.name] = value
    await state.clear()
    await _run_and_edit_result(
        message,
        lang=user.language,
        user_id=user.user_id,
        provider_id=conn.provider_id,
        reference=ref,
        extra=extra,
        verifier=verifier,
        registry=registry,
    )


@router.callback_query(VerifyFlow.waiting_extra, F.data == "extra:skip")
async def cb_skip_extra(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    data = await state.get_data()
    provider_id = data.get("provider_id")
    ref = data.get("reference")
    extra: dict[str, str] = dict(data.get("extra") or {})
    await state.clear()

    if not provider_id or not ref:
        await callback.message.edit_text(t(user.language, "unknown_provider"), reply_markup=main_menu_kb(user.language))
        await callback.answer()
        return

    await callback.message.edit_text(t(user.language, "checking"))
    await callback.answer()
    outcome = await verifier.verify_for_user(
        user_id=user.user_id,
        provider_id=provider_id,
        reference=ref,
        extra=extra,
    )
    rendered = format_verify_outcome(user.language, outcome, registry)
    await callback.message.edit_text(rendered, reply_markup=main_menu_kb(user.language))


# Photo / QR / OCR verification is disabled — reply politely with guidance.
@router.message(F.photo)
@router.message(F.document, F.document.mime_type.startswith("image/"))
async def msg_photo_disabled(
    message: Message,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await message.answer(t(user.language, "banned_message"))
        return
    await message.answer(
        t(user.language, "photo_disabled"),
        reply_markup=provider_kb(registry, user.language),
    )


# Direct paste anywhere (outside FSM states): auto-detect link/ID/SMS or answer questions with AI.
@router.message(VerifyFlow.waiting_provider, F.text, ~F.text.startswith("/"))
@router.message(F.text, ~F.text.startswith("/"))
async def msg_autodetect(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    ai_support: AISupportService,
    settings: Settings,
) -> None:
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
