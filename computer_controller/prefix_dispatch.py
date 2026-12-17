from __future__ import annotations

from collections.abc import Mapping, Sequence

from fastapi import FastAPI
from starlette.middleware import Middleware
from starlette.requests import Request
from starlette.responses import PlainTextResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from .api.contract import ControllerModule, ExceptionHandler


def path_is_under_prefix(path: str, prefix: str) -> bool:
    return path == prefix or path.startswith(prefix + "/")


def find_module_for_path(modules: Sequence[ControllerModule], path: str) -> ControllerModule | None:
    for module in modules:
        if path_is_under_prefix(path, module.prefix):
            return module
    return None


def find_handler_below_exception(
    handlers: Mapping[type[Exception], ExceptionHandler], exc: Exception
) -> ExceptionHandler | None:
    exception_classes = type(exc).__mro__
    classes_below_exception = exception_classes[: exception_classes.index(Exception)]
    for exception_class in classes_below_exception:
        if exception_class in handlers:
            return handlers[exception_class]
    return None


class ModuleExceptionDispatcher:
    def __init__(
        self,
        modules: Sequence[ControllerModule],
        default_handlers: Mapping[type[Exception], ExceptionHandler],
    ) -> None:
        self._modules = modules
        self._default_handlers = default_handlers

    async def dispatch_handled_exception(self, request: Request, exc: Exception) -> Response:
        module_handler = self._find_module_handler(request, exc)
        if module_handler is not None:
            return await module_handler(request, exc)
        default_handler = find_handler_below_exception(self._default_handlers, exc)
        if default_handler is None:
            raise exc
        return await default_handler(request, exc)

    async def dispatch_unhandled_exception(self, request: Request, exc: Exception) -> Response:
        module = find_module_for_path(self._modules, request.url.path)
        if module is not None and Exception in module.exception_handlers:
            module_handler = module.exception_handlers[Exception]
            return await module_handler(request, exc)
        return PlainTextResponse("Internal Server Error", status_code=500)

    def _find_module_handler(self, request: Request, exc: Exception) -> ExceptionHandler | None:
        module = find_module_for_path(self._modules, request.url.path)
        if module is None:
            return None
        return find_handler_below_exception(module.exception_handlers, exc)


def install_module_exception_handlers(app: FastAPI, modules: Sequence[ControllerModule]) -> None:
    default_handlers = dict(app.exception_handlers)
    dispatcher = ModuleExceptionDispatcher(modules, default_handlers)
    for module in modules:
        for exception_class in module.exception_handlers:
            if exception_class is Exception:
                app.add_exception_handler(Exception, dispatcher.dispatch_unhandled_exception)
            else:
                app.add_exception_handler(exception_class, dispatcher.dispatch_handled_exception)


class PrefixScopedMiddleware:
    def __init__(self, app: ASGIApp, prefix: str, middleware: Sequence[Middleware]) -> None:
        self._app = app
        self._prefix = prefix
        scoped_app = app
        for middleware_class, args, kwargs in middleware:
            scoped_app = middleware_class(scoped_app, *args, **kwargs)
        self._scoped_app = scoped_app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] in ("http", "websocket") and path_is_under_prefix(scope["path"], self._prefix):
            await self._scoped_app(scope, receive, send)
            return
        await self._app(scope, receive, send)


def install_module_middleware(app: FastAPI, modules: Sequence[ControllerModule]) -> None:
    for module in modules:
        if module.middleware:
            app.add_middleware(PrefixScopedMiddleware, prefix=module.prefix, middleware=module.middleware)
