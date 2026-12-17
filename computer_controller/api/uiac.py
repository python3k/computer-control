from __future__ import annotations

import asyncio
import logging
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from time import monotonic
from typing import Any, TypeVar

import comtypes
from fastapi import APIRouter
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from fastapi.responses import JSONResponse
from starlette.middleware import Middleware

from ..modules.uiac import actions, capture, focus, uia, watch, win32, windowing
from ..modules.uiac.elements import (
    describe,
    identity_of,
    read_document,
    read_state,
    read_text,
    read_value,
    translate_com_error,
)
from ..modules.uiac.errors import ControllerError
from ..modules.uiac.models import (
    FindRequest,
    HealthResponse,
    MoveRequest,
    PatternRequest,
    PlaceRequest,
    ResizeRequest,
    Selector,
    SelectorRequest,
    SetStateRequest,
    SetValueRequest,
    SnapRequest,
    TextRequest,
    ToggleRequest,
    TreeRequest,
    WaitChangeRequest,
    WaitRequest,
    WindowAtRequest,
    WindowRequest,
    WindowsRequest,
)
from ..modules.uiac.worker import UiaWorker
from ..settings import ControllerSettings, read_environment_with_prefix
from .contract import ExceptionHandler

logger = logging.getLogger(__name__)

T = TypeVar("T")

SERVICE_NAME = "uia-controller"
ENVIRONMENT_PREFIX = "UIA_"
DEFAULT_TIMEOUT_MS = "5000"
RESOLVE_RETRY_INTERVAL_S = 0.1
TRANSIENT_LOOKUP_CODES = frozenset({"ELEMENT_NOT_FOUND", "WINDOW_NOT_FOUND"})
FILE_THREAD_NAME_PREFIX = "uiac-files"
REPO_DIR = Path(__file__).resolve().parents[2]
CAPTURE_DIR = REPO_DIR / "runs" / "captures"


@dataclass(slots=True, frozen=True)
class UiacConfig:
    default_timeout_ms: int


def read_uiac_config(environment: Mapping[str, str]) -> UiacConfig:
    timeout_text = environment.get("UIA_DEFAULT_TIMEOUT_MS", DEFAULT_TIMEOUT_MS)
    return UiacConfig(default_timeout_ms=int(timeout_text))


class ModuleNotStartedError(RuntimeError):
    pass


def guard_com(operation: Callable[[], T]) -> T:
    try:
        return operation()
    except comtypes.COMError as exc:
        raise translate_com_error(exc) from exc


class UiaCalls:
    def __init__(self, worker: UiaWorker, config: UiacConfig) -> None:
        self.worker = worker
        self.config = config

    def timeout_seconds(self, timeout_ms: int | None) -> float:
        effective_ms = self.config.default_timeout_ms if timeout_ms is None else timeout_ms
        return effective_ms / 1000

    async def run(self, operation: Callable[[], T]) -> T:
        return await self.worker.run(lambda: guard_com(operation))

    async def resolve_with_retry(self, selector: Selector, timeout_ms: int | None) -> Any:
        deadline = monotonic() + self.timeout_seconds(timeout_ms)
        while True:
            try:
                return await self.run(lambda: uia.resolve_one(selector))
            except ControllerError as exc:
                if exc.code not in TRANSIENT_LOOKUP_CODES or monotonic() >= deadline:
                    raise
            await asyncio.sleep(RESOLVE_RETRY_INTERVAL_S)

    async def act(self, request: SelectorRequest, action: str, operation: Callable[[Any], dict[str, Any]]) -> dict[str, Any]:
        control = await self.resolve_with_retry(request.selector, request.timeout_ms)

        def act_on_resolved() -> dict[str, Any]:
            result = operation(control)
            element = identity_of(control)
            return {"ok": True, "action": action, "element": element, "result": result}

        return await self.run(act_on_resolved)

    async def change_window(self, request: WindowRequest, action: str, operation: Callable[[int], dict[str, Any]]) -> dict[str, Any]:
        control = await self.resolve_with_retry(Selector(scope=request.scope), request.timeout_ms)

        def change_resolved_window() -> dict[str, Any]:
            hwnd = windowing.window_handle_of(control)
            result = operation(hwnd)
            window = windowing.describe_window(hwnd)
            return {"ok": True, "action": action, "window": window, "result": result}

        return await self.run(change_resolved_window)


def plain_validation_errors(exc: RequestValidationError) -> list[dict[str, Any]]:
    return [
        {"loc": list(error.get("loc", ())), "msg": error.get("msg"), "type": error.get("type")}
        for error in exc.errors()
    ]


async def answer_request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    errors = plain_validation_errors(exc)
    error = ControllerError("BAD_SELECTOR", "Request body failed validation.", {"errors": errors})
    return JSONResponse(status_code=422, content=error.to_payload())


async def answer_controller_error(request: Request, exc: ControllerError) -> JSONResponse:
    return JSONResponse(exc.to_payload())


async def answer_internal_error(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s", request.url.path)
    error = ControllerError("CONTROLLER_INTERNAL_ERROR", str(exc), {"exception_type": exc.__class__.__name__})
    return JSONResponse(error.to_payload())


def observe_again(control: Any, request: WaitChangeRequest) -> tuple[Any, dict[str, Any]]:
    try:
        return control, watch.observe(control, request.watch, request.max_nodes)
    except comtypes.COMError as exc:
        error = translate_com_error(exc)
        if error.code != "ELEMENT_NOT_FOUND":
            raise error from exc
    try:
        fresh = uia.resolve_one(request.selector)
    except ControllerError as exc:
        if exc.code not in TRANSIENT_LOOKUP_CODES:
            raise
        return control, {"fingerprint": None, "state": {"lookup": exc.code}}
    return fresh, watch.observe(fresh, request.watch, request.max_nodes)


def read_wait_field(control: Any, field: str) -> str | None:
    if field == "name":
        return control.Name
    if field == "text":
        return read_text(control)
    return read_value(control)


def evaluate_wait(request: WaitRequest) -> tuple[bool, dict[str, Any] | None]:
    try:
        control = uia.resolve_one(request.selector)
    except ControllerError as exc:
        if exc.code in TRANSIENT_LOOKUP_CODES:
            return request.condition == "not_exists", {"lookup": exc.code}
        if exc.code == "AMBIGUOUS_MATCH" and request.condition == "not_exists":
            return False, {"lookup": exc.code}
        raise
    selector_payload = request.selector.model_dump(exclude_none=True)
    element = describe(control, selector_payload, include_patterns=False)
    if request.condition == "exists":
        return True, element
    if request.condition == "not_exists":
        return False, element
    if request.condition == "enabled":
        return element["enabled"], element
    if request.condition == "visible":
        return element["visible"], element
    observed = read_wait_field(control, request.field)
    element[request.field] = observed
    return observed == request.value, element


def add_discovery_routes(router: APIRouter, module: UiacModule) -> None:
    @router.post("/windows")
    async def windows(request: WindowsRequest | None = None) -> dict[str, Any]:
        filters = request or WindowsRequest()
        found = await module.calls.run(lambda: uia.list_windows(filters.title_contains, filters.process))
        return {"ok": True, "windows": found}

    @router.post("/tree")
    async def tree(request: TreeRequest) -> dict[str, Any]:
        dumped = await module.calls.run(
            lambda: uia.dump_tree(request.scope, request.max_depth, request.max_nodes, request.include_patterns)
        )
        return {"ok": True, "tree": dumped}

    @router.post("/find")
    async def find(request: FindRequest) -> dict[str, Any]:
        calls = module.calls
        if request.all:
            found = await calls.run(lambda: uia.find_elements(request.selector, request.max_results))
            return {"ok": True, "elements": found}
        control = await calls.resolve_with_retry(request.selector, request.timeout_ms)
        selector_payload = request.selector.model_dump(exclude_none=True)
        element = await calls.run(lambda: describe(control, selector_payload))
        return {"ok": True, "elements": [element]}

    @router.post("/get")
    async def get(request: SelectorRequest) -> dict[str, Any]:
        calls = module.calls
        control = await calls.resolve_with_retry(request.selector, request.timeout_ms)
        state = await calls.run(lambda: read_state(control))
        return {"ok": True, "element": state}

    @router.post("/text")
    async def text(request: TextRequest) -> dict[str, Any]:
        calls = module.calls
        control = await calls.resolve_with_retry(request.selector, request.timeout_ms)

        def read_resolved_document() -> dict[str, Any]:
            document = read_document(control, request.max_length)
            element = identity_of(control)
            return {"ok": True, "element": element, **document}

        return await calls.run(read_resolved_document)


def add_element_action_routes(router: APIRouter, module: UiacModule) -> None:
    @router.post("/invoke")
    async def invoke(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "invoke", actions.invoke)

    @router.post("/toggle")
    async def toggle(request: ToggleRequest) -> dict[str, Any]:
        return await module.calls.act(request, "toggle", lambda control: actions.toggle(control, request.state))

    @router.post("/set-value")
    async def set_value(request: SetValueRequest) -> dict[str, Any]:
        return await module.calls.act(request, "set-value", lambda control: actions.set_value(control, request.value))

    @router.post("/select")
    async def select(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "select", actions.select)

    @router.post("/expand")
    async def expand(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "expand", actions.expand)

    @router.post("/collapse")
    async def collapse(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "collapse", actions.collapse)

    @router.post("/scroll-into-view")
    async def scroll_into_view(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "scroll-into-view", actions.scroll_into_view)

    @router.post("/pattern")
    async def pattern(request: PatternRequest) -> dict[str, Any]:
        return await module.calls.act(
            request,
            "pattern",
            lambda control: actions.call_pattern(control, request.pattern, request.method, request.args),
        )

    @router.post("/focus")
    async def focus_element(request: SelectorRequest) -> dict[str, Any]:
        return await module.calls.act(request, "focus", focus.focus_element)


def save_capture(pixels: capture.WindowPixels) -> dict[str, Any]:
    encoded = capture.encode_png(pixels.width, pixels.height, pixels.rgb)
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = CAPTURE_DIR / f"window-{pixels.hwnd}-{stamp}.png"
    path.write_bytes(encoded)
    uniform = capture.is_uniform(pixels.rgb)
    return {
        "path": str(path),
        "width": pixels.width,
        "height": pixels.height,
        "bytes": len(encoded),
        "uniform": uniform,
    }


def add_window_routes(router: APIRouter, module: UiacModule) -> None:
    @router.post("/monitors")
    async def monitors() -> dict[str, Any]:
        found = await module.calls.run(windowing.monitors_payload)
        return {"ok": True, "monitors": found}

    @router.post("/window/at")
    async def window_at(request: WindowAtRequest) -> dict[str, Any]:
        found = await module.calls.run(lambda: windowing.window_at(request.x, request.y))
        return {"ok": True, "window": found}

    @router.post("/window/place")
    async def window_place(request: PlaceRequest) -> dict[str, Any]:
        return await module.calls.change_window(request, "place", lambda hwnd: windowing.place(hwnd, request.monitor))

    @router.post("/window/move")
    async def window_move(request: MoveRequest) -> dict[str, Any]:
        return await module.calls.change_window(request, "move", lambda hwnd: windowing.move(hwnd, request.x, request.y))

    @router.post("/window/resize")
    async def window_resize(request: ResizeRequest) -> dict[str, Any]:
        return await module.calls.change_window(
            request, "resize", lambda hwnd: windowing.resize(hwnd, request.width, request.height)
        )

    @router.post("/window/set-state")
    async def window_set_state(request: SetStateRequest) -> dict[str, Any]:
        return await module.calls.change_window(request, "set-state", lambda hwnd: windowing.set_state(hwnd, request.state))

    @router.post("/window/snap")
    async def window_snap(request: SnapRequest) -> dict[str, Any]:
        return await module.calls.change_window(
            request, "snap", lambda hwnd: windowing.snap(hwnd, request.monitor, request.zone)
        )

    @router.post("/window/activate")
    async def window_activate(request: WindowRequest) -> dict[str, Any]:
        return await module.calls.change_window(request, "activate", windowing.activate)

    @router.post("/window/capture")
    async def window_capture(request: WindowRequest) -> dict[str, Any]:
        calls = module.calls
        control = await calls.resolve_with_retry(Selector(scope=request.scope), request.timeout_ms)

        def grab_resolved_window() -> tuple[capture.WindowPixels, dict[str, Any]]:
            hwnd = windowing.window_handle_of(control)
            pixels = capture.grab_window(hwnd)
            window = windowing.describe_window(hwnd)
            return pixels, window

        pixels, window = await calls.run(grab_resolved_window)
        loop = asyncio.get_running_loop()
        saved = await loop.run_in_executor(module.file_executor, save_capture, pixels)
        return {"ok": True, "action": "capture", "window": window, "result": saved}


def add_wait_routes(router: APIRouter, module: UiacModule) -> None:
    @router.post("/wait-change")
    async def wait_change(request: WaitChangeRequest) -> dict[str, Any]:
        calls = module.calls
        started = monotonic()
        deadline = started + calls.timeout_seconds(request.timeout_ms)
        control = await calls.resolve_with_retry(request.selector, request.timeout_ms)
        element = await calls.run(lambda: identity_of(control))
        baseline = await calls.run(lambda: watch.observe(control, request.watch, request.max_nodes))
        reference = request.since or baseline["fingerprint"]
        current = baseline
        while current["fingerprint"] == reference and monotonic() < deadline:
            await asyncio.sleep(request.poll_interval_ms / 1000)
            control, current = await calls.run(lambda: observe_again(control, request))
        elapsed_ms = int((monotonic() - started) * 1000)
        return {
            "ok": True,
            "changed": current["fingerprint"] != reference,
            "watch": request.watch,
            "elapsed_ms": elapsed_ms,
            "element": element,
            "fingerprint": current["fingerprint"],
            "observation": current["state"],
        }

    @router.post("/wait")
    async def wait(request: WaitRequest) -> dict[str, Any]:
        if request.condition == "value_equals" and request.value is None:
            raise ControllerError("INVALID_REQUEST", "Condition 'value_equals' requires 'value'.")
        calls = module.calls
        started = monotonic()
        deadline = started + calls.timeout_seconds(request.timeout_ms)
        while True:
            satisfied, observation = await calls.run(lambda: evaluate_wait(request))
            elapsed_ms = int((monotonic() - started) * 1000)
            if satisfied:
                return {"ok": True, "condition": request.condition, "elapsed_ms": elapsed_ms, "element": observation}
            if monotonic() >= deadline:
                raise ControllerError(
                    "TIMEOUT",
                    f"Condition {request.condition!r} did not hold within {elapsed_ms} ms.",
                    {"condition": request.condition, "last_observation": observation},
                )
            await asyncio.sleep(request.poll_interval_ms / 1000)


class UiacModule:
    name = "uiac"
    label = "UIAC"
    prefix = "/uiac"
    requires_auth = True

    def __init__(self, read_environment: Callable[[str], Mapping[str, str]] = read_environment_with_prefix) -> None:
        self._read_environment = read_environment
        self._calls: UiaCalls | None = None
        self._file_executor: ThreadPoolExecutor | None = None
        self.exception_handlers: Mapping[type[Exception], ExceptionHandler] = {
            RequestValidationError: answer_request_validation_error,
            ControllerError: answer_controller_error,
            Exception: answer_internal_error,
        }
        self.middleware: list[Middleware] = []

    @property
    def calls(self) -> UiaCalls:
        if self._calls is None:
            raise ModuleNotStartedError("UIAC is not started")
        return self._calls

    @property
    def file_executor(self) -> ThreadPoolExecutor:
        if self._file_executor is None:
            raise ModuleNotStartedError("UIAC is not started")
        return self._file_executor

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()

        @router.get("/health", response_model=HealthResponse)
        async def health() -> HealthResponse:
            return HealthResponse(ok=True, service=SERVICE_NAME)

        add_discovery_routes(router, self)
        add_element_action_routes(router, self)
        add_window_routes(router, self)
        add_wait_routes(router, self)
        return router

    async def start(self, settings: ControllerSettings) -> None:
        win32.enable_per_monitor_dpi_awareness()
        environment = self._read_environment(ENVIRONMENT_PREFIX)
        config = read_uiac_config(environment)
        self._calls = UiaCalls(UiaWorker(), config)
        self._file_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=FILE_THREAD_NAME_PREFIX)
        logger.info("UIAC worker ready, default timeout %s ms", config.default_timeout_ms)

    async def stop(self) -> None:
        file_executor = self._file_executor
        self._file_executor = None
        if file_executor is not None:
            await asyncio.to_thread(file_executor.shutdown, wait=True)
        calls = self._calls
        self._calls = None
        if calls is not None:
            calls.worker.shutdown()
