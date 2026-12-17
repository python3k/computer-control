from __future__ import annotations

from collections.abc import Awaitable, Callable, Mapping, Sequence
from typing import Any, Protocol

from fastapi import APIRouter
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import Response

from ..settings import ControllerSettings

type ExceptionHandler = Callable[[Request, Any], Awaitable[Response]]


class ControllerModule(Protocol):
    name: str
    label: str
    prefix: str
    requires_auth: bool
    exception_handlers: Mapping[type[Exception], ExceptionHandler]
    middleware: Sequence[Middleware]

    def build_router(self, settings: ControllerSettings) -> APIRouter: ...

    async def start(self, settings: ControllerSettings) -> None: ...

    async def stop(self) -> None: ...
