from __future__ import annotations

import asyncio
import concurrent.futures
import dataclasses
import functools
import logging
import tempfile
from dataclasses import dataclass
from collections.abc import Callable, Mapping
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from typing import Any

from fastapi import APIRouter, Query, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers
from starlette.middleware import Middleware
from starlette.types import ASGIApp, Receive, Scope, Send

from ..modules.cc.camera import Camera
from ..modules.cc.camera_switch import CameraSwitch, OffReason
from ..modules.cc.camera_worker import CameraWorker
from ..modules.cc.config import ControllerSettings as CcSettings
from ..modules.cc.errors import ControllerError
from ..modules.cc.hotkey import CameraKey, Gesture, KeyName, KeyState, WindowsKeyState, resolve_camera_key
from ..modules.cc.image_folder import ImageFolder
from ..modules.cc.look_loop import LookClock, MonotonicClock
from ..modules.cc.looks import LookRuns
from ..modules.cc.models import ClipRequest, HealthResponse, LookStartRequest, SnapshotRequest, ToggleRequest
from ..settings import ConfiguredKey, ControllerSettings, hand_over_to_copied_code, read_environment_with_prefix
from .contract import ExceptionHandler

logger = logging.getLogger(__name__)

SERVICE_NAME = "camera-control"
ENVIRONMENT_PREFIX = "CC_"
IMAGE_DIR_SETTING = "CC_IMAGE_DIR"
APP_FOLDER_NAME = "computer-controller"
WATCH_MODE_NOT_BUILT = "off"
LOOK_RUN_JOIN_S = 5.0
DEFAULT_NEXT_TIMEOUT_S = 25.0
LONGEST_NEXT_TIMEOUT_S = 60.0
JSON_MEDIA_TYPE = "application/json"
HEALTH_PATH = "/cc/health"
ACTION_THREAD_NAME_PREFIX = "cc-actions"
ACTION_WORKERS = 2
CAMERA_KEY = "camera"
SHIFT_KEY_CODE = 0x10
LOCK_KEY_CODES = frozenset({0x14, 0x90, 0x91})


class ShiftQualifiedKeyState:
    """Reads the key as down only while Shift is in the wanted position, so a key with and without Shift are two keys.

    A key with no light reads its light as off and is never pressed: pressing it would type a character."""

    def __init__(self, key: KeyState, shift: KeyState, with_shift: bool, has_light: bool) -> None:
        self._key = key
        self._shift = shift
        self._with_shift = with_shift
        self.has_light = has_light

    def is_down(self) -> bool:
        key_down = self._key.is_down()
        shift_down = self._shift.is_down()
        return key_down and shift_down == self._with_shift

    def is_toggled_on(self) -> bool:
        return self.has_light and self._key.is_toggled_on()

    def press(self) -> None:
        if self.has_light:
            self._key.press()


@dataclass(slots=True, frozen=True)
class BoundKey:
    state: KeyState
    name: KeyName
    has_light: bool


class CameraService:
    def __init__(
        self,
        settings: CcSettings,
        worker: CameraWorker,
        folder: ImageFolder,
        camera_key: BoundKey | None,
        look_clock: LookClock | None = None,
    ) -> None:
        self._settings = settings
        self._worker = worker
        self._images = folder
        self._switch = CameraSwitch()
        self._camera = Camera(settings, worker, self._switch, folder)
        self.looks = LookRuns(settings, self._camera, self._switch, look_clock or MonotonicClock())
        self._switch_lock = asyncio.Lock()
        self._event_loop: asyncio.AbstractEventLoop | None = None
        self._action_executor: ThreadPoolExecutor | None = None
        self._camera_key: CameraKey | None = None
        self._camera_key_has_light = False
        if camera_key is not None:
            self._camera_key = CameraKey(camera_key.name, camera_key.state, self._on_key_gesture)
            self._camera_key_has_light = camera_key.has_light

    async def start_up(self) -> None:
        self._action_executor = ThreadPoolExecutor(max_workers=ACTION_WORKERS, thread_name_prefix=ACTION_THREAD_NAME_PREFIX)
        self._images.prepare()
        self._worker.start()
        self._event_loop = asyncio.get_running_loop()
        if self._camera_key is not None:
            self._camera_key.start()
            async with self._switch_lock:
                await self._show_mode_on_the_light()

    def shut_down(self) -> None:
        if self._camera_key is not None:
            self._camera_key.shutdown()
        self.looks.stop_for_shutdown()
        self._worker.shutdown()
        self.looks.wait_for_the_run_to_end(LOOK_RUN_JOIN_S)
        self._images.wipe()
        self._shut_down_the_action_executor()

    def _shut_down_the_action_executor(self) -> None:
        action_executor = self._action_executor
        self._action_executor = None
        if action_executor is not None:
            action_executor.shutdown(wait=False, cancel_futures=True)

    async def _run_on_an_action_thread[**P, R](self, action: Callable[P, R], *args: P.args, **kwargs: P.kwargs) -> R:
        action_executor = self._action_executor
        if action_executor is None:
            raise RuntimeError("CC is not started.")
        loop = asyncio.get_running_loop()
        bound_action = functools.partial(action, *args, **kwargs)
        return await loop.run_in_executor(action_executor, bound_action)

    def status(self) -> dict[str, Any]:
        return {
            "ok": True,
            "service": SERVICE_NAME,
            "toggle_on": self._switch.camera_on,
            "enabled_by_caller": self._switch.enabled_by_caller,
            "off_reason": self._switch.off_reason,
            "camera_present": self._worker.camera_present,
            "device_name": self._settings.device_name,
            **self._camera.status(),
            "watch_mode": WATCH_MODE_NOT_BUILT,
            "looks": self.looks.status(),
            "camera_key": None if self._camera_key is None else self._camera_key.status(),
            "image_folder": str(self._images.path),
            "camera_worker": self._worker.worker_status(),
        }

    async def switch_camera(self, on: bool, switched_by: OffReason) -> dict[str, Any]:
        async with self._switch_lock:
            self._stop_the_looks_before_switching_off(on, switched_by)
            await self._run_on_an_action_thread(self._camera.set_mode, on, switched_by)
            await self._show_mode_on_the_light()
        return {"ok": True, "toggle_on": self._switch.camera_on}

    async def snapshot(self, request: SnapshotRequest | None) -> dict[str, Any]:
        options = request or SnapshotRequest()
        result = await self._run_on_an_action_thread(self._camera.snapshot, options.max_edge_px)
        return {"ok": True, **result}

    async def clip(self, request: ClipRequest) -> dict[str, Any]:
        result = await self._run_on_an_action_thread(self._camera.clip, request.seconds, request.frames, request.max_edge_px)
        return {"ok": True, **result}

    async def start_looks(self, request: LookStartRequest | None) -> dict[str, Any]:
        options = request or LookStartRequest()
        async with self._switch_lock:
            started_run = self.looks.start(options.interval_s, options.max_looks, options.max_edge_px)
        return {"ok": True, **started_run}

    def stop_looks(self) -> dict[str, Any]:
        stopped = self.looks.stop()
        return {"ok": True, **stopped}

    async def next_look(self, run: int | None, after: int, timeout_s: float) -> dict[str, Any]:
        if timeout_s >= self._settings.look_idle_s:
            raise ControllerError(
                "INVALID_REQUEST",
                f"timeout_s must be below CC_LOOK_IDLE_S ({self._settings.look_idle_s:g} s), "
                "or the run ends as idle while the caller still waits",
            )
        answer = await self._run_on_an_action_thread(self.looks.next_look, run, after, timeout_s)
        return {"ok": True, **answer}

    async def _show_mode_on_the_light(self) -> None:
        await self._run_on_an_action_thread(self._set_the_light, self._switch.camera_on)

    def _set_the_light(self, on: bool) -> None:
        if self._camera_key is None or not self._camera_key_has_light:
            return
        try:
            self._camera_key.show_on_light(on)
        except Exception:
            logger.exception("The camera key's light could not be set to match camera mode")

    def _stop_the_looks_before_switching_off(self, on: bool, switched_by: OffReason) -> None:
        if not on and self._switch.camera_on:
            self.looks.stop_for_camera_off(switched_by)

    async def _follow_key_gesture(self, gesture: Gesture) -> None:
        async with self._switch_lock:
            if not self._switch.enabled_by_caller:
                logger.info("The camera key (%s) was pressed with camera mode not started by POST /start or POST /toggle; it stays off", gesture)
                await self._show_mode_on_the_light()
                return
            turn_on = not self._switch.camera_on
            self._stop_the_looks_before_switching_off(turn_on, "key")
            await self._run_on_an_action_thread(self._camera.set_mode, turn_on, "key")
            await self._show_mode_on_the_light()
        logger.info("The camera key (%s) switched camera mode %s", gesture, "on" if turn_on else "off")

    def _on_key_gesture(self, gesture: Gesture) -> None:
        future = asyncio.run_coroutine_threadsafe(self._follow_key_gesture(gesture), self._event_loop)
        future.add_done_callback(_log_key_failure)


def _log_key_failure(future: concurrent.futures.Future[None]) -> None:
    error = future.exception()
    if error is not None:
        logger.error("The camera key's switch failed: %s", error)


def build_app_defaults() -> dict[str, str]:
    temp_root = Path(tempfile.gettempdir())
    image_root = temp_root / APP_FOLDER_NAME / "cc"
    return {IMAGE_DIR_SETTING: str(image_root)}


def build_cc_settings(app_settings: ControllerSettings) -> CcSettings:
    environment = read_environment_with_prefix(ENVIRONMENT_PREFIX)
    app_defaults = build_app_defaults()
    hand_over_to_copied_code({**app_defaults, **environment})
    own_settings = CcSettings.from_env()
    return dataclasses.replace(own_settings, host=app_settings.host, port=app_settings.port)


def resolve_configured_camera_key(configured: ConfiguredKey) -> KeyName:
    try:
        return resolve_camera_key(configured.key)
    except ValueError as error:
        raise ValueError(f"{configured.setting_name()} {configured.key!r}: {error}") from error


def key_has_light(key: KeyName, with_shift: bool) -> bool:
    return key.code in LOCK_KEY_CODES and not with_shift


def read_windows_camera_key(
    settings: CcSettings,
    camera_key: ConfiguredKey | None,
    open_key: Callable[[int], KeyState] = WindowsKeyState,
) -> BoundKey | None:
    if camera_key is None:
        return None
    name = resolve_configured_camera_key(camera_key)
    has_light = key_has_light(name, camera_key.with_shift)
    key_state = open_key(name.code)
    shift_state = open_key(SHIFT_KEY_CODE)
    qualified = ShiftQualifiedKeyState(key_state, shift_state, camera_key.with_shift, has_light)
    return BoundKey(state=qualified, name=name, has_light=has_light)


def create_camera_service(settings: CcSettings, camera_key: BoundKey | None) -> CameraService:
    worker = CameraWorker(settings)
    folder = ImageFolder(settings.image_root)
    return CameraService(settings, worker, folder, camera_key)


def allowed_hosts_for_port(port: int) -> frozenset[str]:
    return frozenset({f"127.0.0.1:{port}", f"localhost:{port}"})


class RefuseRequestsAWebPageCouldSend:
    """Answers 403 to any request but GET /cc/health without a JSON content type or a local Host."""

    def __init__(self, app: ASGIApp, read_allowed_hosts: Callable[[], frozenset[str]]) -> None:
        self._app = app
        self._read_allowed_hosts = read_allowed_hosts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http" or scope["path"] == HEALTH_PATH:
            await self._app(scope, receive, send)
            return
        headers = Headers(scope=scope)
        refusal = _client_request_refusal(headers, self._read_allowed_hosts())
        if refusal is None:
            await self._app(scope, receive, send)
            return
        logger.warning("Refused %s %s: %s", scope["method"], scope["path"], refusal)
        error = ControllerError("REQUEST_NOT_FROM_A_CLIENT", refusal)
        response = JSONResponse(status_code=403, content=error.to_payload())
        await response(scope, receive, send)


def _client_request_refusal(headers: Headers, allowed_hosts: frozenset[str]) -> str | None:
    host = headers.get("host", "").lower()
    if host not in allowed_hosts:
        expected = " or ".join(sorted(allowed_hosts))
        return f"Host '{host}' is not {expected}; CC answers only clients on this machine."
    content_type = headers.get("content-type", "")
    media_type = content_type.split(";", 1)[0].strip().lower()
    if media_type != JSON_MEDIA_TYPE:
        return (f"Content-Type '{content_type}' is not {JSON_MEDIA_TYPE}; every request but GET /health must send "
                f"Content-Type: {JSON_MEDIA_TYPE}, also without a body.")
    return None


async def validation_exception_handler(request: Request, exc: RequestValidationError) -> JSONResponse:
    error = ControllerError("INVALID_REQUEST", _describe_validation_errors(exc))
    return JSONResponse(status_code=422, content=error.to_payload())


async def controller_error_handler(request: Request, exc: ControllerError) -> JSONResponse:
    status_code = 422 if exc.code == "INVALID_REQUEST" else 200
    return JSONResponse(status_code=status_code, content=exc.to_payload())


async def internal_error_handler(request: Request, exc: Exception) -> JSONResponse:
    logger.exception("Unhandled error on %s", request.url.path)
    error = ControllerError("CONTROLLER_INTERNAL_ERROR", str(exc))
    return JSONResponse(error.to_payload())


def _describe_validation_errors(exc: RequestValidationError) -> str:
    parts = []
    for error in exc.errors():
        location = ".".join(str(part) for part in error.get("loc", ()))
        parts.append(f"{location}: {error.get('msg')}")
    return "; ".join(parts)


class CcModule:
    name = "cc"
    label = "CC"
    prefix = "/cc"
    requires_auth = False
    exception_handlers: Mapping[type[Exception], ExceptionHandler] = {
        RequestValidationError: validation_exception_handler,
        ControllerError: controller_error_handler,
        Exception: internal_error_handler,
    }

    def __init__(
        self,
        build_settings: Callable[[ControllerSettings], CcSettings] = build_cc_settings,
        read_key: Callable[[CcSettings, ConfiguredKey | None], BoundKey | None] = read_windows_camera_key,
        create_service: Callable[[CcSettings, BoundKey | None], CameraService] = create_camera_service,
    ) -> None:
        self._build_settings = build_settings
        self._read_key = read_key
        self._create_service = create_service
        self._service: CameraService | None = None
        self._allowed_hosts: frozenset[str] = frozenset()
        self.middleware = [Middleware(RefuseRequestsAWebPageCouldSend, read_allowed_hosts=lambda: self._allowed_hosts)]

    @property
    def service(self) -> CameraService:
        if self._service is None:
            raise RuntimeError("CC is not started.")
        return self._service

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()

        @router.get("/health", response_model=HealthResponse)
        async def health() -> HealthResponse:
            return HealthResponse(status="ok", service=SERVICE_NAME)

        @router.get("/status")
        async def status() -> dict[str, Any]:
            return self.service.status()

        @router.post("/start")
        async def start() -> dict[str, Any]:
            return await self.service.switch_camera(True, "toggle")

        @router.post("/toggle")
        async def toggle(request: ToggleRequest) -> dict[str, Any]:
            return await self.service.switch_camera(request.on, "toggle")

        @router.post("/snapshot")
        async def snapshot(request: SnapshotRequest | None = None) -> dict[str, Any]:
            return await self.service.snapshot(request)

        @router.post("/clip")
        async def clip(request: ClipRequest) -> dict[str, Any]:
            return await self.service.clip(request)

        @router.post("/looks")
        async def start_looks(request: LookStartRequest | None = None) -> dict[str, Any]:
            return await self.service.start_looks(request)

        @router.post("/looks/stop")
        async def stop_looks() -> dict[str, Any]:
            return self.service.stop_looks()

        @router.get("/looks/next")
        async def next_look(
            run: int | None = Query(default=None, ge=1),
            after: int = Query(default=0, ge=0),
            timeout_s: float = Query(default=DEFAULT_NEXT_TIMEOUT_S, gt=0, le=LONGEST_NEXT_TIMEOUT_S),
        ) -> dict[str, Any]:
            return await self.service.next_look(run, after, timeout_s)

        return router

    async def start(self, settings: ControllerSettings) -> None:
        self._allowed_hosts = allowed_hosts_for_port(settings.port)
        cc_settings = self._build_settings(settings)
        configured_key = settings.keys.get(CAMERA_KEY)
        if configured_key is None:
            logger.info("No '%s' key is configured; camera mode has no key", CAMERA_KEY)
        camera_key = self._read_key(cc_settings, configured_key)
        service = self._create_service(cc_settings, camera_key)
        try:
            await service.start_up()
        except Exception:
            service.shut_down()
            raise
        self._service = service
        logger.info("CC started with camera mode off; image folder %s", cc_settings.image_root)

    async def stop(self) -> None:
        service = self._service
        if service is None:
            return
        self._service = None
        service.shut_down()
