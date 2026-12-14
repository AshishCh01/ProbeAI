"""Shared sliding-window rate limiter and Gemini error log capture for Phase 2 scripts."""

import asyncio
import logging
import time
from collections import deque


class SlidingWindowRateLimiter:
    """Enforces <= max_calls Gemini API calls per window_seconds (plus min_gap_s between bursts)."""

    def __init__(self, max_calls: int = 10, window_seconds: float = 62.0, min_gap_s: float = 1.5):
        self.max_calls = max_calls
        self.window_seconds = window_seconds
        self.min_gap_s = min_gap_s
        self._timestamps: deque[float] = deque()
        self._last_acquire: float = 0.0

    def _prune(self, now: float) -> None:
        cutoff = now - self.window_seconds
        while self._timestamps and self._timestamps[0] <= cutoff:
            self._timestamps.popleft()

    def _next_wait(self, n: int) -> float:
        now = time.monotonic()
        self._prune(now)
        wait_s = 0.0
        if self._last_acquire > 0.0:
            gap = (self._last_acquire + self.min_gap_s) - now
            if gap > wait_s:
                wait_s = gap
        if len(self._timestamps) + n > self.max_calls:
            overflow = (len(self._timestamps) + n) - self.max_calls
            idx = min(overflow - 1, len(self._timestamps) - 1)
            target = self._timestamps[idx] + self.window_seconds + 0.15
            win_wait = target - now
            if win_wait > wait_s:
                wait_s = win_wait
        return max(0.0, wait_s)

    def _record(self, n: int) -> None:
        now = time.monotonic()
        self._prune(now)
        for _ in range(n):
            self._timestamps.append(now)
        self._last_acquire = now

    async def acquire(self, n: int = 1) -> float:
        total_slept = 0.0
        while True:
            wait_s = self._next_wait(n)
            if wait_s <= 0.0:
                self._record(n)
                return total_slept
            await asyncio.sleep(wait_s)
            total_slept += wait_s

    def acquire_sync(self, n: int = 1) -> float:
        total_slept = 0.0
        while True:
            wait_s = self._next_wait(n)
            if wait_s <= 0.0:
                self._record(n)
                return total_slept
            time.sleep(wait_s)
            total_slept += wait_s


class GeminiErrorCapture(logging.Handler):
    """Captures 429/503 and other Gemini warnings logged by backend modules."""

    def __init__(self, level: int = logging.WARNING):
        super().__init__(level=level)
        self.events: list[dict] = []

    def emit(self, record: logging.LogRecord) -> None:
        msg = self.format(record)
        if any(tok in msg for tok in ("429", "503", "RESOURCE_EXHAUSTED", "UNAVAILABLE", "Gemini", "failed")):
            self.events.append(
                {
                    "logger": record.name,
                    "level": record.levelname,
                    "message": msg,
                }
            )

    def pop_all(self) -> list[dict]:
        out = list(self.events)
        self.events.clear()
        return out
