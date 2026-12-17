from __future__ import annotations

import threading
from typing import Literal

OffReason = Literal["start_up", "toggle", "key"]


class CameraSwitch:
    """Camera mode, whether a caller enabled it, and why it last went off, under one lock.

    A start or a toggle on enables camera mode for the key; a toggle off takes that back; the key's own switches
    leave it as it is. Nothing is saved, so a new process starts off.
    """

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._camera_on = False
        self._enabled_by_caller = False
        self._off_reason: OffReason | None = "start_up"

    def set_camera(self, on: bool, switched_by: OffReason) -> bool:
        with self._lock:
            was_on = self._camera_on
            self._camera_on = on
            if switched_by != "key":
                self._enabled_by_caller = on
            self._off_reason = None if on else switched_by
        return was_on

    @property
    def camera_on(self) -> bool:
        with self._lock:
            return self._camera_on

    @property
    def enabled_by_caller(self) -> bool:
        with self._lock:
            return self._enabled_by_caller

    @property
    def off_reason(self) -> OffReason | None:
        with self._lock:
            return self._off_reason
