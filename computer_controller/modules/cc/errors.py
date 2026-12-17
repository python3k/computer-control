from __future__ import annotations

from dataclasses import dataclass
from typing import Any


@dataclass(slots=True)
class ControllerError(Exception):
    code: str
    message: str
    details: dict[str, Any] | None = None

    def to_payload(self) -> dict[str, Any]:
        error: dict[str, Any] = {
            "code": self.code,
            "message": self.message,
        }
        if self.details is not None:
            error["details"] = self.details
        return {
            "ok": False,
            "error": error,
        }


class CameraTakenInCc(ControllerError):
    """CAMERA_BUSY because CC itself is taking, or is about to take, a capture on request; never another app."""
