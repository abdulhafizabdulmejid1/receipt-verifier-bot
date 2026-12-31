from __future__ import annotations

import json
from datetime import datetime, timedelta
from typing import Callable

from db.models import utcnow
from db.session import Database


def _parse_timestamps(raw_json: str | None) -> list[datetime]:
    if not raw_json:
        return []
    try:
        items = json.loads(raw_json)
    except (ValueError, TypeError):
        return []
    out: list[datetime] = []
    for item in items:
        if isinstance(item, str):
            try:
                out.append(datetime.fromisoformat(item))
            except ValueError:
                continue
    return out


def _dump_timestamps(timestamps: list[datetime]) -> str:
    return json.dumps([ts.isoformat() for ts in timestamps])


class CircuitBreaker:
    """Opens only after `threshold` failures within `window_seconds` (default: 3 in 5 min),
    and closes automatically after `cooldown_seconds` (default: 2 min)."""

    def __init__(
        self,
        db: Database,
        *,
        threshold: int = 3,
        window_seconds: int = 300,
        cooldown_seconds: int = 120,
        clock: Callable[[], datetime] | None = None,
    ):
        self.db = db
        self.threshold = threshold
        self.window_seconds = window_seconds
        self.cooldown_seconds = cooldown_seconds
        self._clock = clock if clock is not None else utcnow

    def recent_failures(self, provider: str) -> list[datetime]:
        st = self.db.get_provider_state(provider)
        cutoff = self._clock() - timedelta(seconds=self.window_seconds)
        return [ts for ts in _parse_timestamps(st.failure_timestamps_json) if ts >= cutoff]

    def is_open(self, provider: str) -> bool:
        """Return True if the provider is currently DOWN within its cooldown window.

        Automatically closes the breaker once `cooldown_seconds` has elapsed.
        """
        st = self.db.get_provider_state(provider)
        if not st.is_down:
            return False
        if st.down_since is None:
            return True
        now = self._clock()
        if now >= st.down_since + timedelta(seconds=self.cooldown_seconds):
            # Auto-close breaker after cooldown expires so traffic resumes cleanly.
            self.db.save_provider_state(
                provider,
                is_down=False,
                consecutive_failures=0,
                failure_timestamps_json="[]",
                down_since=None,
            )
            return False
        return True

    def record_success(self, provider: str, response_time_ms: float | None = None) -> bool:
        """Record a healthy response. Returns True if provider transitioned from DOWN -> UP."""
        st = self.db.get_provider_state(provider)
        was_down = st.is_down
        now = self._clock()
        self.db.save_provider_state(
            provider,
            is_down=False,
            consecutive_failures=0,
            failure_timestamps_json="[]",
            last_response_time_ms=response_time_ms,
            last_success_at=now,
            down_since=None,
        )
        return was_down

    def record_failure(
        self,
        provider: str,
        error_message: str,
        response_time_ms: float | None = None,
    ) -> tuple[bool, bool]:
        """Record a failure within the sliding window.

        Returns (is_now_down, transitioned_to_down).
        """
        st = self.db.get_provider_state(provider)
        was_down = st.is_down
        now = self._clock()
        cutoff = now - timedelta(seconds=self.window_seconds)

        # Keep only failures inside the sliding window (e.g. last 5 minutes).
        recent = [ts for ts in _parse_timestamps(st.failure_timestamps_json) if ts >= cutoff]
        recent.append(now)
        recent = recent[-max(self.threshold * 2, 10) :]

        now_down = was_down or len(recent) >= self.threshold
        down_since = st.down_since if was_down and st.down_since else (now if now_down else None)

        self.db.save_provider_state(
            provider,
            is_down=now_down,
            consecutive_failures=len(recent),
            failure_timestamps_json=_dump_timestamps(recent),
            last_error=error_message,
            last_error_at=now,
            last_response_time_ms=response_time_ms,
            down_since=down_since,
        )
        transitioned = (not was_down) and now_down
        return now_down, transitioned

    def force_reset(self, provider: str) -> None:
        self.db.save_provider_state(
            provider,
            is_down=False,
            consecutive_failures=0,
            failure_timestamps_json="[]",
            down_since=None,
        )
