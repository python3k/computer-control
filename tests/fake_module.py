from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence

from fastapi import APIRouter
from starlette.middleware import Middleware

from computer_controller.api.contract import ExceptionHandler
from computer_controller.settings import ControllerSettings


class FakeError(Exception):
    pass


class FakeSubError(FakeError):
    pass


class FakeOtherError(Exception):
    pass


FAKE_ERRORS: dict[str, type[Exception]] = {
    "fake": FakeError,
    "sub": FakeSubError,
    "other": FakeOtherError,
    "runtime": RuntimeError,
}


class FakeModule:
    def __init__(
        self,
        name: str,
        events: list[str],
        requires_auth: bool = False,
        fail_on_start: bool = False,
        exception_handlers: Mapping[type[Exception], ExceptionHandler] | None = None,
        middleware: Sequence[Middleware] = (),
    ) -> None:
        self.name = name
        self.label = name.upper()
        self.prefix = f"/{name}"
        self.requires_auth = requires_auth
        self.exception_handlers = exception_handlers or {}
        self.middleware = middleware
        self._events = events
        self._fail_on_start = fail_on_start
        self._logger = logging.getLogger(f"computer_controller.modules.{name}.core")

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()

        @router.get("/health")
        def health() -> dict[str, str]:
            return {"status": "ok", "service": f"fake-{self.name}"}

        @router.get("/log")
        def log_line() -> dict[str, bool]:
            self._logger.info("hello from %s", self.name)
            return {"ok": True}

        @router.get("/raise/{error_name}")
        def raise_error(error_name: str) -> None:
            raise FAKE_ERRORS[error_name](f"{error_name} from {self.name}")

        @router.get("/items/{item_id}")
        def read_item(item_id: int) -> dict[str, int]:
            return {"item_id": item_id}

        return router

    async def start(self, settings: ControllerSettings) -> None:
        self._events.append(f"start:{self.name}")
        if self._fail_on_start:
            raise RuntimeError(f"{self.name} cannot start")

    async def stop(self) -> None:
        self._events.append(f"stop:{self.name}")
