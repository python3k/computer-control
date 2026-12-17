from __future__ import annotations

from fastapi import APIRouter, Request

SERVICE_NAME = "computer-controller"


def build_health_router() -> APIRouter:
    router = APIRouter()

    @router.get("/health")
    def health(request: Request) -> dict[str, object]:
        module_states = request.app.state.module_states
        return {
            "status": "ok",
            "service": SERVICE_NAME,
            "modules": {name: str(state) for name, state in module_states.items()},
        }

    return router
