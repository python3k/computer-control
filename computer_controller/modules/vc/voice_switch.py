from __future__ import annotations

import threading
import time
from typing import Callable, Literal

from .models import TurnMode

OffReason = Literal["start_up", "idle", "key", "toggle"]


class VoiceSwitch:
    """The voice switch, whether a caller enabled it, the turn mode of the last start, and the idle clock, under one
    lock.

    Nothing here knows who calls: a start, a toggle or the idle end changes these values, and the caller acts on
    the microphone and the voice without holding the lock. A start or a toggle on enables the voice for the key; a
    toggle off or the idle end takes that back; the key's own switches leave it as it is. A call muted by the key has
    only its microphone closed, so VC may still speak in it. The idle clock runs while the voice is on and while a
    call is muted by the key.
    """

    def __init__(self, clock: Callable[[], float] = time.monotonic) -> None:
        self._lock = threading.Lock()
        self._clock = clock
        self._voice_on = False
        self._enabled_by_caller = False
        self._off_reason: OffReason | None = "start_up"
        self._mode: TurnMode = "continuous"
        self._last_activity_at = clock()

    def start(self, mode: TurnMode) -> bool:
        with self._lock:
            was_on = self._voice_on
            self._voice_on = True
            self._enabled_by_caller = True
            self._off_reason = None
            self._mode = mode
            self._last_activity_at = self._clock()
        return was_on

    def set_voice(self, on: bool, switched_by: OffReason) -> bool:
        with self._lock:
            was_on = self._voice_on
            self._voice_on = on
            if switched_by != "key":
                self._enabled_by_caller = on
            self._off_reason = None if on else switched_by
            if on and not was_on:
                self._last_activity_at = self._clock()
        return was_on

    def end_muted_call(self) -> None:
        with self._lock:
            self._enabled_by_caller = False

    @property
    def voice_on(self) -> bool:
        with self._lock:
            return self._voice_on

    @property
    def may_speak(self) -> bool:
        with self._lock:
            muted_by_the_key = self._off_reason == "key" and self._enabled_by_caller
            return self._voice_on or muted_by_the_key

    @property
    def enabled_by_caller(self) -> bool:
        with self._lock:
            return self._enabled_by_caller

    @property
    def off_reason(self) -> OffReason | None:
        with self._lock:
            return self._off_reason

    @property
    def mode(self) -> TurnMode:
        with self._lock:
            return self._mode

    def touch(self) -> None:
        with self._lock:
            self._last_activity_at = self._clock()

    def idle_for_s(self) -> float | None:
        with self._lock:
            if not self._voice_on:
                return None
            return max(0.0, self._clock() - self._last_activity_at)

    def idle_too_long(self, busy: bool, idle_limit_s: float) -> bool:
        now = self._clock()
        with self._lock:
            if not self._voice_on and not self._enabled_by_caller:
                return False
            if busy:
                self._last_activity_at = now
                return False
            return now - self._last_activity_at >= idle_limit_s
