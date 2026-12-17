from __future__ import annotations

from dataclasses import dataclass
from typing import Any

RETRYABLE_BY_CODE = {
    "ELEMENT_NOT_FOUND": True,
    "AMBIGUOUS_MATCH": False,
    "PATTERN_NOT_SUPPORTED": False,
    "TIMEOUT": True,
    "WINDOW_NOT_FOUND": True,
    "UIA_UNAVAILABLE": True,
    "BAD_SELECTOR": False,
    "INVALID_REQUEST": False,
    "NOT_MOVABLE": False,
    "ACCESS_DENIED": False,
    "FOCUS_REFUSED": True,
    "CAPTURE_FAILED": True,
    "CONTROLLER_INTERNAL_ERROR": True,
}


@dataclass(slots=True)
class ControllerError(Exception):
    code: str
    message: str
    details: dict[str, Any] | None = None

    @property
    def retryable(self) -> bool:
        return RETRYABLE_BY_CODE[self.code]

    def to_payload(self) -> dict[str, Any]:
        return {
            "ok": False,
            "error": {
                "code": self.code,
                "message": self.message,
                "retryable": self.retryable,
                "details": self.details,
            },
        }
