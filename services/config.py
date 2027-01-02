from __future__ import annotations

import os
from dataclasses import dataclass, field
from pathlib import Path

from dotenv import load_dotenv

BASE_DIR = Path(__file__).resolve().parent.parent


def _parse_int_list(raw: str) -> list[int]:
    result: list[int] = []
    for part in raw.split(","):
        part = part.strip()
        if not part:
            continue
        try:
            result.append(int(part))
        except ValueError:
            continue
    return result


def _parse_bool(raw: str, default: bool = False) -> bool:
    if not raw:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


@dataclass(frozen=True)
class Settings:
    bot_token: str = ""
    admin_ids: list[int] = field(default_factory=list)
    database_url: str = "sqlite:///./receipt_verifier.db"
    default_language: str = "am"
    http_timeout_seconds: float = 8.0
    http_max_retries: int = 1
    verify_hard_timeout_seconds: float = 20.0
    cache_ttl_hours: int = 24
    rate_limit_user_per_min: int = 10
    rate_limit_provider_per_min: int = 30
    # 0 = completely free & unlimited for everyone
    free_daily_limit: int = 0
    circuit_breaker_threshold: int = 3
    circuit_breaker_window_seconds: int = 300
    circuit_breaker_cooldown_seconds: int = 120
    app_timezone: str = "Africa/Addis_Ababa"
    cheki_fallback_enabled: bool = False
    cheki_base_url: str = "https://cheki.et"
    gemini_api_key: str = ""
    gemini_model: str = "gemini-helium"
    log_level: str = "INFO"


def load_settings(env_path: Path | None = None) -> Settings:
    """Load runtime settings from .env / environment variables."""
    target = env_path if env_path is not None else BASE_DIR / ".env"
    load_dotenv(dotenv_path=target, override=False)

    lang = os.getenv("DEFAULT_LANGUAGE", "am").strip().lower()
    if lang not in {"am", "en"}:
        lang = "am"

    return Settings(
        bot_token=os.getenv("BOT_TOKEN", "").strip(),
        admin_ids=_parse_int_list(os.getenv("ADMIN_IDS", "")),
        database_url=os.getenv("DATABASE_URL", "sqlite:///./receipt_verifier.db").strip(),
        default_language=lang,
        http_timeout_seconds=float(os.getenv("HTTP_TIMEOUT_SECONDS", "8")),
        http_max_retries=int(os.getenv("HTTP_MAX_RETRIES", "1")),
        verify_hard_timeout_seconds=float(os.getenv("VERIFY_HARD_TIMEOUT_SECONDS", "20")),
        cache_ttl_hours=int(os.getenv("CACHE_TTL_HOURS", "24")),
        rate_limit_user_per_min=int(os.getenv("RATE_LIMIT_USER_PER_MIN", "10")),
        rate_limit_provider_per_min=int(os.getenv("RATE_LIMIT_PROVIDER_PER_MIN", "30")),
        free_daily_limit=int(os.getenv("FREE_DAILY_LIMIT", "0")),
        circuit_breaker_threshold=int(os.getenv("CIRCUIT_BREAKER_THRESHOLD", "3")),
        circuit_breaker_window_seconds=int(os.getenv("CIRCUIT_BREAKER_WINDOW_SECONDS", "300")),
        circuit_breaker_cooldown_seconds=int(os.getenv("CIRCUIT_BREAKER_COOLDOWN_SECONDS", "120")),
        app_timezone=os.getenv("APP_TIMEZONE", "Africa/Addis_Ababa").strip() or "Africa/Addis_Ababa",
        cheki_fallback_enabled=_parse_bool(os.getenv("CHEKI_FALLBACK_ENABLED", "false")),
        cheki_base_url=os.getenv("CHEKI_BASE_URL", "https://cheki.et").strip() or "https://cheki.et",
        gemini_api_key=os.getenv("GEMINI_API_KEY", "").strip(),
        gemini_model=os.getenv("GEMINI_MODEL", "gemini-helium").strip() or "gemini-helium",
        log_level=os.getenv("LOG_LEVEL", "INFO").strip().upper() or "INFO",
    )
