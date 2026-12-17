from __future__ import annotations

import dataclasses
import json
import logging
import re
import tempfile
from collections.abc import Awaitable, Callable, Mapping
from datetime import UTC, datetime
from pathlib import Path
from time import perf_counter
from typing import Any

from fastapi import APIRouter
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from fastapi.responses import JSONResponse
from starlette.middleware import Middleware

from ..modules.dbc.backends import BACKENDS, BrowserBackend, get_browser_backend
from ..modules.dbc.browser import INVALID_URL_MESSAGE, BrowserSessionManager
from ..modules.dbc.config import ControllerSettings as BrowserSettings
from ..modules.dbc.errors import ControllerError
from ..modules.dbc.models import (
    SESSION_ID_PATTERN,
    ActionFailureResponse,
    ActionSuccessResponse,
    ActivateResponse,
    BrowserState,
    ClickRequest,
    ConsoleEntriesResponse,
    DomSnapshotRequest,
    DomSnapshotResponse,
    ErrorBody,
    ErrorResponse,
    EvidenceBody,
    HealthResponse,
    NetworkEntriesResponse,
    OpenUrlRequest,
    PressKeyRequest,
    ScreenshotRequest,
    ScreenshotResponse,
    ScrollRequest,
    SessionEnsureRequest,
    SessionEnsureResponse,
    SwitchTabRequest,
    TabsResponse,
    TimingBody,
    TitleResponse,
    TypeRequest,
    UrlResponse,
    WaitForRequest,
)
from ..settings import ControllerSettings, read_environment_with_prefix
from .contract import ExceptionHandler

logger = logging.getLogger(__name__)

type ActionOutcome = dict[str, Any] | tuple[dict[str, Any], dict[str, Any]]
type SessionOperation = Callable[[Any], Awaitable[ActionOutcome]]
type ReadOperation = Callable[[Any], Awaitable[Any]]

SERVICE_NAME = "desktop-browser-controller"
ENVIRONMENT_PREFIX = "DBC_"
LOCAL_APP_DATA = "LOCALAPPDATA"
APP_FOLDER_NAME = "computer-controller"
DBC_FOLDER_NAME = "dbc"
APP_DEBUG_PORTS: Mapping[str, int] = {"edge": 9335, "chrome": 9336}
OPEN_URL_INVALID_URL_NEXT_ACTION = "Retry with a fully qualified URL including https:// scheme"
INVALID_SESSION_ID_MESSAGE = "session_id must be an opaque URL-safe identifier suitable for path transport."
MAX_LOG_DEPTH = 5
MAX_LOG_LIST_ITEMS = 10
MAX_LOG_STRING_LENGTH = 200
REDACTED_KEYS = frozenset({"authorization", "bearer_token", "token", "password", "secret"})
TRANSPORT_SESSION_ID = re.compile(SESSION_ID_PATTERN)


class ModuleNotStartedError(RuntimeError):
    pass


def read_folder(environment: Mapping[str, str], name: str, default: Path) -> Path:
    folder = Path(environment.get(name, str(default)))
    folder.mkdir(parents=True, exist_ok=True)
    return folder


def build_browser_settings(
    settings: ControllerSettings, environment: Mapping[str, str], local_app_data: str | None
) -> BrowserSettings:
    temp_root = Path(tempfile.gettempdir()) / APP_FOLDER_NAME / DBC_FOLDER_NAME
    backend_name = environment.get("DBC_DEFAULT_BROWSER_BACKEND", environment.get("DBC_DEFAULT_BROWSER_TYPE", "edge")).lower()
    backend = get_browser_backend(backend_name)
    executable = environment.get("DBC_BROWSER_EXECUTABLE") or backend.detect_executable()
    attach_profile_root = Path(local_app_data or tempfile.gettempdir()) / APP_FOLDER_NAME / DBC_FOLDER_NAME
    return BrowserSettings(
        host=settings.host,
        port=settings.port,
        auth_mode=settings.auth_mode,
        bearer_token=settings.bearer_token,
        default_browser_type=backend_name,
        default_browser_backend=backend_name,
        browser_executable=executable,
        attach_mode_default=environment.get("DBC_ATTACH_MODE_DEFAULT", "attach").lower(),
        artifact_dir=read_folder(environment, "DBC_ARTIFACT_DIR", temp_root / "artifacts"),
        user_data_root=read_folder(environment, "DBC_USER_DATA_ROOT", temp_root / "profiles"),
        chrome_attach_profile_dir=read_folder(
            environment, "DBC_CHROME_ATTACH_PROFILE_DIR", attach_profile_root / "chrome-attachable-profile"
        ),
        bind_localhost_only=True,
    )


def move_core_backends_to_app_ports() -> dict[str, BrowserBackend]:
    originals = {name: BACKENDS[name] for name in APP_DEBUG_PORTS}
    for name, port in APP_DEBUG_PORTS.items():
        BACKENDS[name] = dataclasses.replace(originals[name], default_debug_port=port)
    return originals


def restore_core_backends(originals: Mapping[str, BrowserBackend]) -> None:
    BACKENDS.update(originals)


def now_utc() -> datetime:
    return datetime.now(UTC)


def measure_timing(started_at: datetime, started_perf: float) -> TimingBody:
    completed_at = now_utc()
    duration_ms = int((perf_counter() - started_perf) * 1000)
    return TimingBody(started_at=started_at, completed_at=completed_at, duration_ms=duration_ms)


def require_transport_session_id(session_id: str) -> None:
    if TRANSPORT_SESSION_ID.fullmatch(session_id):
        return
    raise ControllerError("INVALID_REQUEST", INVALID_SESSION_ID_MESSAGE, {"session_id": session_id})


def require_page_events(session: Any) -> Any:
    listener = getattr(session, "page_events", None)
    if listener is None:
        raise ControllerError("BROWSER_NOT_AVAILABLE", "This session has no page event listener.")
    return listener


def next_action_for(exc: ControllerError, action: str | None) -> str | None:
    if action == "open_url" and exc.code == "INVALID_REQUEST" and exc.message == INVALID_URL_MESSAGE:
        return OPEN_URL_INVALID_URL_NEXT_ACTION
    return None


def controller_error_body(exc: ControllerError, action: str | None = None) -> ErrorBody:
    next_action = next_action_for(exc, action)
    return ErrorBody(code=exc.code, message=exc.message, retryable=exc.retryable, details=exc.details, next_action=next_action)


def internal_error_body(exc: Exception) -> ErrorBody:
    return ErrorBody(
        code="CONTROLLER_INTERNAL_ERROR",
        message=str(exc),
        retryable=True,
        details={"exception_type": exc.__class__.__name__},
    )


def error_payload(payload: ActionFailureResponse | ErrorResponse) -> dict[str, Any]:
    serialized = payload.model_dump(mode="json")
    error = serialized.get("error")
    if isinstance(error, dict) and error.get("next_action") is None:
        error.pop("next_action", None)
    return serialized


def simple_error_reply(error: ErrorBody) -> JSONResponse:
    payload = ErrorResponse(ok=False, error=error)
    return JSONResponse(error_payload(payload))


def split_outcome(outcome: ActionOutcome) -> tuple[dict[str, Any], EvidenceBody]:
    if isinstance(outcome, tuple) and len(outcome) == 2:
        result, evidence_payload = outcome
        evidence = EvidenceBody(**evidence_payload) if isinstance(evidence_payload, dict) else EvidenceBody()
        return result, evidence
    return outcome, EvidenceBody()


def trim_string(value: str) -> str:
    if len(value) <= MAX_LOG_STRING_LENGTH:
        return value
    return f"{value[:MAX_LOG_STRING_LENGTH]}...<trimmed:{len(value) - MAX_LOG_STRING_LENGTH} chars>"


def sanitize_for_log(value: Any, depth: int = 0) -> Any:
    if depth >= MAX_LOG_DEPTH:
        return "<trimmed-depth>"
    if isinstance(value, dict):
        return {
            key: "<redacted>" if key.lower() in REDACTED_KEYS else sanitize_for_log(item, depth + 1)
            for key, item in value.items()
        }
    if isinstance(value, list):
        items = [sanitize_for_log(item, depth + 1) for item in value[:MAX_LOG_LIST_ITEMS]]
        if len(value) > MAX_LOG_LIST_ITEMS:
            items.append(f"<trimmed:{len(value) - MAX_LOG_LIST_ITEMS} more>")
        return items
    if isinstance(value, str):
        return trim_string(value)
    if isinstance(value, (int, float, bool)) or value is None:
        return value
    return trim_string(str(value))


async def read_json_body(request: Request) -> Any | None:
    try:
        body = await request.body()
    except Exception:
        return None
    if not body:
        return None
    try:
        return json.loads(body)
    except json.JSONDecodeError:
        text = body.decode("utf-8", errors="replace")
        return trim_string(text)


async def answer_request_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    body = await read_json_body(request)
    sanitized_body = sanitize_for_log(body)
    session_id = request.path_params.get("session_id")
    if session_id is None and isinstance(sanitized_body, dict):
        candidate = sanitized_body.get("session_id")
        if isinstance(candidate, str):
            session_id = candidate
    session_label = sanitized_body.get("session_label") if isinstance(sanitized_body, dict) else None
    record = {
        "event": "dbc_request_validation_failed",
        "kind": "request_validation_422",
        "method": request.method,
        "path": request.url.path,
        "session_id": session_id,
        "session_label": session_label,
        "errors": exc.errors(),
        "request_body": sanitized_body,
    }
    logger.warning(json.dumps(record, sort_keys=True))
    return JSONResponse(status_code=422, content={"detail": exc.errors()})


class SessionCalls:
    def __init__(self, manager: BrowserSessionManager) -> None:
        self.manager = manager

    async def read(self, session_id: str, operation: ReadOperation) -> Any:
        try:
            require_transport_session_id(session_id)
            session = self.manager.get_session(session_id)
            return await operation(session)
        except ControllerError as exc:
            error = controller_error_body(exc)
            return simple_error_reply(error)
        except Exception as exc:
            error = internal_error_body(exc)
            return simple_error_reply(error)

    async def act(self, session_id: str, action: str, operation: SessionOperation) -> JSONResponse:
        started_at = now_utc()
        started_perf = perf_counter()
        try:
            require_transport_session_id(session_id)
            session = self.manager.get_session(session_id)
            async with session.lock:
                outcome = await operation(session)
                result, evidence = split_outcome(outcome)
                state = await session.get_browser_state()
            timing = measure_timing(started_at, started_perf)
            success = ActionSuccessResponse(
                ok=True,
                session_id=session_id,
                action=action,
                result=result,
                browser_state=state,
                evidence=evidence,
                timing=timing,
            )
            return JSONResponse(success.model_dump(mode="json"))
        except ControllerError as exc:
            state = await self.state_after_failure(session_id)
            error = controller_error_body(exc, action)
            return self.failure_reply(session_id, action, error, state, started_at, started_perf)
        except Exception as exc:
            error = internal_error_body(exc)
            return self.failure_reply(session_id, action, error, BrowserState(), started_at, started_perf)

    async def state_after_failure(self, session_id: str) -> BrowserState:
        try:
            session = self.manager.get_session(session_id)
            return await session.get_browser_state()
        except Exception:
            return BrowserState()

    def failure_reply(
        self,
        session_id: str,
        action: str,
        error: ErrorBody,
        state: BrowserState,
        started_at: datetime,
        started_perf: float,
    ) -> JSONResponse:
        timing = measure_timing(started_at, started_perf)
        failure = ActionFailureResponse(
            ok=False, session_id=session_id, action=action, error=error, browser_state=state, timing=timing
        )
        return JSONResponse(error_payload(failure))


async def open_url(session: Any, request: OpenUrlRequest) -> dict[str, Any]:
    await session.navigate(request.url)
    if request.wait:
        await session.wait_for(request.wait)
    return {"navigated": True, "url": request.url}


async def click(session: Any, request: ClickRequest) -> dict[str, Any]:
    if request.precondition:
        await session.wait_for(request.precondition)
    result = await session.click(request.target)
    if request.postcondition:
        await session.wait_for(request.postcondition)
    return result


async def press_key(session: Any, request: PressKeyRequest) -> dict[str, Any]:
    await session.press_key(request.key, request.modifiers)
    return {"pressed": True, "key": request.key, "modifiers": request.modifiers}


async def scroll(session: Any, request: ScrollRequest) -> tuple[dict[str, Any], dict[str, Any]]:
    result = await session.scroll(
        target_strategy=request.target.strategy,
        target_value=request.target.value,
        direction=request.direction,
        delta_px=request.delta_px,
    )
    return result, {"movement_verified": bool(result.get("scrolled"))}


async def switch_tab(session: Any, request: SwitchTabRequest) -> dict[str, Any]:
    await session.switch_tab(request.tab_id)
    return {"switched": True, "tab_id": request.tab_id}


def add_session_routes(router: APIRouter, module: DbcModule) -> None:
    @router.post("/v1/sessions/ensure")
    async def ensure_session(request: SessionEnsureRequest) -> Any:
        try:
            session = await module.calls.manager.ensure_session(request)
            info = await session.session_info()
            return SessionEnsureResponse(ok=True, session=info)
        except ControllerError as exc:
            error = controller_error_body(exc)
            return simple_error_reply(error)
        except Exception as exc:
            error = internal_error_body(exc)
            return simple_error_reply(error)

    @router.get("/v1/sessions/{session_id}")
    async def get_session(session_id: str) -> Any:
        async def describe(session: Any) -> JSONResponse:
            info = await session.session_info()
            return JSONResponse({"ok": True, "session": info.model_dump(mode="json")})

        return await module.calls.read(session_id, describe)

    @router.post("/v1/sessions/{session_id}/activate")
    async def activate_session(session_id: str) -> Any:
        async def activate(session: Any) -> ActivateResponse:
            activated, active_tab_id = await session.activate()
            return ActivateResponse(ok=True, session_id=session_id, activated=activated, active_tab_id=active_tab_id)

        return await module.calls.read(session_id, activate)


def add_action_routes(router: APIRouter, module: DbcModule) -> None:
    @router.post("/v1/sessions/{session_id}/open_url")
    async def open_url_route(session_id: str, request: OpenUrlRequest) -> JSONResponse:
        return await module.calls.act(session_id, "open_url", lambda session: open_url(session, request))

    @router.post("/v1/sessions/{session_id}/click")
    async def click_route(session_id: str, request: ClickRequest) -> JSONResponse:
        return await module.calls.act(session_id, "click", lambda session: click(session, request))

    @router.post("/v1/sessions/{session_id}/type")
    async def type_route(session_id: str, request: TypeRequest) -> JSONResponse:
        return await module.calls.act(
            session_id,
            "type",
            lambda session: session.type_text(request.target, request.text, request.clear_first, request.submit),
        )

    @router.post("/v1/sessions/{session_id}/press_key")
    async def press_key_route(session_id: str, request: PressKeyRequest) -> JSONResponse:
        return await module.calls.act(session_id, "press_key", lambda session: press_key(session, request))

    @router.post("/v1/sessions/{session_id}/scroll")
    async def scroll_route(session_id: str, request: ScrollRequest) -> JSONResponse:
        return await module.calls.act(session_id, "scroll", lambda session: scroll(session, request))

    @router.post("/v1/sessions/{session_id}/wait_for")
    async def wait_for_route(session_id: str, request: WaitForRequest) -> JSONResponse:
        return await module.calls.act(session_id, "wait_for", lambda session: session.wait_for(request.condition))

    @router.post("/v1/sessions/{session_id}/switch_tab")
    async def switch_tab_route(session_id: str, request: SwitchTabRequest) -> JSONResponse:
        return await module.calls.act(session_id, "switch_tab", lambda session: switch_tab(session, request))


def add_read_routes(router: APIRouter, module: DbcModule) -> None:
    @router.get("/v1/sessions/{session_id}/url")
    async def get_url(session_id: str) -> Any:
        async def read_url(session: Any) -> UrlResponse:
            state = await session.get_browser_state()
            return UrlResponse(ok=True, session_id=session_id, url=state.url or "", active_tab_id=state.active_tab_id)

        return await module.calls.read(session_id, read_url)

    @router.get("/v1/sessions/{session_id}/title")
    async def get_title(session_id: str) -> Any:
        async def read_title(session: Any) -> TitleResponse:
            state = await session.get_browser_state()
            return TitleResponse(ok=True, session_id=session_id, title=state.title or "", active_tab_id=state.active_tab_id)

        return await module.calls.read(session_id, read_title)

    @router.get("/v1/sessions/{session_id}/tabs")
    async def get_tabs(session_id: str) -> Any:
        async def read_tabs(session: Any) -> TabsResponse:
            tabs = await session.list_tabs()
            return TabsResponse(ok=True, tabs=tabs)

        return await module.calls.read(session_id, read_tabs)

    @router.get("/v1/sessions/{session_id}/console")
    async def get_console(session_id: str, since: int = 0) -> Any:
        async def read_console(session: Any) -> ConsoleEntriesResponse:
            listener = require_page_events(session)
            page = listener.log.console_since(since)
            return ConsoleEntriesResponse(ok=True, session_id=session_id, listening=listener.listening, **page)

        return await module.calls.read(session_id, read_console)

    @router.get("/v1/sessions/{session_id}/network")
    async def get_network(session_id: str, since: int = 0) -> Any:
        async def read_network(session: Any) -> NetworkEntriesResponse:
            listener = require_page_events(session)
            page = listener.log.network_since(since)
            return NetworkEntriesResponse(ok=True, session_id=session_id, listening=listener.listening, **page)

        return await module.calls.read(session_id, read_network)

    @router.post("/v1/sessions/{session_id}/dom-snapshot")
    async def dom_snapshot(session_id: str, request: DomSnapshotRequest) -> Any:
        async def take_dom_snapshot(session: Any) -> DomSnapshotResponse:
            snapshot = await session.dom_snapshot(request)
            return DomSnapshotResponse(ok=True, snapshot=snapshot)

        return await module.calls.read(session_id, take_dom_snapshot)

    @router.post("/v1/sessions/{session_id}/screenshot")
    async def screenshot(session_id: str, request: ScreenshotRequest) -> Any:
        async def take_screenshot(session: Any) -> ScreenshotResponse:
            artifact_dir = module.browser_settings.artifact_dir
            artifact = await session.screenshot(artifact_dir, request.full_page)
            return ScreenshotResponse(ok=True, artifact=artifact)

        return await module.calls.read(session_id, take_screenshot)


class DbcModule:
    name = "dbc"
    label = "DBC"
    prefix = "/dbc"
    requires_auth = True

    def __init__(
        self,
        read_environment: Callable[[str], Mapping[str, str]] = read_environment_with_prefix,
        create_manager: Callable[[BrowserSettings], BrowserSessionManager] = BrowserSessionManager,
    ) -> None:
        self._read_environment = read_environment
        self._create_manager = create_manager
        self._calls: SessionCalls | None = None
        self._browser_settings: BrowserSettings | None = None
        self._original_backends: dict[str, BrowserBackend] | None = None
        self.exception_handlers: Mapping[type[Exception], ExceptionHandler] = {
            RequestValidationError: answer_request_validation_error,
        }
        self.middleware: list[Middleware] = []

    @property
    def calls(self) -> SessionCalls:
        if self._calls is None:
            raise ModuleNotStartedError("DBC is not started")
        return self._calls

    @property
    def manager(self) -> BrowserSessionManager:
        return self.calls.manager

    @property
    def browser_settings(self) -> BrowserSettings:
        if self._browser_settings is None:
            raise ModuleNotStartedError("DBC is not started")
        return self._browser_settings

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()

        @router.get("/health", response_model=HealthResponse)
        async def health() -> HealthResponse:
            return HealthResponse(ok=True, service=SERVICE_NAME)

        add_session_routes(router, self)
        add_action_routes(router, self)
        add_read_routes(router, self)
        return router

    async def start(self, settings: ControllerSettings) -> None:
        environment = self._read_environment(ENVIRONMENT_PREFIX)
        local_app_data_environment = self._read_environment(LOCAL_APP_DATA)
        local_app_data = local_app_data_environment.get(LOCAL_APP_DATA)
        browser_settings = build_browser_settings(settings, environment, local_app_data)
        self._original_backends = move_core_backends_to_app_ports()
        manager = self._create_manager(browser_settings)
        self._browser_settings = browser_settings
        self._calls = SessionCalls(manager)
        logger.info(
            "DBC ready, default browser %s, attach mode %s",
            browser_settings.default_browser_backend,
            browser_settings.attach_mode_default,
        )

    async def stop(self) -> None:
        calls = self._calls
        self._calls = None
        try:
            if calls is not None:
                await calls.manager.shutdown()
        finally:
            self._restore_core_backends()

    def _restore_core_backends(self) -> None:
        original_backends = self._original_backends
        self._original_backends = None
        if original_backends is not None:
            restore_core_backends(original_backends)
