from __future__ import annotations

import os
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Any, Callable, Literal, Protocol

SHORTEST_EVERY_S = 5.0
LONGEST_EVERY_S = 600.0
MOST_LOOKS_ASKED = 500
FAILURES_IN_A_ROW_TO_STOP = 3
BUSY_LOOKS_IN_A_ROW_TO_STOP = 3
LOOKS_KEPT = 3

StopReason = Literal["stop", "camera_off", "cap", "idle", "failed", "camera_busy", "shutdown"]
TakeSnapshot = Callable[[int], dict[str, Any]]


class LookClock(Protocol):
    def now(self) -> float: ...

    def wait(self, condition: threading.Condition, seconds: float) -> None: ...


class MonotonicClock:
    def now(self) -> float:
        return time.monotonic()

    def wait(self, condition: threading.Condition, seconds: float) -> None:
        condition.wait(seconds)


@dataclass(frozen=True, slots=True)
class LookSettings:
    interval_s: float
    max_looks: int
    max_edge_px: int
    idle_s: float


@dataclass(frozen=True, slots=True)
class Look:
    seq: int
    path: str | None
    asked_at: str
    at: str
    dark: bool | None
    took_s: float

    def to_payload(self) -> dict[str, Any]:
        return {"seq": self.seq, "path": self.path, "asked_at": self.asked_at, "at": self.at, "dark": self.dark,
                "took_s": self.took_s}


def _now_iso() -> str:
    moment = datetime.now(timezone.utc)
    return moment.isoformat(timespec="seconds")


def _delete_quietly(path: str) -> None:
    try:
        os.remove(path)
    except OSError:
        pass


class LookRun:
    """One run of timed looks: a still every `interval_s` (start to start, no catching up) until a stop.

    It stops on a stop call, camera mode off, the cap, `FAILURES_IN_A_ROW_TO_STOP` failures in a row,
    `BUSY_LOOKS_IN_A_ROW_TO_STOP` looks in a row that found the camera held outside CC, or `idle_s` after the start
    of the most recent collect. A tick that finds the camera taken inside CC is skipped. Only the last `LOOKS_KEPT`
    images are kept while it runs; when it ends only the newest is kept, until the next run's first look (or its end).
    """

    def __init__(self, number: int, settings: LookSettings, take_snapshot: TakeSnapshot, clock: LookClock,
                 leftovers: list[str] | None = None,
                 delete_file: Callable[[str], None] = _delete_quietly,
                 now_iso: Callable[[], str] = _now_iso) -> None:
        self.number = number
        self._settings = settings
        self._take_snapshot = take_snapshot
        self._clock = clock
        self._leftovers = list(leftovers or [])
        self._delete_file = delete_file
        self._now_iso = now_iso
        self._condition = threading.Condition()
        self._looks = 0
        self._busy_ticks = 0
        self._busy_in_a_row = 0
        self._failures_in_a_row = 0
        self._kept: list[str] = []
        self._newest: Look | None = None
        self._reason: StopReason | None = None
        self._stop_details: dict[str, Any] = {}
        self._pollers = 0
        started = clock.now()
        self._last_collect_started = started
        self._next_due = started
        self._started_at = now_iso()
        self._stopped_at: str | None = None
        self._thread = threading.Thread(target=self._drive, name=f"look-run-{number}", daemon=True)

    def start(self) -> None:
        self._thread.start()

    def join(self, timeout_s: float) -> None:
        self._thread.join(timeout_s)

    @property
    def running(self) -> bool:
        with self._condition:
            return self._reason is None

    @property
    def thread_ended(self) -> bool:
        return not self._thread.is_alive()

    def stop(self, reason: StopReason, **details: Any) -> bool:
        with self._condition:
            return self._end(reason, details)

    def kept_paths(self) -> list[str]:
        with self._condition:
            return [*self._leftovers, *self._kept]

    def next_look(self, after: int, timeout_s: float) -> dict[str, Any]:
        with self._condition:
            self._pollers += 1
            now = self._clock.now()
            self._last_collect_started = now
            deadline = now + timeout_s
            try:
                return self._wait_for_a_look_after(after, deadline)
            finally:
                self._pollers -= 1
                self._condition.notify_all()

    def status(self) -> dict[str, Any]:
        with self._condition:
            newest = None if self._newest is None else self._newest.to_payload()
            return {
                "run": self.number,
                "state": "running" if self._reason is None else "stopped",
                "reason": self._reason,
                "interval_s": self._settings.interval_s,
                "max_looks": self._settings.max_looks,
                "max_edge_px": self._settings.max_edge_px,
                "looks": self._looks,
                "busy_ticks": self._busy_ticks,
                "busy_in_a_row": self._busy_in_a_row,
                "failures_in_a_row": self._failures_in_a_row,
                "collecting": self._pollers > 0,
                "started_at": self._started_at,
                "stopped_at": self._stopped_at,
                "newest": newest,
            }

    def _drive(self) -> None:
        while self._wait_for_the_next_tick():
            asked_at = self._now_iso()
            started = self._clock.now()
            reply = self._take_snapshot(self._settings.max_edge_px)
            finished = self._clock.now()
            took_s = round(finished - started, 2)
            with self._condition:
                self._record(reply, asked_at, took_s)

    def _wait_for_the_next_tick(self) -> bool:
        with self._condition:
            while self._reason is None:
                now = self._clock.now()
                if self._idle(now):
                    self._end("idle", {})
                    return False
                if now >= self._next_due:
                    self._next_due = now + self._settings.interval_s
                    return True
                wake_at = self._next_wake(now)
                self._clock.wait(self._condition, wake_at - now)
            return False

    def _idle(self, now: float) -> bool:
        return now - self._last_collect_started >= self._settings.idle_s

    def _next_wake(self, now: float) -> float:
        idle_at = self._last_collect_started + self._settings.idle_s
        return min(self._next_due, idle_at)

    def _record(self, reply: dict[str, Any], asked_at: str, took_s: float) -> None:
        if self._reason is not None:
            self._discard(reply)
            return
        if reply.get("ok") is True:
            self._record_a_look(reply, asked_at, took_s)
            return
        error = reply.get("error") or {}
        code = error.get("code") if isinstance(error, dict) else None
        if code == "CAMERA_MODE_OFF":
            self._end("camera_off", {"message": error.get("message")})
            return
        if code == "CAMERA_BUSY":
            self._record_a_busy_tick(reply, error)
            return
        self._busy_in_a_row = 0
        self._failures_in_a_row += 1
        if self._failures_in_a_row >= FAILURES_IN_A_ROW_TO_STOP:
            self._end("failed", {"failures": self._failures_in_a_row, "error": error})

    def _record_a_busy_tick(self, reply: dict[str, Any], error: dict[str, Any]) -> None:
        self._busy_ticks += 1
        if reply.get("taken_in_cc") is True:
            return
        self._busy_in_a_row += 1
        if self._busy_in_a_row >= BUSY_LOOKS_IN_A_ROW_TO_STOP:
            self._end("camera_busy", {"busy_looks": self._busy_in_a_row, "error": error})

    def _record_a_look(self, reply: dict[str, Any], asked_at: str, took_s: float) -> None:
        self._failures_in_a_row = 0
        self._busy_in_a_row = 0
        self._looks += 1
        look = Look(seq=self._looks, path=reply.get("path"), asked_at=asked_at, at=self._now_iso(),
                    dark=reply.get("dark"), took_s=took_s)
        self._newest = look
        self._keep(look.path)
        self._delete_leftovers()
        self._condition.notify_all()
        if self._looks >= self._settings.max_looks:
            self._end("cap", {})

    def _wait_for_a_look_after(self, after: int, deadline: float) -> dict[str, Any]:
        while True:
            newest = self._newest
            if newest is not None and newest.seq > after:
                return {"outcome": "look", "run": self.number, **newest.to_payload(), "skipped": newest.seq - after - 1,
                        "looks": self._looks}
            if self._reason is not None:
                return {"outcome": "stopped", "run": self.number, "reason": self._reason, "looks": self._looks,
                        **self._stop_details}
            now = self._clock.now()
            if now >= deadline:
                return {"outcome": "timeout", "run": self.number, "after": after, "looks": self._looks}
            self._clock.wait(self._condition, deadline - now)

    def _end(self, reason: StopReason, details: dict[str, Any]) -> bool:
        if self._reason is not None:
            return False
        self._reason = reason
        self._stop_details = details
        self._stopped_at = self._now_iso()
        self._delete_all_but_the_newest()
        self._delete_leftovers()
        self._condition.notify_all()
        return True

    def _keep(self, path: str | None) -> None:
        if not path:
            return
        self._kept.append(path)
        while len(self._kept) > LOOKS_KEPT:
            oldest = self._kept.pop(0)
            self._delete_file(oldest)

    def _delete_all_but_the_newest(self) -> None:
        newest_path = None if self._newest is None else self._newest.path
        for path in self._kept:
            if path != newest_path:
                self._delete_file(path)
        self._kept = [newest_path] if newest_path else []

    def _delete_leftovers(self) -> None:
        for path in self._leftovers:
            self._delete_file(path)
        self._leftovers = []

    def _discard(self, reply: dict[str, Any]) -> None:
        path = reply.get("path")
        if reply.get("ok") is True and path:
            self._delete_file(path)
