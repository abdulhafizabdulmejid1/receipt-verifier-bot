from __future__ import annotations

import asyncio
import html
import io
import logging

from aiogram import Bot, F, Router
from aiogram.filters import StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.formatters import format_verify_outcome
from bot.keyboards import cancel_kb, main_menu_kb, provider_kb
from bot.states import VerifyFlow
from connectors.base import ReceiptConnector
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.ai_support import AISupportService, looks_like_natural_question
from services.config import Settings
from services.receipt_image import (
    analyze_receipt_image,
    get_display_source,
    get_provider_display_label,
    is_image_document,
    pick_largest_photo,
)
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


async def _append_ai_note(
    base_text: str,
    *,
    ai_support: AISupportService | None,
    user_id: int,
    provider_name: str,
    issue_summary: str,
    lang: str,
) -> str:
    if ai_support is None:
        return base_text
    note = await ai_support.explain_error(user_id, provider_name, issue_summary, lang=lang)
    if not note:
        return base_text
    return f"{base_text}\n\n💬 {html.escape(note)}"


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
    ai_support: AISupportService | None = None,
    header_prefix: str | None = None,
    status_msg: Message | None = None,
) -> None:
    """Reply 'Checking...' and edit it with the final result (hard-capped timeout)."""
    if status_msg is None:
        status_msg = await message.answer(t(lang, "checking"))
    conn = registry.get(provider_id)
    p_label = conn.short_label or conn.display_name if conn else provider_id.upper()
    try:
        outcome = await verifier.verify_for_user(
            user_id=user_id,
            provider_id=provider_id,
            reference=reference,
            extra=extra,
        )
        if ai_support is not None:
            if outcome.blocked_reason:
                ai_support.record_last_issue(user_id, p_label, outcome.blocked_reason)
            elif outcome.result is not None:
                if outcome.result.status in {"VALID", "MISMATCH"}:
                    ai_support.clear_last_issue(user_id)
                else:
                    detail = outcome.result.error_code or outcome.result.status
                    ai_support.record_last_issue(user_id, p_label, f"{outcome.result.status} ({detail})")
        rendered = format_verify_outcome(lang, outcome, registry)
        if ai_support is not None and outcome.result is not None and outcome.result.status not in {"VALID", "MISMATCH"}:
            detail = outcome.result.error_code or outcome.result.status
            rendered = await _append_ai_note(
                rendered,
                ai_support=ai_support,
                user_id=user_id,
                provider_name=p_label,
                issue_summary=f"{outcome.result.status} ({detail})",
                lang=lang,
            )
    except Exception:
        if ai_support is not None:
            ai_support.record_last_issue(user_id, p_label, "temporary connection error")
        rendered = t(
            lang,
            "provider_error_detail",
            provider=html.escape(provider_id.upper()),
            reason=t(lang, "err_reason_unknown"),
        )

    if header_prefix:
        rendered = f"{header_prefix}\n\n{rendered}"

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

    if selected_provider:
        conn = registry.get(selected_provider)
        if conn is None:
            await state.clear()
            await message.answer(t(user.language, "unknown_provider"), reply_markup=main_menu_kb(user.language))
            return
        if conn.input_mode == "link_only" and not conn.has_receipt_url(raw_text):
            msg_text = await _append_ai_note(
                _link_required_message(user.language, conn),
                ai_support=ai_support,
                user_id=user.user_id,
                provider_name=conn.short_label or conn.display_name,
                issue_summary="sent bare ID instead of full receipt link (link-only bank)",
                lang=user.language,
            )
            await message.answer(msg_text, reply_markup=cancel_kb(user.language))
            return
        extracted = conn.extract_reference(raw_text)
        if extracted is None:
            msg_text = await _append_ai_note(
                _link_required_message(user.language, conn),
                ai_support=ai_support,
                user_id=user.user_id,
                provider_name=conn.short_label or conn.display_name,
                issue_summary="invalid link or ID format",
                lang=user.language,
            )
            await message.answer(msg_text, reply_markup=cancel_kb(user.language))
            return
        ref, extra = extracted
    else:
        detected = registry.auto_detect(raw_text)
        if detected is None:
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
            await message.answer(t(user.language, "unknown_provider"), reply_markup=provider_kb(registry, user.language))
            return
        conn, ref, extra = detected
        if conn.input_mode == "link_only" and not conn.has_receipt_url(raw_text):
            msg_text = await _append_ai_note(
                _link_required_message(user.language, conn),
                ai_support=ai_support,
                user_id=user.user_id,
                provider_name=conn.short_label or conn.display_name,
                issue_summary="sent bare ID instead of full receipt link (link-only bank)",
                lang=user.language,
            )
            await message.answer(msg_text, reply_markup=provider_kb(registry, user.language))
            return

    if not conn.validate_reference(ref):
        msg_text = await _append_ai_note(
            _link_required_message(user.language, conn),
            ai_support=ai_support,
            user_id=user.user_id,
            provider_name=conn.short_label or conn.display_name,
            issue_summary="invalid link or ID format",
            lang=user.language,
        )
        await message.answer(msg_text, reply_markup=cancel_kb(user.language))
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
        ai_support=ai_support,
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
    conn = registry.get(choice)
    if conn is None:
        await callback.answer(t(user.language, "unknown_provider"), show_alert=True)
        return
    await state.set_state(VerifyFlow.waiting_reference)
    await state.update_data(provider_id=choice)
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
    await _handle_reference_input(
        message,
        state,
        selected_provider=data.get("provider_id"),
        db=db,
        registry=registry,
        verifier=verifier,
        settings=settings,
        ai_support=ai_support,
    )


@router.message(
    StateFilter("*"),
    lambda msg: bool(msg.photo) or is_image_document(msg.document),
)
async def msg_receipt_image(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    registry: ConnectorRegistry,
    verifier: VerificationService,
    ai_support: AISupportService,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await state.clear()
        await message.answer(t(user.language, "banned_message"))
        return

    status_msg = await message.answer(t(user.language, "img_checking"))
    buf = io.BytesIO()
    source_kind = "photo"
    selected_info: str | None = None
    try:
        if message.photo:
            largest, selected_info = pick_largest_photo(list(message.photo))
            await bot.download(largest, destination=buf)
        else:
            source_kind = "document"
            selected_info = f"{message.document.file_name or 'unnamed'} ({message.document.file_size or '?'} B)"
            await bot.download(message.document, destination=buf)
        image_bytes = buf.getvalue()
        analysis = await asyncio.wait_for(
            asyncio.to_thread(
                analyze_receipt_image,
                image_bytes,
                registry,
                source_kind=source_kind,
                selected_photo_info=selected_info,
                debug=False,
            ),
            timeout=25.0,
        )
    except asyncio.TimeoutError:
        await state.clear()
        timeout_txt = t(user.language, "img_timeout")
        try:
            await status_msg.edit_text(timeout_txt, reply_markup=main_menu_kb(user.language))
        except Exception:
            await message.answer(timeout_txt, reply_markup=main_menu_kb(user.language))
        return
    except Exception as exc:
        logger.warning("Receipt image read failed: %s", type(exc).__name__)
        await state.clear()
        err_txt = t(user.language, "img_unreadable")
        try:
            await status_msg.edit_text(err_txt, reply_markup=main_menu_kb(user.language))
        except Exception:
            await message.answer(err_txt, reply_markup=main_menu_kb(user.language))
        return
    finally:
        buf.close()

    await state.clear()
    if analysis.decision == "verify" and analysis.chosen is not None:
        cand = analysis.chosen
        src_label = get_display_source(cand)
        read_header = t(
            user.language,
            "img_read_header",
            ref=html.escape(cand.reference),
            source=src_label,
        )
        try:
            await status_msg.edit_text(f"{read_header}\n\n{t(user.language, 'checking')}")
        except Exception:
            pass
        await _run_and_edit_result(
            message,
            lang=user.language,
            user_id=user.user_id,
            provider_id=cand.provider_id,
            reference=cand.reference,
            extra=cand.extra,
            verifier=verifier,
            registry=registry,
            ai_support=ai_support,
            header_prefix=read_header,
            status_msg=status_msg,
        )
        return

    if analysis.decision == "need_link" and analysis.chosen is not None:
        cand = analysis.chosen
        src_label = get_display_source(cand)
        provider_label = get_provider_display_label(cand, registry, user.language)
        if ai_support is not None:
            ai_support.record_last_issue(
                user.user_id,
                provider_label,
                f"read bare ID {cand.reference} from image without receipt link",
            )
        msg_text = t(
            user.language,
            "img_need_link",
            ref=html.escape(cand.reference),
            source=src_label,
            provider=html.escape(provider_label),
        )
        try:
            await status_msg.edit_text(msg_text, reply_markup=main_menu_kb(user.language))
        except Exception:
            await message.answer(msg_text, reply_markup=main_menu_kb(user.language))
        return

    unreadable_txt = t(user.language, "img_unreadable")
    try:
        await status_msg.edit_text(unreadable_txt, reply_markup=main_menu_kb(user.language))
    except Exception:
        await message.answer(unreadable_txt, reply_markup=main_menu_kb(user.language))


# Direct paste anywhere: auto-detect link/ID/SMS or answer questions with AI.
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
