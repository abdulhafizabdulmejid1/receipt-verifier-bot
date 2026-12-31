from __future__ import annotations

import html

from aiogram import F, Router
from aiogram.fsm.context import FSMContext
from aiogram.types import CallbackQuery

from bot.formatters import format_status_label
from bot.keyboards import back_home_kb
from connectors.registry import ConnectorRegistry
from db.session import Database
from locales import t
from services.config import Settings

router = Router(name="history")


@router.callback_query(F.data == "menu:history")
async def cb_history(
    callback: CallbackQuery,
    state: FSMContext,
    db: Database,
    registry: ConnectorRegistry,
    settings: Settings,
) -> None:
    await state.clear()
    user = db.get_or_create_user(callback.from_user.id, default_language=settings.default_language)
    if user.is_banned:
        await callback.answer(t(user.language, "banned_message"), show_alert=True)
        return

    rows = db.get_user_history(user.user_id, limit=10)
    if not rows:
        await callback.message.edit_text(
            t(user.language, "history_empty"),
            reply_markup=back_home_kb(user.language),
        )
        await callback.answer()
        return

    lines = [t(user.language, "history_title")]
    for chk in rows:
        conn = registry.get(chk.provider)
        p_name = html.escape(conn.get_display_name(user.language) if conn else chk.provider.upper())
        status_label = format_status_label(user.language, chk.result)
        ts = chk.created_at.strftime("%Y-%m-%d %H:%M")
        lines.append(
            f"• {status_label} | <b>{p_name}</b>\n"
            f"  <code>{html.escape(chk.reference)}</code> — <i>{ts}</i>"
        )

    await callback.message.edit_text(
        "\n".join(lines),
        reply_markup=back_home_kb(user.language),
    )
    await callback.answer()
