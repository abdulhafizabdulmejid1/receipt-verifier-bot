from __future__ import annotations

import re

# Matches standalone account/phone-like digit runs of 8+ digits in free text/logs.
_LONG_DIGIT_RE = re.compile(r"(?<!\w)(\+?\d[\d\s-]{6,}\d)(?!\w)")


def mask_account(value: str | None) -> str:
    """Mask an account or phone number, preserving prefix and last 4 digits.

    Examples:
        "10001234561234" -> "1000****1234"
        "251911223344"   -> "2519****3344"
        "1****6171"      -> "1****6171"  (already masked)
        "123456"         -> "**3456"
    """
    if not value:
        return ""
    cleaned = value.strip()
    if not cleaned:
        return ""

    # If the provider already masked it with asterisks, keep it as-is.
    if "*" in cleaned:
        return cleaned

    digits_only = re.sub(r"[\s-]", "", cleaned)
    has_plus = digits_only.startswith("+")
    core = digits_only[1:] if has_plus else digits_only

    if not core.isdigit():
        # Mixed alphanumeric account: reveal at most 4 chars at end.
        if len(core) <= 4:
            return "*" * len(core)
        prefix = core[:2] if len(core) >= 8 else ""
        return f"{'+' if has_plus else ''}{prefix}****{core[-4:]}"

    n = len(core)
    if n <= 4:
        return "*" * n
    if n <= 7:
        return f"{'+' if has_plus else ''}{'*' * (n - 4)}{core[-4:]}"
    if n <= 10:
        return f"{'+' if has_plus else ''}{core[:2]}****{core[-4:]}"
    return f"{'+' if has_plus else ''}{core[:4]}****{core[-4:]}"


def redact_accounts_in_text(text: str) -> str:
    """Redact account/phone-number-like digit sequences inside log messages."""
    if not text:
        return text

    def _repl(match: re.Match[str]) -> str:
        raw = match.group(1)
        digits = re.sub(r"[^\d]", "", raw)
        if len(digits) < 9:
            return raw
        return mask_account(raw)

    return _LONG_DIGIT_RE.sub(_repl, text)
