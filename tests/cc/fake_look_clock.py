from __future__ import annotations

import threading

REAL_PAUSE_S = 0.005


class FakeLookClock:
    """Time that moves only when a test advances it; waits return after a short real pause so waiters re-check."""

    def __init__(self) -> None:
        self._now = 0.0
        self._lock = threading.Lock()

    def now(self) -> float:
        with self._lock:
            return self._now

    def wait(self, condition: threading.Condition, seconds: float) -> None:
        condition.wait(REAL_PAUSE_S)

    def advance(self, seconds: float) -> None:
        with self._lock:
            self._now += seconds
