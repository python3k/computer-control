from __future__ import annotations

from collections.abc import Awaitable, Callable

from fastapi.exceptions import RequestValidationError
from fastapi.testclient import TestClient
from starlette.exceptions import HTTPException
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.requests import Request
from starlette.responses import JSONResponse, Response
from starlette.types import ASGIApp, Receive, Scope, Send

from computer_controller.app import create_app
from computer_controller.prefix_dispatch import path_is_under_prefix

from .conftest import build_settings
from .fake_module import FakeError, FakeModule, FakeSubError


def build_reply_handler(owner: str, status_code: int) -> Callable[[Request, Exception], Awaitable[Response]]:
    async def reply_with_owner(request: Request, exc: Exception) -> Response:
        content = {"owner": owner, "error": type(exc).__name__}
        return JSONResponse(status_code=status_code, content=content)

    return reply_with_owner


class AppendHeaderMiddleware:
    def __init__(self, app: ASGIApp, marker: str) -> None:
        self._app = app
        self._marker = marker

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        async def send_with_marker(message: dict) -> None:
            if message["type"] == "http.response.start":
                message["headers"] = [*message["headers"], (b"x-trail", self._marker.encode())]
            await send(message)

        await self._app(scope, receive, send_with_marker)


def build_function_middleware(marker: str) -> Middleware:
    async def append_marker(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        response = await call_next(request)
        response.headers.append("x-trail", marker)
        return response

    return Middleware(BaseHTTPMiddleware, dispatch=append_marker)


def create_client(tmp_path, modules: list[FakeModule]) -> TestClient:
    app = create_app(build_settings(tmp_path), modules)
    return TestClient(app, raise_server_exceptions=False)


def test_each_module_answers_its_own_errors_under_its_prefix(tmp_path):
    first = FakeModule("dc", [], exception_handlers={
        FakeError: build_reply_handler("dc", 418),
        RequestValidationError: build_reply_handler("dc", 400),
    })
    second = FakeModule("vc", [], exception_handlers={
        FakeError: build_reply_handler("vc", 409),
        RequestValidationError: build_reply_handler("vc", 422),
    })

    with create_client(tmp_path, [first, second]) as client:
        first_error_reply = client.get("/dc/raise/fake")
        second_error_reply = client.get("/vc/raise/fake")
        first_validation_reply = client.get("/dc/items/abc")
        second_validation_reply = client.get("/vc/items/abc")

    assert (first_error_reply.status_code, first_error_reply.json()["owner"]) == (418, "dc")
    assert (second_error_reply.status_code, second_error_reply.json()["owner"]) == (409, "vc")
    assert (first_validation_reply.status_code, first_validation_reply.json()["owner"]) == (400, "dc")
    assert (second_validation_reply.status_code, second_validation_reply.json()["owner"]) == (422, "vc")


def test_module_without_handler_gets_fastapi_default_replies(tmp_path):
    handled = FakeModule("dc", [], exception_handlers={
        FakeError: build_reply_handler("dc", 418),
        RequestValidationError: build_reply_handler("dc", 400),
    })
    plain = FakeModule("vc", [])

    with create_client(tmp_path, [handled, plain]) as client:
        validation_reply = client.get("/vc/items/abc")
        error_reply = client.get("/vc/raise/fake")
        missing_route_reply = client.get("/vc/nothing-here")

    assert validation_reply.status_code == 422
    assert validation_reply.json()["detail"][0]["loc"] == ["path", "item_id"]
    assert (error_reply.status_code, error_reply.text) == (500, "Internal Server Error")
    assert (missing_route_reply.status_code, missing_route_reply.json()) == (404, {"detail": "Not Found"})


def test_path_under_no_module_gets_fastapi_default_replies(tmp_path):
    handled = FakeModule("dc", [], exception_handlers={
        RequestValidationError: build_reply_handler("dc", 400),
        Exception: build_reply_handler("dc", 200),
    })

    with create_client(tmp_path, [handled]) as client:
        missing_route_reply = client.get("/dcx/items/abc")
        root_reply = client.get("/health")

    assert (missing_route_reply.status_code, missing_route_reply.json()) == (404, {"detail": "Not Found"})
    assert root_reply.json()["service"] == "computer-controller"


def test_most_specific_module_handler_wins_by_exception_class(tmp_path):
    base_only = FakeModule("dc", [], exception_handlers={FakeError: build_reply_handler("dc-base", 418)})
    both = FakeModule("vc", [], exception_handlers={
        FakeError: build_reply_handler("vc-base", 418),
        FakeSubError: build_reply_handler("vc-sub", 409),
    })

    with create_client(tmp_path, [base_only, both]) as client:
        base_only_reply = client.get("/dc/raise/sub")
        specific_reply = client.get("/vc/raise/sub")
        base_reply = client.get("/vc/raise/fake")

    assert base_only_reply.json() == {"owner": "dc-base", "error": "FakeSubError"}
    assert specific_reply.json() == {"owner": "vc-sub", "error": "FakeSubError"}
    assert base_reply.json() == {"owner": "vc-base", "error": "FakeError"}


def test_module_exception_handler_catches_only_its_own_unhandled_errors(tmp_path):
    catching = FakeModule("cc", [], exception_handlers={
        FakeError: build_reply_handler("cc-fake", 418),
        Exception: build_reply_handler("cc-any", 200),
    })
    other_catching = FakeModule("uiac", [], exception_handlers={Exception: build_reply_handler("uiac-any", 500)})
    plain = FakeModule("dbc", [])

    with create_client(tmp_path, [catching, other_catching, plain]) as client:
        runtime_reply = client.get("/cc/raise/runtime")
        unhandled_class_reply = client.get("/cc/raise/other")
        handled_class_reply = client.get("/cc/raise/fake")
        other_module_reply = client.get("/uiac/raise/fake")
        plain_reply = client.get("/dbc/raise/runtime")

    assert (runtime_reply.status_code, runtime_reply.json()["owner"]) == (200, "cc-any")
    assert unhandled_class_reply.json() == {"owner": "cc-any", "error": "FakeOtherError"}
    assert handled_class_reply.json()["owner"] == "cc-fake"
    assert (other_module_reply.status_code, other_module_reply.json()["owner"]) == (500, "uiac-any")
    assert (plain_reply.status_code, plain_reply.text) == (500, "Internal Server Error")


def test_module_middleware_runs_only_under_its_prefix_in_declared_order(tmp_path):
    with_middleware = FakeModule("cc", [], middleware=[
        Middleware(AppendHeaderMiddleware, marker="class-first"),
        build_function_middleware("function-second"),
    ])
    without_middleware = FakeModule("dc", [])

    with create_client(tmp_path, [with_middleware, without_middleware]) as client:
        own_reply = client.get("/cc/health")
        other_reply = client.get("/dc/health")
        lookalike_reply = client.get("/ccx/health")
        root_reply = client.get("/health")

    assert own_reply.headers.get_list("x-trail") == ["class-first", "function-second"]
    assert other_reply.headers.get_list("x-trail") == []
    assert lookalike_reply.headers.get_list("x-trail") == []
    assert root_reply.headers.get_list("x-trail") == []


def test_function_middleware_can_answer_instead_of_the_route(tmp_path):
    async def refuse(request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        return JSONResponse(status_code=401, content={"code": "UNAUTHORIZED"})

    guarded = FakeModule("dc", [], middleware=[Middleware(BaseHTTPMiddleware, dispatch=refuse)])

    with create_client(tmp_path, [guarded, FakeModule("vc", [])]) as client:
        guarded_reply = client.get("/dc/health")
        open_reply = client.get("/vc/health")

    assert (guarded_reply.status_code, guarded_reply.json()) == (401, {"code": "UNAUTHORIZED"})
    assert open_reply.status_code == 200


def test_path_matches_prefix_only_on_whole_segments():
    assert path_is_under_prefix("/dc", "/dc")
    assert path_is_under_prefix("/dc/health", "/dc")
    assert not path_is_under_prefix("/dcx/health", "/dc")
    assert not path_is_under_prefix("/", "/dc")


def test_module_http_exception_handler_applies_only_under_its_prefix(tmp_path):
    handled = FakeModule("dc", [], exception_handlers={HTTPException: build_reply_handler("dc", 404)})

    with create_client(tmp_path, [handled]) as client:
        module_reply = client.get("/dc/nothing-here")
        outside_reply = client.get("/nothing-here")

    assert module_reply.json() == {"owner": "dc", "error": "HTTPException"}
    assert outside_reply.json() == {"detail": "Not Found"}
