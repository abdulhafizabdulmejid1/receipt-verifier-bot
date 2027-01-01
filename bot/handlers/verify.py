from __future__ import annotations

import asyncio
import html
import io
import logging

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_verify_outcome
from bot.keyboards import cancel_kb, extra_field_kb, main_menu_kb, provider_kb
from bot.states import VerifyFlow
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.config import Settings
from services.receipt_image import extract_reference_from_image
from services.verifier import VerificationService

logger = logging.getLogger(__name__)
router = Router(name="verify")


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
        rendered = t(lang, "provider_error_detail", provider=html.escape(provider_id.upper()), reason=t(lang, "err_reason_unknown"))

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
        extracted = conn.extract_reference(raw_text)
        if extracted is None:
            await message.answer(t(user.language, "invalid_format"), reply_markup=cancel_kb(user.language))
            return
        ref, extra = extracted
    else:
        detected = registry.auto_detect(raw_text)
        if detected is None:
            markup = main_menu_kb(user.language) if len(registry.all()) == 1 else provider_kb(registry, user.language)
            await message.answer(
                t(user.language, "unknown_provider"),
                reply_markup=markup,
            )
            return
        conn, ref, extra = detected

    # Format validation BEFORE asking for extra fields or making any request
    if not conn.validate_reference(ref):
        await message.answer(t(user.language, "invalid_format"), reply_markup=cancel_kb(user.language))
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
            t(user.language, "ask_reference", provider=html.escape(conn.get_display_name(user.language))),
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
            t(user.language, "ask_reference", provider=html.escape(conn.get_display_name(user.language))),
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


async def _process_receipt_image(
    message: Message,
    state: FSMContext,
    *,
    file_obj,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await state.clear()
        await message.answer(t(user.language, "banned_message"))
        return

    data = await state.get_data()
    selected = data.get("provider_id")
    status_msg = await message.answer(t(user.language, "photo_reading"))

    buf = io.BytesIO()
    try:
        await message.bot.download(file_obj, destination=buf)
        image_bytes = buf.getvalue()
    except Exception as exc:
        logger.warning("Receipt image download failed: %s", type(exc).__name__)
        image_bytes = b""
    finally:
        buf.close()

    try:
        extracted = (
            await asyncio.to_thread(
                extract_reference_from_image,
                image_bytes,
                registry,
                selected_provider=selected,
            )
            if image_bytes
            else None
        )
    except Exception as exc:
        logger.warning("Receipt image processing failed: %s", type(exc).__name__)
        extracted = None

    if extracted is None or extracted.connector is None:
        logger.info("No QR/reference found in receipt image user=%s", user.user_id)
        markup = main_menu_kb(user.language) if len(registry.all()) == 1 else provider_kb(registry, user.language)
        await status_msg.edit_text(
            t(user.language, "photo_no_reference"),
            reply_markup=markup,
        )
        return

    logger.info(
        "Extracted receipt from image source=%s provider=%s ref=%s",
        extracted.source,
        extracted.connector.provider_id,
        extracted.reference,
    )
    await state.clear()
    await status_msg.edit_text(
        t(
            user.language,
            "photo_extracted_checking",
            source=extracted.source.upper(),
            reference=html.escape(extracted.reference),
            provider=html.escape(extracted.connector.get_display_name(user.language)),
        )
    )
    outcome = await verifier.verify_for_user(
        user_id=user.user_id,
        provider_id=extracted.connector.provider_id,
        reference=extracted.reference,
        extra=extracted.extra,
    )
    read_badge = t(
        user.language,
        "photo_read_badge",
        source=extracted.source.upper(),
        reference=html.escape(extracted.reference),
    )
    rendered = f"{read_badge}\n\n{format_verify_outcome(user.language, outcome, registry)}"
    try:
        await status_msg.edit_text(rendered, reply_markup=main_menu_kb(user.language))
    except Exception:
        await message.answer(rendered, reply_markup=main_menu_kb(user.language))


# Receipt screenshot / photo handler (and image files sent as documents).
@router.message(F.photo)
async def msg_receipt_photo(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
) -> None:
    await _process_receipt_image(
        message,
        state,
        file_obj=message.photo[-1],
        db=db,
        registry=registry,
        verifier=verifier,
        settings=settings,
    )


@router.message(F.document, F.document.mime_type.startswith("image/"))
async def msg_receipt_image_document(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    settings: Settings,
) -> None:
    await _process_receipt_image(
        message,
        state,
        file_obj=message.document,
        db=db,
        registry=registry,
        verifier=verifier,
        settings=settings,
    )


# Direct paste anywhere (outside FSM states): auto-detect provider from reference/URL.
@router.message(VerifyFlow.waiting_provider, F.text, ~F.text.startswith("/"))
@router.message(F.text, ~F.text.startswith("/"))
async def msg_autodetect(
    message: Message,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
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
    )
