from __future__ import annotations

import asyncio
import html
import logging
import os
from http.server import BaseHTTPRequestHandler, HTTPServer
import threading

from aiogram import Bot, Dispatcher
from aiogram.client.default import DefaultBotProperties
from aiogram.enums import ParseMode
from aiogram.exceptions import TelegramBadRequest, TelegramNetworkError
from aiogram.fsm.storage.memory import MemoryStorage
from aiogram.types import ErrorEvent

from bot.handlers import admin, history, settings as settings_handler, start, verify
from connectors.registry import build_default_registry
from db.session import Database
from locales import t
from services.ai_support import AISupportService
from services.circuit_breaker import CircuitBreaker
from services.config import load_settings
from services.masking import redact_accounts_in_text
from services.receipt_image import RAPIDOCR_MEMORY_NOTE, probe_image_stack
from services.verifier import VerificationService


class AccountMaskingLogFilter(logging.Filter):
    """Ensure account/phone numbers are always masked in logs."""

    def filter(self, record: logging.LogRecord) -> bool:
        msg = record.getMessage()
        masked = redact_accounts_in_text(msg)
        if masked != msg:
            record.msg = masked
            record.args = ()
        return True


def configure_logging(level_name: str) -> None:
    level = getattr(logging, level_name.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s [%(levelname)s] %(name)s: %(message)s",
    )
    root = logging.getLogger()
    mask_filter = AccountMaskingLogFilter()
    for handler in root.handlers:
        handler.addFilter(mask_filter)


def build_dispatcher(
    *,
    db: Database,
    settings,
    bot: Bot | None = None,
) -> Dispatcher:
    registry = build_default_registry(
        timeout_seconds=settings.http_timeout_seconds,
        max_retries=settings.http_max_retries,
    )
    circuit_breaker = CircuitBreaker(
        db,
        threshold=settings.circuit_breaker_threshold,
        window_seconds=settings.circuit_breaker_window_seconds,
        cooldown_seconds=settings.circuit_breaker_cooldown_seconds,
    )

    async def notify_admins_provider_down(provider_id: str, error_text: str) -> None:
        if bot is None or not settings.admin_ids:
            return
        conn = registry.get(provider_id)
        for admin_id in settings.admin_ids:
            admin_user = db.get_user(admin_id)
            lang = admin_user.language if admin_user else settings.default_language
            provider_label = conn.get_display_name(lang) if conn else provider_id.upper()
            alert = t(
                lang,
                "admin_alert_down",
                provider=html.escape(provider_label),
                threshold=settings.circuit_breaker_threshold,
                error=html.escape(redact_accounts_in_text(error_text)),
            )
            await bot.send_message(admin_id, alert)

    verifier = VerificationService(
        db=db,
        registry=registry,
        settings=settings,
        circuit_breaker=circuit_breaker,
        on_provider_down=notify_admins_provider_down,
    )
    ai_support = AISupportService(
        api_key=settings.gemini_api_key,
        model=settings.gemini_model,
        registry=registry,
        free_daily_limit=settings.free_daily_limit,
    )

    dp = Dispatcher(storage=MemoryStorage())
    dp.workflow_data.update(
        {
            "db": db,
            "settings": settings,
            "registry": registry,
            "circuit_breaker": circuit_breaker,
            "verifier": verifier,
            "ai_support": ai_support,
        }
    )

    # Order matters: verify has the fallback auto-detect text handler.
    dp.include_router(start.router)
    dp.include_router(admin.router)
    dp.include_router(history.router)
    dp.include_router(settings_handler.router)
    dp.include_router(verify.router)

    @dp.errors()
    async def on_error(event: ErrorEvent) -> bool:
        exc = event.exception
        if isinstance(exc, TelegramNetworkError):
            logging.getLogger(__name__).warning("Temporary Telegram network error: %s", exc)
            return True
        if isinstance(exc, TelegramBadRequest) and any(
            msg in str(exc).lower()
            for msg in ("message is not modified", "query is too old", "message to edit not found")
        ):
            logging.getLogger(__name__).debug("Ignored harmless TelegramBadRequest: %s", exc)
            return True
        logging.getLogger(__name__).exception("Unhandled bot error", exc_info=exc)
        return True

    return dp


def _start_health_server_if_port_set() -> HTTPServer | None:
    """Start a tiny /health HTTP endpoint when hosting platforms (e.g. AletCloud) inject PORT."""
    raw_port = os.getenv("PORT", "").strip()
    if not raw_port:
        return None
    try:
        port = int(raw_port)
    except ValueError:
        return None

    class _HealthHandler(BaseHTTPRequestHandler):
        def do_GET(self) -> None:  # noqa: N802
            body = b'{"status":"ok"}'
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def do_HEAD(self) -> None:  # noqa: N802
            self.send_response(200)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", "15")
            self.end_headers()

        def log_message(self, format: str, *args) -> None:  # silence noisy probe logs
            return

    server = HTTPServer(("0.0.0.0", port), _HealthHandler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    logging.getLogger(__name__).info("Health check endpoint listening on 0.0.0.0:%d", port)
    return server


async def main() -> None:
    settings = load_settings()
    configure_logging(settings.log_level)
    logger = logging.getLogger(__name__)

    if not settings.bot_token:
        raise SystemExit("BOT_TOKEN is missing. Copy .env.example to .env and set BOT_TOKEN.")

    health_server = _start_health_server_if_port_set()
    db = Database(settings.database_url, tz_name=settings.app_timezone)
    db.init()

    bot = Bot(
        token=settings.bot_token,
        default=DefaultBotProperties(parse_mode=ParseMode.HTML),
    )
    dp = build_dispatcher(db=db, settings=settings, bot=bot)

    logger.info(
        "Starting Receipt Verifier Bot (banks=%d, default_lang=%s, admins=%d, cheki_fallback=%s, ai_support=%s)",
        len(dp.workflow_data["registry"].ids()),
        settings.default_language,
        len(settings.admin_ids),
        settings.cheki_fallback_enabled,
        bool(settings.gemini_api_key),
    )
    img_stack = probe_image_stack()
    ti = img_stack["tesseract"]
    if ti.available:
        logger.info(
            "Image OCR stack: tesseract=%r langs=%s zxing-cpp=%s opencv=%s pillow=%s rapidocr=%s (%s)",
            ti.version,
            ",".join(ti.languages) or "none",
            img_stack["zxing_cpp"],
            img_stack["opencv"],
            img_stack["pillow"],
            img_stack["rapidocr"] or "missing",
            RAPIDOCR_MEMORY_NOTE,
        )
        if not {"eng", "amh"}.issubset(set(ti.languages)):
            logger.warning("Tesseract missing expected languages (eng/amh). Found: %s", ti.languages)
    else:
        logger.warning(
            "Tesseract NOT available (%s)! Fallback rapidocr=%s zxing-cpp=%s opencv=%s",
            ti.error,
            img_stack["rapidocr"] or "missing",
            img_stack["zxing_cpp"],
            img_stack["opencv"],
        )
    try:
        await dp.start_polling(bot)
    finally:
        if health_server is not None:
            health_server.shutdown()
        await bot.session.close()
        db.dispose()


if __name__ == "__main__":
    asyncio.run(main())
