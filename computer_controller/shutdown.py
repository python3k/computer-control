from __future__ import annotations

import logging

from fastapi import APIRouter, Header, HTTPException, Request, status

from .auth import verify_auth

logger = logging.getLogger(__name__)

_LOCAL_CLIENT_HOSTS = frozenset({"127.0.0.1", "::1", "localhost"})


def build_shutdown_router() -> APIRouter:
    router = APIRouter()

    # Provisional: a local-only POST /shutdown is the graceful-stop mechanism until the user settles it.
    @router.post("/shutdown")
    def shutdown(request: Request, authorization: str | None = Header(default=None)) -> dict[str, object]:
        client_host = request.client.host if request.client else None
        if client_host not in _LOCAL_CLIENT_HOSTS:
            raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Shutdown is allowed from localhost only.")
        verify_auth(request.app.state.settings, authorization)
        server = getattr(request.app.state, "server", None)
        if server is None:
            raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="No server is attached to stop.")
        logger.info("Shutdown requested")
        server.should_exit = True
        return {"ok": True, "action": "shutdown"}

    return router
