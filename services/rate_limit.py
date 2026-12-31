from __future__ import annotations

import threading
import time
from collections import defaultdict, deque
from typing import Callable


class SlidingWindowRateLimiter:
    """In-memory sliding-window rate limiter supporting per-user and per-provider caps."""

    def __init__(
        self,
        max_calls: int,
        window_seconds: float = 60.0,
        clock: Callable[[], float] | None = None,
    ):
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self._clock = clock if clock is not None else time.monotonic
        self._events: dict[str, deque[float]] = defaultdict(deque)
        self._lock = threading.Lock()

    def allow(self, key: str) -> tuple[bool, float]:
        """Attempt to consume one slot for `key`.

        Returns (allowed, retry_after_seconds).
        """
        now = self._clock()
        cutoff = now - self.window_seconds
        with self._lock:
            q = self._events[key]
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= self.max_calls:
                retry_after = max(0.0, (q[0] + self.window_seconds) - now)
                return False, retry_after
            q.append(now)
            return True, 0.0

    def reset(self, key: str | None = None) -> None:
        with self._lock:
            if key is None:
                self._events.clear()
            else:
                self._events.pop(key, None)
