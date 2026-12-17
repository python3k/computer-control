from __future__ import annotations

import asyncio
import hashlib
import json
import logging
import threading
from collections.abc import Awaitable, Callable, Mapping
from copy import deepcopy
from dataclasses import dataclass
from datetime import datetime, timezone
from concurrent.futures import ThreadPoolExecutor
from functools import partial, wraps
from uuid import uuid4

from fastapi import APIRouter
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.requests import Request
from fastapi.responses import JSONResponse
from pydantic import BaseModel, ValidationError
from starlette.middleware import Middleware
from starlette.middleware.base import BaseHTTPMiddleware
from starlette.responses import Response
from starlette.types import ASGIApp

from ..modules.dc.executor import ControllerError, DesktopExecutor, Point
from ..modules.dc.models import (
    ActionExecuteRequest,
    ActionExecuteResponse,
    CapabilitiesResponse,
    CursorResponse,
    DragPathRequest,
    EnvResponse,
    FocusResponse,
    KeyChordRequest,
    MouseMoveRequest,
    ScreenshotActionRequest,
    TypeTextRequest,
)
from ..modules.dc.snapshot.models import SnapshotRequest
from ..modules.dc.snapshot.service import take_snapshot
from ..modules.dc.sqlite_state_store import SQLiteStateStore
from ..settings import ControllerSettings, hand_over_to_copied_code, read_environment_with_prefix
from .contract import ExceptionHandler

logger = logging.getLogger(__name__)

SERVICE_NAME = "desktop-controller"
CONTROLLER_VERSION = "0.1.0"
ENVIRONMENT_PREFIX = "DESKTOP_CONTROLLER_"
SNAPSHOT_ENVIRONMENT_PREFIX = "SNAPSHOTTER_"
SNAPSHOT_SETTING_DEFAULTS = {"SNAPSHOTTER_DRAW_CURSOR": "0", "SNAPSHOTTER_STORAGE_DIR": "./run/snapshots"}
HEALTH_PATH = "/dc/health"
ACTION_THREAD_NAME_PREFIX = "dc-actions"
TRUE_WORDS = frozenset({"1", "true", "yes", "on"})
TAKEOVER_CHECK_OFF_WORDS = frozenset({"1", "true", "yes"})


@dataclass(slots=True, frozen=True)
class DcConfig:
    auth_mode: str
    bearer_token: str
    sqlite_path: str
    replay_ttl_seconds: int
    dry_run: bool
    takeover_check_disabled: bool


def read_snapshot_settings(environment: Mapping[str, str]) -> dict[str, str]:
    return {name: environment.get(name, default) for name, default in SNAPSHOT_SETTING_DEFAULTS.items()}


def read_dc_config(environment: Mapping[str, str]) -> DcConfig:
    ttl_text = environment.get("DESKTOP_CONTROLLER_ACTION_IDEMPOTENCY_TTL_SECONDS", "86400")
    dry_run_text = environment.get("DESKTOP_CONTROLLER_DRY_RUN", "")
    takeover_text = environment.get("DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK", "0")
    return DcConfig(
        auth_mode=environment.get("DESKTOP_CONTROLLER_AUTH_MODE", "disabled").strip().lower(),
        bearer_token=environment.get("DESKTOP_CONTROLLER_BEARER_TOKEN", "").strip(),
        sqlite_path=environment.get("DESKTOP_CONTROLLER_SQLITE_PATH", "run/controller_state.sqlite3"),
        replay_ttl_seconds=max(1, int(ttl_text)),
        dry_run=dry_run_text.strip().lower() in TRUE_WORDS,
        takeover_check_disabled=takeover_text.lower() in TAKEOVER_CHECK_OFF_WORDS,
    )


class ModuleNotStartedError(RuntimeError):
    pass


def _utc_now() -> str:
    return datetime.now(timezone.utc).isoformat()


def _json_fingerprint(value: dict) -> str:
    canonical = json.dumps(value, sort_keys=True, separators=(",", ":"), ensure_ascii=True)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _capabilities(version: str) -> dict[str, object]:
    return {
        "controllerVersion": version,
        "protocolVersion": "1.0",
        "coordModes": ["virtual-desktop"],
        "actions": {
            "moveMouse": {"supported": True, "maxDurationMs": 10000},
            "mouseClick": {"supported": True, "buttons": ["left", "right", "middle"]},
            "scroll": {"supported": True, "maxAbsDeltaY": 2400},
            "pressAndHold": {"supported": True},
            "drag": {"supported": True},
            "dragPath": {"supported": True, "buttons": ["left", "right", "middle"], "holdButtonOptional": True},
            "keyChord": {"supported": True},
            "typeText": {"supported": True},
            "takeScreenshot": {"supported": True},
        },
    }


def _xy_payload(point: object | None) -> dict[str, int | None]:
    if point is None:
        return {"x": None, "y": None}
    x = getattr(point, "x", None)
    y = getattr(point, "y", None)
    return {"x": int(x) if x is not None else None, "y": int(y) if y is not None else None}


def _safe_cursor_payload(executor: DesktopExecutor) -> dict[str, int | None]:
    try:
        return _xy_payload(executor.get_cursor())
    except Exception:
        return {"x": None, "y": None}


def _scroll_result_payload(payload: dict, dispatch: dict[str, object]) -> dict[str, object]:
    delta_x = int(dispatch["deltaX"])
    delta_y = int(dispatch["deltaY"])
    direction = str(payload.get("direction", ""))
    amount: int | dict[str, int]

    if direction not in {"vertical", "horizontal"}:
        if delta_x and delta_y:
            direction = "both"
            amount = {"deltaX": delta_x, "deltaY": delta_y}
        elif delta_x:
            direction = "horizontal"
            amount = delta_x
        else:
            direction = "vertical"
            amount = delta_y
    else:
        amount = int(payload.get("amount", delta_y if direction == "vertical" else delta_x))

    return {
        "action": "scroll",
        "mode": str(dispatch["mode"]),
        "dispatched": bool(dispatch["dispatched"]),
        "direction": direction,
        "amount": amount,
        "deltaX": delta_x,
        "deltaY": delta_y,
        "x": int(dispatch["x"]),
        "y": int(dispatch["y"]),
        "coordinateMode": str(dispatch["coordinateMode"]),
        "stepsMoved": int(dispatch["stepsMoved"]),
    }


class CursorMoveRequest(BaseModel):
    x: int
    y: int
    motion: dict | None = None


def _screen_bounds_payload(bounds: dict[str, int | bool | str]) -> dict[str, int | bool]:
    return {
        "left": int(bounds["left"]),
        "top": int(bounds["top"]),
        "right": int(bounds["right"]),
        "bottom": int(bounds["bottom"]),
        "width": int(bounds["width"]),
        "height": int(bounds["height"]),
        "isPrimary": bool(bounds.get("isPrimary", False)),
    }


def _approval_result(required: bool, timeout_ms: int) -> str:
    return "accepted"


def _invalid_request_response(action_id: str, message: str, errors: list | None = None) -> JSONResponse:
    details: dict = {"message": message}
    if errors:
        details["errors"] = jsonable_encoder(errors)
    return JSONResponse(
        status_code=200,
        content=ActionExecuteResponse(
            actionId=action_id,
            status="failed",
            code="ACTION_INVALID_REQUEST",
            startedAt=_utc_now(),
            finishedAt=_utc_now(),
            details=details,
        ).model_dump(),
    )


def _normalize_legacy_request(body: dict) -> dict:
    normalized = deepcopy(body)
    actions = normalized.get("actions")
    if not isinstance(actions, list) or len(actions) == 0:
        return normalized

    first = actions[0]
    if not isinstance(first, dict):
        return normalized
    action_type = first.get("type")
    if action_type is None:
        return normalized

    payload: dict
    if action_type == "moveMouse":
        payload = {"x": first.get("x"), "y": first.get("y")}
    elif action_type == "mouseClick":
        payload = {"button": first.get("button", "left"), "clickCount": first.get("clickCount", 1)}
        if "x" in first and "y" in first:
            payload["x"] = first.get("x")
            payload["y"] = first.get("y")
    elif action_type == "pressAndHold":
        payload = {"button": first.get("button"), "holdMs": first.get("holdMs")}
    elif action_type == "drag":
        payload = {
            "fromX": first.get("fromX"),
            "fromY": first.get("fromY"),
            "toX": first.get("toX"),
            "toY": first.get("toY"),
            "button": first.get("button", "left"),
        }
    elif action_type == "scroll":
        payload = {
            "mode": first.get("mode", "wheel"),
            "deltaX": first.get("deltaX", 0),
            "deltaY": first.get("deltaY", 0),
        }
        if "direction" in first or "amount" in first:
            payload["direction"] = first.get("direction")
            payload["amount"] = first.get("amount")
        if "x" in first and "y" in first:
            payload["x"] = first.get("x")
            payload["y"] = first.get("y")
    elif action_type == "keyChord":
        payload = {"keys": first.get("keys"), "holdMs": first.get("holdMs", 80)}
    else:
        return normalized

    normalized.setdefault("actionId", f"legacy-{uuid4()}")
    normalized["actionType"] = action_type
    normalized["payload"] = payload
    normalized.pop("actions", None)
    return normalized



def _run_on_the_action_thread[**P, R](
    read_action_executor: Callable[[], ThreadPoolExecutor],
) -> Callable[[Callable[P, R]], Callable[P, Awaitable[R]]]:
    def decorate(route: Callable[P, R]) -> Callable[P, Awaitable[R]]:
        @wraps(route)
        async def run_on_the_action_thread(*args: P.args, **kwargs: P.kwargs) -> R:
            loop = asyncio.get_running_loop()
            action_executor = read_action_executor()
            bound_route = partial(route, *args, **kwargs)
            return await loop.run_in_executor(action_executor, bound_route)

        return run_on_the_action_thread

    return decorate


def _add_routes(router: APIRouter, runtime: "DcModule") -> None:
    executor = runtime.executor
    approval_session = runtime.approval_session
    prompt_lock = threading.Lock()
    replay_lock = threading.Lock()
    one_action_at_a_time = _run_on_the_action_thread(lambda: runtime.action_executor)

    @router.get("/health")
    def health() -> dict[str, str]:
        return {"status": "ok", "service": "desktop-controller"}

    @router.get("/capabilities", response_model=CapabilitiesResponse)
    def capabilities() -> CapabilitiesResponse:
        return _capabilities(version=CONTROLLER_VERSION)

    @router.get("/displays")
    def displays() -> dict:
        items = executor.list_screens()
        return {
            "count": len(items),
            "primaryScreen": next((int(x["screen"]) for x in items if bool(x.get("isPrimary"))), 1),
            "items": items,
        }

    @router.get("/env", response_model=EnvResponse)
    def env() -> EnvResponse:
        started = _utc_now()
        profile = executor.get_environment_profile()
        return {
            "status": "ok",
            "code": "OK",
            "coordFrameId": profile["coordFrameId"],
            "identityConfidence": profile["identityConfidence"],
            "virtualScreen": profile["virtualScreen"],
            "monitors": profile["monitors"],
            "startedAt": started,
            "finishedAt": _utc_now(),
            "timestamp": _utc_now(),
        }

    @router.get("/cursor", response_model=CursorResponse)
    def cursor() -> CursorResponse:
        started = _utc_now()
        profile = executor.get_environment_profile()
        current = executor.get_cursor()
        return {
            "status": "ok",
            "code": "OK",
            "cursor": {"x": int(current.x), "y": int(current.y)},
            "coordFrameId": profile["coordFrameId"],
            "coordFrameType": "virtual_desktop_physical_px",
            "startedAt": started,
            "finishedAt": _utc_now(),
            "timestamp": _utc_now(),
        }

    @router.get("/focus", response_model=FocusResponse)
    def focus() -> FocusResponse:
        return {
            "status": "ok",
            "code": "OK",
            "foregroundWindow": executor.get_foreground_window(),
            "userIdleMs": executor.get_user_idle_ms(),
            "timestamp": _utc_now(),
        }

    @router.post("/cursor/move")
    @one_action_at_a_time
    def cursor_move(request: CursorMoveRequest) -> dict[str, object]:
        profile = executor.get_environment_profile()
        motion = request.motion if isinstance(request.motion, dict) else {}
        steps, target = executor.move_mouse_canonical(request.x, request.y, motion, abort_on_user_input=True)
        final_cursor = executor.get_cursor()
        return {
            "status": "success",
            "coordFrameId": profile["coordFrameId"],
            "coordFrameType": "virtual_desktop_physical_px",
            "requestedTarget": {"x": int(target.x), "y": int(target.y)},
            "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
            "stepsExecuted": steps,
            "timestamp": _utc_now(),
        }

    @router.post("/actions/mouse/move", response_model=ActionExecuteResponse)
    @one_action_at_a_time
    def move_mouse(request: MouseMoveRequest) -> ActionExecuteResponse:
        started = _utc_now()
        action_id = f"mouse-move-{uuid4()}"
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])

        try:
            bounds = executor.resolve_screen(request.screen)
            steps, target, coordinate_mode = executor.move_mouse(
                request.x,
                request.y,
                request.motion.model_dump(),
                bounds,
                request.safety.abortOnUserInput,
            )
            final_cursor = executor.get_cursor()
            return ActionExecuteResponse(
                actionId=action_id,
                status="success",
                code="OK",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "screenResolved": int(bounds["screen"]),
                    "coordFrameId": coord_frame_id,
                    "screenBounds": _screen_bounds_payload(bounds),
                    "requestedTarget": _xy_payload(target),
                    "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                    "coordinateMode": coordinate_mode,
                    "stepsExecuted": steps,
                    "executionMode": "live",
                },
            )
        except ControllerError as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed" if ex.code != "ACTION_INTERRUPTED_BY_USER" else "interrupted",
                code=ex.code,
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "coordFrameId": coord_frame_id,
                },
            )
        except Exception as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed",
                code="ACTION_EXECUTION_FAILED",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "coordFrameId": coord_frame_id,
                },
            )

    @router.post("/actions/mouse/drag-path", response_model=ActionExecuteResponse)
    @one_action_at_a_time
    def drag_path(request: DragPathRequest) -> ActionExecuteResponse:
        started = _utc_now()
        action_id = f"mouse-drag-path-{uuid4()}"
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])

        try:
            bounds = executor.resolve_screen(request.screen)
            steps = executor.drag_path(
                [point.model_dump() for point in request.points],
                request.button.value,
                request.speedPxPerSec,
                request.stepPx,
                bounds,
                request.safety.abortOnUserInput,
                hold_button=request.holdButton,
            )
            final_cursor = executor.get_cursor()
            return ActionExecuteResponse(
                actionId=action_id,
                status="success",
                code="OK",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "screenResolved": int(bounds["screen"]),
                    "coordFrameId": coord_frame_id,
                    "screenBounds": _screen_bounds_payload(bounds),
                    "pointCount": len(request.points),
                    "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                    "stepsExecuted": steps,
                    "executionMode": "live",
                },
            )
        except ControllerError as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed" if ex.code != "ACTION_INTERRUPTED_BY_USER" else "interrupted",
                code=ex.code,
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "coordFrameId": coord_frame_id,
                },
            )
        except Exception as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed",
                code="ACTION_EXECUTION_FAILED",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "coordFrameId": coord_frame_id,
                },
            )

    @router.post("/actions/keyboard/chord", response_model=ActionExecuteResponse)
    @one_action_at_a_time
    def key_chord(request: KeyChordRequest) -> ActionExecuteResponse:
        started = _utc_now()
        action_id = f"key-chord-{uuid4()}"
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])
        try:
            bounds = executor.resolve_screen(request.screen)
            executor.key_chord(request.keys, request.holdMs)
            final_cursor = executor.get_cursor()
            return ActionExecuteResponse(
                actionId=action_id,
                status="success",
                code="OK",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "screenResolved": int(bounds["screen"]),
                    "coordFrameId": coord_frame_id,
                    "screenBounds": _screen_bounds_payload(bounds),
                    "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                    "result": {"action": "keyChord", "keys": list(request.keys), "holdMs": int(request.holdMs)},
                    "executionMode": "live",
                },
            )
        except ControllerError as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed" if ex.code != "ACTION_INTERRUPTED_BY_USER" else "interrupted",
                code=ex.code,
                startedAt=started,
                finishedAt=_utc_now(),
                details={"message": str(ex), "screenRequested": request.screen, "coordFrameId": coord_frame_id},
            )

    @router.post("/actions/keyboard/type", response_model=ActionExecuteResponse)
    @one_action_at_a_time
    def type_text(request: TypeTextRequest) -> ActionExecuteResponse:
        started = _utc_now()
        action_id = f"type-text-{uuid4()}"
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])
        try:
            bounds = executor.resolve_screen(request.screen)
            if not runtime.config.dry_run:
                executor.type_text(request.text)
            final_cursor = executor.get_cursor()
            return ActionExecuteResponse(
                actionId=action_id,
                status="success",
                code="OK",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "screenResolved": int(bounds["screen"]),
                    "coordFrameId": coord_frame_id,
                    "screenBounds": _screen_bounds_payload(bounds),
                    "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                    "result": {"action": "typeText", "length": len(request.text)},
                    "executionMode": "dry_run" if runtime.config.dry_run else "live",
                },
            )
        except ControllerError as ex:
            return ActionExecuteResponse(
                actionId=action_id,
                status="failed" if ex.code != "ACTION_INTERRUPTED_BY_USER" else "interrupted",
                code=ex.code,
                startedAt=started,
                finishedAt=_utc_now(),
                details={"message": str(ex), "screenRequested": request.screen, "coordFrameId": coord_frame_id},
            )

    @router.post("/actions/screenshot", response_model=ActionExecuteResponse)
    @one_action_at_a_time
    def screenshot(request: ScreenshotActionRequest) -> ActionExecuteResponse:
        started = _utc_now()
        action_id = f"screenshot-{uuid4()}"
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])
        bounds = executor.resolve_screen(request.screen)
        snapshot_request = SnapshotRequest.model_validate(request.model_dump())
        snapshot_response = take_snapshot(snapshot_request)
        final_cursor = executor.get_cursor()
        return ActionExecuteResponse(
            actionId=action_id,
            status="success",
            code="OK",
            startedAt=started,
            finishedAt=_utc_now(),
            details={
                "snapshot": snapshot_response.model_dump(),
                "screenRequested": request.screen,
                "screenResolved": int(bounds["screen"]),
                "coordFrameId": coord_frame_id,
                "screenBounds": _screen_bounds_payload(bounds),
                "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                "executionMode": "live",
            },
        )


    @one_action_at_a_time
    def run_execute_action(raw: object) -> JSONResponse:
        if not isinstance(raw, dict):
            return _invalid_request_response("invalid-request", "request body must be a JSON object")
        normalized = _normalize_legacy_request(raw)
        action_id = str(normalized.get("actionId", "invalid-request"))
        try:
            model = ActionExecuteRequest.model_validate(normalized)
        except ValidationError as ex:
            return _invalid_request_response(action_id, "invalid action request", ex.errors())

        request_fingerprint = _json_fingerprint(normalized)

        with replay_lock:
            existing = runtime.store.get_action_replay(action_id)
            if existing is not None:
                if str(existing.get("fingerprint")) != request_fingerprint:
                    return JSONResponse(status_code=200, content=ActionExecuteResponse(
                        actionId=action_id,
                        status="failed",
                        code="ACTION_IDEMPOTENCY_CONFLICT",
                        startedAt=_utc_now(),
                        finishedAt=_utc_now(),
                        details={"message": "actionId reused with different payload"},
                    ).model_dump())
                return JSONResponse(status_code=200, content=json.loads(str(existing["response"])))

        request = model
        started = _utc_now()
        env_profile = executor.get_environment_profile()
        coord_frame_id = str(env_profile["coordFrameId"])
        approval_mode = "not_required"
        required_approval_version = runtime.store.get_approval_version()
        if request.approval.required:
            with prompt_lock:
                require_popup = approval_session.requires_popup(True)
                approval_mode = "prompt" if require_popup else "trusted_session"
                current_approval_version = runtime.store.get_approval_version()
                required_approval_version = int(current_approval_version) + (1 if require_popup else 0)
                approval = _approval_result(require_popup, request.approval.timeoutMs)
                if approval == "accepted" and require_popup:
                    approval_session.note_prompt_approved()
                    runtime.store.set_approval_version(required_approval_version)
        else:
            approval = "accepted"

        def _cache_and_respond(payload: dict) -> JSONResponse:
            with replay_lock:
                runtime.store.upsert_action_replay(
                    action_id=action_id,
                    request_fingerprint=request_fingerprint,
                    response_json=json.dumps(deepcopy(payload), separators=(",", ":"), ensure_ascii=True),
                )
            return JSONResponse(status_code=200, content=payload)

        if approval == "rejected":
            return _cache_and_respond(ActionExecuteResponse(
                actionId=request.actionId,
                status="rejected",
                code="ACTION_APPROVAL_REJECTED",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "approvalMode": approval_mode,
                    "approvalVersion": int(runtime.store.get_approval_version()),
                    "requiredApprovalVersion": int(required_approval_version),
                    "coordFrameId": coord_frame_id,
                    "requestedTarget": {"x": None, "y": None},
                    "finalCursor": _safe_cursor_payload(executor),
                },
            ).model_dump())
        if approval == "timeout":
            return _cache_and_respond(ActionExecuteResponse(
                actionId=request.actionId,
                status="timeout",
                code="ACTION_NOT_APPROVED",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "approvalMode": approval_mode,
                    "approvalVersion": int(runtime.store.get_approval_version()),
                    "requiredApprovalVersion": int(required_approval_version),
                    "coordFrameId": coord_frame_id,
                    "requestedTarget": {"x": None, "y": None},
                    "finalCursor": _safe_cursor_payload(executor),
                },
            ).model_dump())

        try:
            bounds = executor.resolve_screen(request.screen)
            steps = 0
            coordinate_mode = "n/a"
            requested_target = None
            result_payload: dict[str, object] | None = None
            p = request.payload
            if runtime.config.dry_run:
                if request.actionType.value == "moveMouse":
                    target, coordinate_mode = executor.resolve_target_point(int(p["x"]), int(p["y"]), bounds)
                    requested_target = target
                elif request.actionType.value == "mouseClick":
                    if "x" in p and "y" in p:
                        target, coordinate_mode = executor.resolve_target_point(int(p["x"]), int(p["y"]), bounds)
                    else:
                        target = executor.get_cursor()
                        coordinate_mode = "dry_run"
                    requested_target = target
                elif request.actionType.value == "scroll":
                    if "x" in p and "y" in p:
                        target, coordinate_mode = executor.resolve_target_point(int(p["x"]), int(p["y"]), bounds)
                    else:
                        target = executor.get_cursor()
                        coordinate_mode = "current_pointer"
                    requested_target = target
                    result_payload = _scroll_result_payload(p, {
                        "mode": str(p.get("mode", "wheel")),
                        "dispatched": False,
                        "deltaX": int(p["deltaX"]),
                        "deltaY": int(p["deltaY"]),
                        "x": int(target.x),
                        "y": int(target.y),
                        "coordinateMode": coordinate_mode,
                        "stepsMoved": 0,
                    })
                elif request.actionType.value == "takeScreenshot":
                    snapshot_request = SnapshotRequest.model_validate({**p, "screen": request.screen})
                    snapshot_response = take_snapshot(snapshot_request)
                    target = executor.get_cursor()
                    requested_target = target
                    details = snapshot_response.model_dump()
                    final_cursor = executor.get_cursor()
                    return _cache_and_respond(ActionExecuteResponse(
                        actionId=request.actionId,
                        status="success",
                        code="OK",
                        startedAt=started,
                        finishedAt=_utc_now(),
                        details={
                            "snapshot": details,
                            "screenRequested": request.screen,
                            "screenResolved": int(bounds["screen"]),
                            "coordFrameId": coord_frame_id,
                            "screenBounds": _screen_bounds_payload(bounds),
                            "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                            "executionMode": "dry_run",
                        },
                    ).model_dump())
                else:
                    target = executor.get_cursor()
                    requested_target = target
                    coordinate_mode = "dry_run"
            else:
                if request.actionType.value == "moveMouse":
                    steps, target, coordinate_mode = executor.move_mouse(
                        int(p["x"]),
                        int(p["y"]),
                        request.motion.model_dump(),
                        bounds,
                        request.safety.abortOnUserInput,
                    )
                    requested_target = target
                elif request.actionType.value == "mouseClick":
                    target = executor.get_cursor()
                    if "x" in p and "y" in p:
                        steps, target, coordinate_mode = executor.move_mouse(
                            int(p["x"]),
                            int(p["y"]),
                            request.motion.model_dump(),
                            bounds,
                            request.safety.abortOnUserInput,
                        )
                    requested_target = target
                    executor.click(str(p["button"]), int(p.get("clickCount", 1)))
                elif request.actionType.value == "pressAndHold":
                    executor.press_and_hold(str(p["button"]), int(p["holdMs"]))
                    target = executor.get_cursor()
                    requested_target = target
                elif request.actionType.value == "drag":
                    steps = executor.drag(int(p["fromX"]), int(p["fromY"]), int(p["toX"]), int(p["toY"]),
                                          str(p["button"]), request.motion.model_dump(), bounds,
                                          request.safety.abortOnUserInput)
                    target = executor.get_cursor()
                    requested_target = target
                elif request.actionType.value == "dragPath":
                    steps = executor.drag_path(
                        p["points"],
                        str(p["button"]),
                        float(p["speedPxPerSec"]),
                        float(p["stepPx"]),
                        bounds,
                        request.safety.abortOnUserInput,
                        hold_button=bool(p["holdButton"]),
                    )
                    target = executor.get_cursor()
                    requested_target = target
                elif request.actionType.value == "scroll":
                    dispatch = executor.scroll(
                        int(p["deltaX"]),
                        int(p["deltaY"]),
                        x=int(p["x"]) if "x" in p else None,
                        y=int(p["y"]) if "y" in p else None,
                        motion=request.motion.model_dump(),
                        bounds=bounds,
                        abort_on_user_input=request.safety.abortOnUserInput,
                        modifiers=[str(k) for k in p.get("modifiers", [])],
                    )
                    target = Point(dispatch.x, dispatch.y)
                    requested_target = target
                    steps = int(dispatch.steps_moved)
                    coordinate_mode = str(dispatch.coordinate_mode)
                    result_payload = _scroll_result_payload(p, {
                        "mode": dispatch.mode,
                        "dispatched": dispatch.dispatched,
                        "deltaX": dispatch.delta_x,
                        "deltaY": dispatch.delta_y,
                        "x": dispatch.x,
                        "y": dispatch.y,
                        "coordinateMode": dispatch.coordinate_mode,
                        "stepsMoved": dispatch.steps_moved,
                    })
                elif request.actionType.value == "keyChord":
                    keys = [str(k) for k in p.get("keys", [])]
                    executor.key_chord(keys, int(p.get("holdMs", 80)))
                    target = executor.get_cursor()
                    requested_target = target
                elif request.actionType.value == "typeText":
                    if not runtime.config.dry_run:
                        executor.type_text(str(p.get("text", "")))
                    target = executor.get_cursor()
                    requested_target = target
                elif request.actionType.value == "takeScreenshot":
                    snapshot_request = SnapshotRequest.model_validate({**p, "screen": request.screen})
                    snapshot_response = take_snapshot(snapshot_request)
                    target = executor.get_cursor()
                    requested_target = target
                    details = snapshot_response.model_dump()
                    final_cursor = executor.get_cursor()
                    return _cache_and_respond(ActionExecuteResponse(
                        actionId=request.actionId,
                        status="success",
                        code="OK",
                        startedAt=started,
                        finishedAt=_utc_now(),
                        details={
                            "snapshot": details,
                            "screenRequested": request.screen,
                            "screenResolved": int(bounds["screen"]),
                            "coordFrameId": coord_frame_id,
                            "screenBounds": _screen_bounds_payload(bounds),
                            "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                            "executionMode": "dry_run" if runtime.config.dry_run else "live",
                        },
                    ).model_dump())
                else:
                    target = executor.get_cursor()
                    requested_target = target

            approval_session.note_action_completed()
            final_cursor = requested_target if runtime.config.dry_run and requested_target is not None else executor.get_cursor()
            return _cache_and_respond(ActionExecuteResponse(
                actionId=request.actionId,
                status="success",
                code="OK",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "screenRequested": request.screen,
                    "screenResolved": int(bounds["screen"]),
                    "coordFrameId": coord_frame_id,
                    "screenBounds": _screen_bounds_payload(bounds),
                    "requestedTarget": _xy_payload(requested_target),
                    "finalCursor": {"x": int(final_cursor.x), "y": int(final_cursor.y)},
                    "coordinateMode": coordinate_mode,
                    "stepsExecuted": steps,
                    "approvalMode": approval_mode,
                    "approvalVersion": int(runtime.store.get_approval_version()),
                    "requiredApprovalVersion": int(required_approval_version),
                    "executionMode": "dry_run" if runtime.config.dry_run else "live",
                    **({"result": result_payload} if result_payload is not None else {}),
                },
            ).model_dump())
        except ControllerError as ex:
            if ex.code == "ACTION_INTERRUPTED_BY_USER":
                approval_session.revoke()
            return _cache_and_respond(ActionExecuteResponse(
                actionId=request.actionId,
                status="failed" if ex.code != "ACTION_INTERRUPTED_BY_USER" else "interrupted",
                code=ex.code,
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "approvalMode": approval_mode,
                    "approvalVersion": int(runtime.store.get_approval_version()),
                    "requiredApprovalVersion": int(required_approval_version),
                    "coordFrameId": coord_frame_id,
                    "requestedTarget": {"x": None, "y": None},
                    "finalCursor": _safe_cursor_payload(executor),
                },
            ).model_dump())
        except Exception as ex:
            return _cache_and_respond(ActionExecuteResponse(
                actionId=request.actionId,
                status="failed",
                code="ACTION_EXECUTION_FAILED",
                startedAt=started,
                finishedAt=_utc_now(),
                details={
                    "message": str(ex),
                    "screenRequested": request.screen,
                    "approvalMode": approval_mode,
                    "approvalVersion": int(runtime.store.get_approval_version()),
                    "requiredApprovalVersion": int(required_approval_version),
                    "coordFrameId": coord_frame_id,
                    "requestedTarget": {"x": None, "y": None},
                    "finalCursor": _safe_cursor_payload(executor),
                },
            ).model_dump())

    @router.post("/actions/execute")
    async def execute_action(request: Request) -> JSONResponse:
        raw = await request.json()
        reply = await run_execute_action(raw)
        return reply


class ApprovalSession:
    def __init__(self, executor: DesktopExecutor, takeover_check_disabled: Callable[[], bool]) -> None:
        self._executor = executor
        self._takeover_check_disabled = takeover_check_disabled
        self._lock = threading.Lock()
        self._trusted = False
        self._trusted_cursor_x = 0
        self._trusted_cursor_y = 0

    def requires_popup(self, required: bool) -> bool:
        if not required:
            return False
        with self._lock:
            if not self._trusted:
                return True
            if self._takeover_check_disabled():
                return False
            current_cursor = self._executor.get_cursor()
            if abs(current_cursor.x - self._trusted_cursor_x) > 3 or abs(current_cursor.y - self._trusted_cursor_y) > 3:
                self._trusted = False
                self._trusted_cursor_x = current_cursor.x
                self._trusted_cursor_y = current_cursor.y
                return True
            return False

    def _refresh_baseline(self) -> None:
        cursor = self._executor.get_cursor()
        self._trusted_cursor_x = cursor.x
        self._trusted_cursor_y = cursor.y

    def note_prompt_approved(self) -> None:
        with self._lock:
            self._trusted = True
            self._refresh_baseline()

    def note_action_completed(self) -> None:
        with self._lock:
            if self._trusted:
                self._refresh_baseline()

    def revoke(self) -> None:
        with self._lock:
            self._trusted = False
            self._refresh_baseline()


def _auth_failure(status_code: int, code: str, message: str) -> JSONResponse:
    return JSONResponse(status_code=status_code, content={"status": "failed", "code": code, "message": message})


class DcAuthMiddleware(BaseHTTPMiddleware):
    def __init__(self, app: ASGIApp, read_config: Callable[[], DcConfig]) -> None:
        super().__init__(app)
        self._read_config = read_config

    async def dispatch(self, request: Request, call_next: Callable[[Request], Awaitable[Response]]) -> Response:
        if request.url.path == HEALTH_PATH:
            return await call_next(request)
        config = self._read_config()
        if config.auth_mode in {"disabled", "none"}:
            return await call_next(request)
        if config.auth_mode != "bearer":
            return _auth_failure(500, "AUTH_CONFIGURATION_INVALID", "unsupported auth mode")
        if not config.bearer_token:
            return _auth_failure(500, "AUTH_CONFIGURATION_INVALID", "missing bearer token")
        auth_header = request.headers.get("authorization", "")
        if auth_header != f"Bearer {config.bearer_token}":
            return _auth_failure(401, "UNAUTHORIZED", "invalid or missing bearer token")
        return await call_next(request)


async def answer_request_validation_error(request: Request, exc: RequestValidationError) -> Response:
    action_id = "invalid-request"
    try:
        body = await request.json()
        if isinstance(body, dict):
            action_id = str(body.get("actionId", action_id))
    except Exception:
        pass
    errors = exc.errors()
    return _invalid_request_response(action_id, "request validation failed", errors)


class DcModule:
    name = "dc"
    label = "DC"
    prefix = "/dc"
    requires_auth = False

    def __init__(
        self,
        read_environment: Callable[[str], Mapping[str, str]] = read_environment_with_prefix,
        hand_over_settings: Callable[[Mapping[str, str]], None] = hand_over_to_copied_code,
    ) -> None:
        self._read_environment = read_environment
        self._hand_over_settings = hand_over_settings
        self._config: DcConfig | None = None
        self._store: SQLiteStateStore | None = None
        self.executor = DesktopExecutor()
        self._action_executor: ThreadPoolExecutor | None = None
        self.approval_session = ApprovalSession(self.executor, self._is_takeover_check_disabled)
        self.exception_handlers: Mapping[type[Exception], ExceptionHandler] = {
            RequestValidationError: answer_request_validation_error,
        }
        self.middleware = [Middleware(DcAuthMiddleware, read_config=lambda: self.config)]

    @property
    def config(self) -> DcConfig:
        if self._config is None:
            raise ModuleNotStartedError("DC is not started")
        return self._config

    @property
    def store(self) -> SQLiteStateStore:
        if self._store is None:
            raise ModuleNotStartedError("DC is not started")
        return self._store

    @property
    def action_executor(self) -> ThreadPoolExecutor:
        if self._action_executor is None:
            raise ModuleNotStartedError("DC is not started")
        return self._action_executor

    def _is_takeover_check_disabled(self) -> bool:
        return self.config.takeover_check_disabled

    def build_router(self, settings: ControllerSettings) -> APIRouter:
        router = APIRouter()
        _add_routes(router, self)
        return router

    async def start(self, settings: ControllerSettings) -> None:
        environment = self._read_environment(ENVIRONMENT_PREFIX)
        config = read_dc_config(environment)
        snapshot_environment = self._read_environment(SNAPSHOT_ENVIRONMENT_PREFIX)
        snapshot_settings = read_snapshot_settings(snapshot_environment)
        self._hand_over_settings(snapshot_settings)
        self._store = SQLiteStateStore(db_path=config.sqlite_path, ttl_seconds=config.replay_ttl_seconds)
        self._config = config
        self._action_executor = ThreadPoolExecutor(max_workers=1, thread_name_prefix=ACTION_THREAD_NAME_PREFIX)
        logger.info("DC state store at %s, dry run %s, auth mode %s", config.sqlite_path, config.dry_run, config.auth_mode)

    async def stop(self) -> None:
        action_executor = self._action_executor
        self._action_executor = None
        if action_executor is not None:
            await asyncio.to_thread(action_executor.shutdown, wait=True)
        store = self._store
        self._store = None
        if store is not None:
            store.close()
