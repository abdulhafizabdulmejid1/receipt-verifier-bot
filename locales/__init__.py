from __future__ import annotations

import json
from pathlib import Path
from typing import Any

LOCALES_DIR = Path(__file__).resolve().parent
SUPPORTED_LANGUAGES = ("am", "en")

_CACHE: dict[str, dict[str, str]] = {}


def _load(lang: str) -> dict[str, str]:
    if lang not in _CACHE:
        path = LOCALES_DIR / f"{lang}.json"
        if not path.exists():
            path = LOCALES_DIR / "am.json"
        with path.open("r", encoding="utf-8") as fh:
            _CACHE[lang] = json.load(fh)
    return _CACHE[lang]


def t(lang: str | None, key: str, /, **kwargs: Any) -> str:
    """Translate `key` in `lang` (default Amharic) with English fallback."""
    chosen = lang if lang in SUPPORTED_LANGUAGES else "am"
    text = _load(chosen).get(key)
    if text is None and chosen != "en":
        text = _load("en").get(key)
    if text is None:
        return key
    if kwargs:
        try:
            return text.format(**kwargs)
        except KeyError:
            return text
    return text


def all_keys(lang: str) -> set[str]:
    return set(_load(lang).keys())
