from __future__ import annotations

import threading
import time
from datetime import datetime, timezone
from typing import Any, Literal

from .camera_switch import CameraSwitch, OffReason
from .camera_worker import CameraWorker
from .config import ControllerSettings
from .errors import CameraTakenInCc, ControllerError
from .image_folder import ImageFolder

CaptureKind = Literal["snapshot", "clip", "look"]
SnapshotKind = Literal["snapshot", "look"]

MODE_OFF_MESSAGE = "Camera mode is off; switch it on with POST /start or POST /toggle {\"on\": true}."


class Camera:
    """Takes one capture at a time, only while camera mode is on.

    The gate lock makes "camera mode is on" and "the command reached the worker" one step, and "switch off" and "stop
    every running capture" another, so no capture can start after an off has returned.

    A timed look never waits: it is skipped when the camera is taken or a capture on request is waiting for it. A
    capture on request waits for a running look to finish, so a look never makes it fail, but answers busy when another
    capture on request runs.

    Switching camera mode off empties the image folder, after every running capture was stopped.
    """

    def __init__(self, settings: ControllerSettings, worker: CameraWorker, switch: CameraSwitch, folder: ImageFolder) -> None:
        self._settings = settings
        self._worker = worker
        self._switch = switch
        self._folder = folder
        self._gate = threading.Lock()
        self._turn = threading.Condition()
        self._capturing: CaptureKind | None = None
        self._requests_waiting = 0
        self._last_capture: dict[str, Any] | None = None
        self._last_error: dict[str, Any] | None = None

    @property
    def busy(self) -> bool:
        with self._turn:
            return self._capturing is not None

    def status(self) -> dict[str, Any]:
        with self._turn:
            return {
                "busy": self._capturing is not None,
                "capturing": self._capturing,
                "last_capture": self._last_capture,
                "last_error": self._last_error,
            }

    def set_mode(self, on: bool, switched_by: OffReason) -> bool:
        with self._gate:
            was_on = self._switch.set_camera(on, switched_by)
            if not on:
                stopped = ControllerError("CAMERA_MODE_OFF", "Camera mode was switched off during the capture; the capture was stopped.")
                self._worker.abort_pending(stopped)
                self._folder.empty()
        return was_on

    def snapshot(self, max_edge_px: int, kind: SnapshotKind = "snapshot") -> dict[str, Any]:
        command = {
            "command": "snapshot",
            "out_dir": str(self._folder.path),
            "max_edge_px": max_edge_px,
            "settle_ms": self._settings.settle_ms,
            "timeout_s": self._settings.snapshot_timeout_s,
        }
        limit_s = self._settings.snapshot_timeout_s + self._settings.watchdog_margin_s
        return self._capture(kind, command, limit_s)

    def clip(self, seconds: int, frames: int, max_edge_px: int) -> dict[str, Any]:
        command = {
            "command": "clip",
            "out_dir": str(self._folder.path),
            "seconds": seconds,
            "frames": frames,
            "max_edge_px": max_edge_px,
            "record_extra_s": self._settings.clip_extra_s,
            "frames_timeout_s": self._settings.frames_timeout_s,
        }
        worker_bound_s = seconds + self._settings.clip_extra_s + self._settings.frames_timeout_s
        limit_s = worker_bound_s + self._settings.watchdog_margin_s
        return self._capture("clip", command, limit_s)

    def _capture(self, kind: CaptureKind, command: dict[str, Any], limit_s: float) -> dict[str, Any]:
        if not self._switch.camera_on:
            raise ControllerError("CAMERA_MODE_OFF", MODE_OFF_MESSAGE)
        self._folder.make_sure_it_exists()
        self._take_the_camera(kind, limit_s)
        try:
            return self._capture_while_holding_the_camera(kind, command, limit_s)
        finally:
            self._give_back_the_camera()

    def _take_the_camera(self, kind: CaptureKind, limit_s: float) -> None:
        with self._turn:
            if kind == "look":
                self._refuse_a_look_while_the_camera_is_taken()
            else:
                self._wait_for_a_running_look(limit_s)
            if self._capturing is not None:
                raise ControllerError("CAMERA_BUSY", f"CC is already taking a {self._capturing}; one capture at a time.")
            self._capturing = kind

    def _refuse_a_look_while_the_camera_is_taken(self) -> None:
        if self._capturing is not None:
            raise CameraTakenInCc("CAMERA_BUSY", f"CC is already taking a {self._capturing}; the look is skipped.")
        if self._requests_waiting > 0:
            raise CameraTakenInCc("CAMERA_BUSY", "A capture on request is waiting for the camera; the look is skipped.")

    def _wait_for_a_running_look(self, limit_s: float) -> None:
        self._requests_waiting += 1
        try:
            self._turn.wait_for(self._no_look_running, timeout=limit_s)
        finally:
            self._requests_waiting -= 1

    def _no_look_running(self) -> bool:
        return self._capturing != "look"

    def _give_back_the_camera(self) -> None:
        with self._turn:
            self._capturing = None
            self._turn.notify_all()

    def _capture_while_holding_the_camera(self, kind: CaptureKind, command: dict[str, Any], limit_s: float) -> dict[str, Any]:
        with self._gate:
            if not self._switch.camera_on:
                raise ControllerError("CAMERA_MODE_OFF", MODE_OFF_MESSAGE)
            try:
                request = self._worker.submit(command)
            except ControllerError as error:
                self._note_error(kind, error)
                raise
        began = time.monotonic()
        try:
            result = self._worker.wait(request, limit_s)
        except ControllerError as error:
            self._note_error(kind, error)
            raise
        self._note_capture(kind, result, time.monotonic() - began)
        return result

    def _note_capture(self, kind: CaptureKind, result: dict[str, Any], took_s: float) -> None:
        with self._turn:
            self._last_capture = {
                "kind": kind,
                "at": _now(),
                "capture_s": result.get("capture_s"),
                "took_s": round(took_s, 2),
                "path": result.get("path"),
            }

    def _note_error(self, kind: CaptureKind, error: ControllerError) -> None:
        with self._turn:
            self._last_error = {"kind": kind, "at": _now(), "code": error.code, "message": error.message}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")
