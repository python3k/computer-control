from __future__ import annotations

from fastapi import HTTPException, status

from .settings import ControllerSettings


def verify_auth(settings: ControllerSettings, authorization: str | None) -> None:
    if settings.auth_mode != "bearer":
        return
    if not settings.bearer_token:
        raise HTTPException(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            detail="Bearer auth mode requires COMPUTER_CONTROLLER_TOKEN.",
        )
    if authorization != f"Bearer {settings.bearer_token}":
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Unauthorized")
