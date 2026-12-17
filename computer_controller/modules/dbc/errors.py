from __future__ import annotations

from dataclasses import dataclass


RETRYABLE_BY_CODE = {
    "SESSION_NOT_FOUND": False,
    "BROWSER_NOT_AVAILABLE": True,
    "TARGET_NOT_FOUND": False,
    "TARGET_AMBIGUOUS": False,
    "TARGET_NOT_INTERACTABLE": True,
    "NAVIGATION_TIMEOUT": True,
    "WAIT_TIMEOUT": True,
    "INVALID_REQUEST": False,
    "CONTROLLER_INTERNAL_ERROR": True,
}


@dataclass(slots=True)
class ControllerError(Exception):
    code: str
    message: str
    details: dict | None = None

    @property
    def retryable(self) -> bool:
        return RETRYABLE_BY_CODE[self.code]
