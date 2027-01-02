from __future__ import annotations

import html
import math

from connectors.base import VerificationResult, VerificationStatus
from connectors.registry import ConnectorRegistry
from db.models import User
from db.session import Database
from locales import t
from services.masking import mask_account
from services.verifier import VerifyOutcome

_STATUS_KEY_MAP = {
    VerificationStatus.VALID: "status_valid",
    VerificationStatus.NOT_FOUND: "status_not_found",
    VerificationStatus.MISMATCH: "status_mismatch",
    VerificationStatus.PROVIDER_ERROR: "status_provider_error",
    VerificationStatus.PROVIDER_DOWN: "status_provider_down",
    VerificationStatus.CHANGED_PAGE: "status_changed_page",
}


def _short_error_reason(lang: str, error_code: str | None) -> str:
    if error_code == "timeout":
        return t(lang, "err_reason_timeout")
    if error_code == "connect_error":
        return t(lang, "err_reason_connect")
    if error_code == "rate_limited":
        return t(lang, "err_reason_rate_limited")
    if error_code == "cbe_not_returned":
        return t(lang, "err_reason_cbe_not_returned")
    if error_code in {"http_500", "http_502", "http_503", "http_504"}:
        return t(lang, "err_reason_http_5xx", code=error_code.split("_", 1)[1])
    if error_code and error_code.startswith("http_"):
        return t(lang, "err_reason_http_other", code=error_code.split("_", 1)[1])
    return t(lang, "err_reason_unknown")


def format_status_label(lang: str, status: str) -> str:
    key = _STATUS_KEY_MAP.get(status)
    return t(lang, key) if key else html.escape(status)


def format_verify_outcome(
    lang: str,
    outcome: VerifyOutcome,
    registry: ConnectorRegistry,
) -> str:
    if outcome.blocked_reason == "banned":
        return t(lang, "banned_message")
    if outcome.blocked_reason == "invalid_format":
        return t(lang, "invalid_format")
    if outcome.blocked_reason == "unknown_provider":
        return t(lang, "unknown_provider")
    if outcome.blocked_reason == "user_rate_limit":
        secs = max(1, math.ceil(outcome.retry_after))
        return t(lang, "rate_limited_user", seconds=secs)
    if outcome.blocked_reason == "provider_rate_limit":
        secs = max(1, math.ceil(outcome.retry_after))
        return t(lang, "rate_limited_provider", seconds=secs)
    if outcome.blocked_reason == "quota_exceeded":
        return t(lang, "quota_exceeded", used=outcome.used_today, limit=outcome.daily_limit)

    assert outcome.result is not None
    return format_result(
        lang,
        outcome.result,
        registry,
        used_today=outcome.used_today,
        daily_limit=outcome.daily_limit,
        is_paid=outcome.is_paid,
    )


def format_result(
    lang: str,
    res: VerificationResult,
    registry: ConnectorRegistry,
    *,
    used_today: int | None = None,
    daily_limit: int | None = None,
    is_paid: bool = False,
) -> str:
    conn = registry.get(res.provider)
    provider_name = html.escape(conn.get_display_name(lang) if conn else res.provider.upper())
    status_label = format_status_label(lang, res.status)
    lines = [t(lang, "result_header", status_label=status_label)]

    if res.status == VerificationStatus.NOT_FOUND:
        lines.append(f"{t(lang, 'field_provider')}: <b>{provider_name}</b>")
        lines.append(f"{t(lang, 'field_reference')}: <code>{html.escape(res.reference)}</code>")
        lines.append("")
        lines.append(t(lang, "not_found_detail"))
        if res.suggest_receipt_link:
            lines.append("")
            tip_key = "cbe_ask_customer_link" if res.provider == "cbe" else "provider_ask_customer_link"
            lines.append(t(lang, tip_key, provider=provider_name))
    elif res.status == VerificationStatus.PROVIDER_ERROR:
        lines.append(f"{t(lang, 'field_provider')}: <b>{provider_name}</b>")
        lines.append(f"{t(lang, 'field_reference')}: <code>{html.escape(res.reference)}</code>")
        lines.append("")
        reason = _short_error_reason(lang, res.error_code)
        lines.append(t(lang, "provider_error_detail", provider=provider_name, reason=html.escape(reason)))
        if res.suggest_receipt_link:
            lines.append("")
            tip_key = "cbe_ask_customer_link" if res.provider == "cbe" else "provider_ask_customer_link"
            lines.append(t(lang, tip_key, provider=provider_name))
    elif res.status == VerificationStatus.PROVIDER_DOWN:
        lines.append(t(lang, "provider_down_detail", provider=provider_name))
    elif res.status == VerificationStatus.CHANGED_PAGE:
        lines.append(f"{t(lang, 'field_provider')}: <b>{provider_name}</b>")
        lines.append(f"{t(lang, 'field_reference')}: <code>{html.escape(res.reference)}</code>")
        lines.append("")
        lines.append(t(lang, "changed_page_detail", provider=provider_name))
    else:
        # VALID or MISMATCH
        lines.append(f"{t(lang, 'field_provider')}: <b>{provider_name}</b>")
        lines.append(f"{t(lang, 'field_reference')}: <code>{html.escape(res.reference)}</code>")
        if res.amount is not None:
            currency = html.escape(res.currency or "ETB")
            lines.append(f"{t(lang, 'field_amount')}: <b>{res.amount:,.2f} {currency}</b>")

        sender_parts = [p for p in (res.sender_name, mask_account(res.sender_account)) if p]
        if sender_parts:
            lines.append(f"{t(lang, 'field_sender')}: {html.escape(' | '.join(sender_parts))}")

        receiver_parts = [p for p in (res.receiver_name, mask_account(res.receiver_account)) if p]
        if receiver_parts:
            lines.append(f"{t(lang, 'field_receiver')}: {html.escape(' | '.join(receiver_parts))}")

        if res.transaction_date:
            lines.append(f"{t(lang, 'field_date')}: {html.escape(res.transaction_date)}")
        if res.raw_status:
            lines.append(f"{t(lang, 'field_raw_status')}: {html.escape(res.raw_status)}")

        if res.mismatches:
            lines.append("")
            lines.append(t(lang, "mismatch_header"))
            for field_key, expected, actual in res.mismatches:
                label = t(lang, f"mismatch_field_{field_key}")
                lines.append(
                    t(
                        lang,
                        "mismatch_row",
                        field=html.escape(label),
                        expected=html.escape(expected),
                        actual=html.escape(actual),
                    )
                )

    if res.is_duplicate:
        lines.append("")
        lines.append(
            t(
                lang,
                "duplicate_warning",
                first_seen=html.escape(res.duplicate_first_seen or "previously"),
            )
        )

    if res.from_cache:
        lines.append("")
        lines.append(f"<i>{t(lang, 'cache_badge')}</i>")

    if daily_limit is not None and used_today is not None:
        lines.append("")
        if is_paid:
            lines.append(f"<i>{t(lang, 'plan_paid_footer')}</i>")
        else:
            lines.append(f"<i>{t(lang, 'quota_footer', used=used_today, limit=daily_limit)}</i>")

    return "\n".join(lines)


def format_settings_text(lang: str, user: User, db: Database, daily_limit: int) -> str:
    lang_label = "አማርኛ" if lang == "am" else "English"
    active_sub = db.get_active_subscription(user.user_id)
    if active_sub is not None:
        plan_label = t(lang, "plan_paid_label", expires=active_sub.expires_at.strftime("%Y-%m-%d"))
    else:
        plan_label = t(lang, "plan_free_label", limit=daily_limit)

    amount_label = f"{user.expected_amount:,.2f} ETB" if user.expected_amount is not None else t(lang, "not_set")
    if user.expected_receiver:
        raw_rec = user.expected_receiver.strip()
        receiver_label = html.escape(mask_account(raw_rec) if raw_rec.replace(" ", "").replace("+", "").isdigit() else raw_rec)
    else:
        receiver_label = t(lang, "not_set")

    return t(
        lang,
        "settings_title",
        lang=lang_label,
        plan=html.escape(plan_label),
        amount=html.escape(amount_label),
        receiver=receiver_label,
    )


def format_banks_guide(lang: str, registry: ConnectorRegistry) -> str:
    """Simple color-coded column: blue = LINK ONLY, green = LINK / ID."""
    all_conns = registry.all()
    link_only = [c for c in all_conns if c.input_mode == "link_only"]
    link_or_id = [c for c in all_conns if c.input_mode in {"link_or_id", "id_only"}]
    qr_only = [c for c in all_conns if c.input_mode == "qr_only"]

    lines = [t(lang, "banks_guide_title"), ""]
    for conn in link_only:
        name = html.escape(conn.get_short_label(lang))
        badge = html.escape(conn.get_mode_badge(lang))
        lines.append(f"{conn.get_mode_dot()} <b>{name}</b> = {badge}")

    if link_only and link_or_id:
        lines.append("")

    for conn in link_or_id:
        name = html.escape(conn.get_short_label(lang))
        badge = html.escape(conn.get_mode_badge(lang))
        lines.append(f"{conn.get_mode_dot()} <b>{name}</b> = {badge}")

    if qr_only:
        lines.append("")
        for conn in qr_only:
            name = html.escape(conn.get_short_label(lang))
            badge = html.escape(conn.get_mode_badge(lang))
            lines.append(f"{conn.get_mode_dot()} <b>{name}</b> = {badge}")

    lines.append("")
    lines.append(t(lang, "banks_guide_footer"))
    return "\n".join(lines)
