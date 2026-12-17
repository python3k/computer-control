from __future__ import annotations

from enum import StrEnum


class ModuleState(StrEnum):
    NOT_STARTED = "not_started"
    STARTED = "started"
    FAILED = "failed"
    STOPPED = "stopped"
