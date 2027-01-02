from __future__ import annotations

import asyncio
import html
import io

from aiogram import Bot, F, Router
from aiogram.filters import Command, StateFilter
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery, Message

from bot.keyboards import admin_providers_kb
from bot.states import AdminFlow
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.circuit_breaker import CircuitBreaker
from services.config import Settings
from services.receipt_image import (
    analyze_receipt_image,
    format_debug_trace,
    is_image_document,
    pick_largest_photo,
)

router = Router(name="admin")


def _is_admin(user_id: int, settings: Settings) -> bool:
    return user_id in settings.admin_ids


@router.message(Command("stats"))
async def cmd_stats(message: Message, db: Database, settings: Settings) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    stats = db.get_stats()
    await message.answer(t(user.language, "admin_stats", **stats))


@router.message(Command("grant"))
async def cmd_grant(message: Message, db: Database, settings: Settings) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    parts = (message.text or "").split()
    if len(parts) != 3:
        await message.answer(t(user.language, "admin_usage_grant"))
        return
    try:
        target_id = int(parts[1])
        days = int(parts[2])
        if days <= 0 or days > 3650:
            raise ValueError("days out of range")
    except ValueError:
        await message.answer(t(user.language, "admin_usage_grant"))
        return

    sub = db.grant_subscription(target_id, days, granted_by=user.user_id)
    await message.answer(
        t(
            user.language,
            "admin_grant_ok",
            user_id=target_id,
            days=days,
            expires=sub.expires_at.strftime("%Y-%m-%d %H:%M UTC"),
        )
    )


@router.message(Command("ban"))
async def cmd_ban(message: Message, db: Database, settings: Settings) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer(t(user.language, "admin_usage_ban"))
        return
    try:
        target_id = int(parts[1])
    except ValueError:
        await message.answer(t(user.language, "admin_usage_ban"))
        return

    db.set_banned(target_id, True)
    await message.answer(t(user.language, "admin_ban_ok", user_id=target_id))


@router.message(Command("unban"))
async def cmd_unban(message: Message, db: Database, settings: Settings) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    parts = (message.text or "").split()
    if len(parts) != 2:
        await message.answer(t(user.language, "admin_usage_unban"))
        return
    try:
        target_id = int(parts[1])
    except ValueError:
        await message.answer(t(user.language, "admin_usage_unban"))
        return

    db.set_banned(target_id, False)
    await message.answer(t(user.language, "admin_unban_ok", user_id=target_id))


def _render_providers_text(
    lang: str,
    db: Database,
    registry: ConnectorRegistry,
    circuit_breaker: CircuitBreaker,
) -> tuple[str, set[str]]:
    lines = [t(lang, "admin_providers_title")]
    down_ids: set[str] = set()
    for conn in registry.all():
        st = db.get_provider_state(conn.provider_id)
        is_open = circuit_breaker.is_open(conn.provider_id)
        recent = circuit_breaker.recent_failures(conn.provider_id)
        badge = "🔴 DOWN" if is_open else "🟢 UP"
        if is_open:
            down_ids.add(conn.provider_id)
        err_part = f"\n  last_error: <code>{html.escape(st.last_error)}</code>" if st.last_error else ""
        window_mins = max(1, circuit_breaker.window_seconds // 60)
        lines.append(
            f"• <b>{html.escape(conn.get_display_name(lang))}</b>: {badge} "
            f"(failures in {window_mins}m: {len(recent)}/{circuit_breaker.threshold}){err_part}"
        )
    return "\n".join(lines), down_ids


@router.message(Command("debug"))
async def cmd_debug(
    message: Message,
    db: Database,
    registry: ConnectorRegistry,
    circuit_breaker: CircuitBreaker,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return

    lines = [t(user.language, "admin_debug_title")]
    for conn in registry.all():
        st = db.get_provider_state(conn.provider_id)
        is_open = circuit_breaker.is_open(conn.provider_id)
        recent = circuit_breaker.recent_failures(conn.provider_id)
        badge = "🔴 DOWN" if is_open else "🟢 UP"

        if st.last_response_time_ms is not None:
            rt = (
                f"{st.last_response_time_ms / 1000:.2f}s"
                if st.last_response_time_ms >= 1000
                else f"{st.last_response_time_ms:.0f}ms"
            )
        else:
            rt = "—"

        last_ok = st.last_success_at.strftime("%Y-%m-%d %H:%M:%S UTC") if st.last_success_at else "—"
        last_err = html.escape(st.last_error) if st.last_error else "—"
        last_err_at = (
            f" ({st.last_error_at.strftime('%Y-%m-%d %H:%M:%S UTC')})"
            if st.last_error_at
            else ""
        )

        lines.append(
            f"<b>{html.escape(conn.get_display_name(user.language))}</b> — {badge}\n"
            f"  • {t(user.language, 'debug_failures')}: {len(recent)}/{circuit_breaker.threshold}\n"
            f"  • {t(user.language, 'debug_response_time')}: <code>{rt}</code>\n"
            f"  • {t(user.language, 'debug_last_success')}: <code>{last_ok}</code>\n"
            f"  • {t(user.language, 'debug_last_error')}: <code>{last_err}</code>{last_err_at}\n"
        )
    await message.answer("\n".join(lines))


@router.message(Command("debugimage"))
async def cmd_debugimage(
    message: Message,
    state: FSMContext,
    db: Database,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    await state.set_state(AdminFlow.waiting_debug_image)
    await message.answer(t(user.language, "debugimage_prompt"))


@router.message(
    StateFilter(AdminFlow.waiting_debug_image),
    lambda msg: bool(msg.photo) or is_image_document(msg.document),
)
async def msg_debugimage_photo(
    message: Message,
    state: FSMContext,
    bot: Bot,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    await state.clear()
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return

    status_msg = await message.answer(t(user.language, "debugimage_working"))
    buf = io.BytesIO()
    source_kind = "photo"
    selected_info: str | None = None
    try:
        if message.photo:
            largest, selected_info = pick_largest_photo(list(message.photo))
            await bot.download(largest, destination=buf)
        else:
            source_kind = f"document ({message.document.mime_type or 'unknown'})"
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
                debug=True,
            ),
            timeout=25.0,
        )
        chunks = format_debug_trace(analysis)
    except asyncio.TimeoutError:
        chunks = ["⏱ <b>/debugimage</b> timed out after 25s while running QR/OCR passes."]
    except Exception as exc:
        chunks = [f"⚠️ <b>/debugimage</b> error: <code>{html.escape(type(exc).__name__)}: {html.escape(str(exc)[:300])}</code>"]
    finally:
        buf.close()

    try:
        await status_msg.edit_text(chunks[0])
    except Exception:
        await message.answer(chunks[0])
    for extra_chunk in chunks[1:]:
        await message.answer(extra_chunk)


@router.message(Command("providers"))
async def cmd_providers(
    message: Message,
    db: Database,
    registry: ConnectorRegistry,
    circuit_breaker: CircuitBreaker,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(message.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await message.answer(t(user.language, "admin_only"))
        return
    text, down_ids = _render_providers_text(user.language, db, registry, circuit_breaker)
    kb = admin_providers_kb(registry, down_ids, user.language) if down_ids else None
    await message.answer(text, reply_markup=kb)


@router.callback_query(F.data.startswith("admin:reset:"))
async def cb_reset_provider(
    callback: CallbackQuery,
    db: Database,
    registry: ConnectorRegistry,
    circuit_breaker: CircuitBreaker,
    settings: Settings,
) -> None:
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if not _is_admin(user.user_id, settings):
        await callback.answer(t(user.language, "admin_only"), show_alert=True)
        return
    provider_id = callback.data.split(":", 2)[2]
    conn = registry.get(provider_id)
    if conn is None:
        await callback.answer()
        return
    circuit_breaker.force_reset(provider_id)
    text, down_ids = _render_providers_text(user.language, db, registry, circuit_breaker)
    kb = admin_providers_kb(registry, down_ids, user.language) if down_ids else None
    await callback.message.edit_text(text, reply_markup=kb)
    await callback.answer(t(user.language, "provider_reset_ok", provider=conn.get_display_name(user.language)))
