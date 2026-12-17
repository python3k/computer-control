from __future__ import annotations

import logging
import threading
from typing import Any

from .camera import Camera
from .camera_switch import CameraSwitch, OffReason
from .config import ControllerSettings
from .errors import CameraTakenInCc, ControllerError
from .look_loop import LookClock, LookRun, LookSettings

logger = logging.getLogger(__name__)

MODE_OFF_MESSAGE ="Camera mode is off; switch it on with POST /start or POST /toggle {\"on\": true}, then start the looks."


class LookRuns:
    """Owns the timed looks: at most one run at a time across all callers, started on request while camera mode is on.

    The run before the current one is dropped once a new run starts; its newest image is handed to the new run, which
    deletes it at its first look.
    """

    def __init__(self, settings: ControllerSettings, camera: Camera, switch: CameraSwitch, clock: LookClock) -> None:
        self._settings = settings
        self._camera = camera
        self._switch = switch
        self._clock = clock
        self._lock = threading.Lock()
        self._current: LookRun | None = None
        self._last_number = 0

    def start(self, interval_s: float | None, max_looks: int | None, max_edge_px: int) -> dict[str, Any]:
        cap = self._settings.look_max_looks
        if max_looks is not None and max_looks > cap:
            message = (f"max_looks: {max_looks} is above CC's cap of {cap} looks per run (CC_LOOK_MAX_LOOKS); "
                       f"a request may lower the cap, not raise it.")
            raise ControllerError("INVALID_REQUEST", message, {"max_looks": max_looks, "cap": cap})
        if not self._switch.camera_on:
            raise ControllerError("CAMERA_MODE_OFF", MODE_OFF_MESSAGE)
        settings = LookSettings(
            interval_s=interval_s if interval_s is not None else self._settings.look_interval_s,
            max_looks=max_looks if max_looks is not None else cap,
            max_edge_px=max_edge_px,
            idle_s=self._settings.look_idle_s,
        )
        with self._lock:
            current = self._current
            if current is not None and current.running:
                message = f"Look run {current.number} is already running; one run at a time. Stop it with POST /looks/stop."
                raise ControllerError("CAMERA_BUSY", message, {"run": current.number})
            leftovers = [] if current is None else current.kept_paths()
            self._last_number += 1
            run = LookRun(self._last_number, settings, self._take_a_look, self._clock, leftovers=leftovers)
            self._current = run
        run.start()
        return {"run": run.number, "interval_s": settings.interval_s, "max_looks": settings.max_looks,
                "max_edge_px": settings.max_edge_px, "idle_s": settings.idle_s}

    def stop(self) -> dict[str, Any]:
        run = self._latest()
        if run is None:
            return {"stopped": False, "run": None}
        stopped = run.stop("stop")
        status = run.status()
        return {"stopped": stopped, "run": run.number, "looks": status["looks"]}

    def stop_for_camera_off(self, off_reason: OffReason) -> None:
        run = self._latest()
        if run is None:
            return
        message = f"Camera mode was switched off ({off_reason}); the looks stopped."
        run.stop("camera_off", message=message, off_reason=off_reason)

    def next_look(self, run_number: int | None, after: int, timeout_s: float) -> dict[str, Any]:
        run = self._latest()
        if run is None or (run_number is not None and run_number != run.number):
            asked = "no run" if run_number is None else f"run {run_number}"
            latest = "none has started" if run is None else f"the latest is run {run.number}"
            raise ControllerError("LOOK_RUN_NOT_FOUND", f"No look run to collect from ({asked}; {latest}).")
        return run.next_look(after, timeout_s)

    def status(self) -> dict[str, Any] | None:
        run = self._latest()
        if run is None:
            return None
        return run.status()

    def stop_for_shutdown(self) -> None:
        run = self._latest()
        if run is None:
            return
        run.stop("shutdown")

    def wait_for_the_run_to_end(self, timeout_s: float) -> None:
        run = self._latest()
        if run is None:
            return
        run.join(timeout_s)

    @property
    def latest(self) -> LookRun | None:
        return self._latest()

    def _latest(self) -> LookRun | None:
        with self._lock:
            return self._current

    def _take_a_look(self, max_edge_px: int) -> dict[str, Any]:
        try:
            result = self._camera.snapshot(max_edge_px, kind="look")
        except CameraTakenInCc as error:
            return {**error.to_payload(), "taken_in_cc": True}
        except ControllerError as error:
            return error.to_payload()
        except Exception as error:
            logger.exception("A timed look failed unexpectedly")
            unexpected = ControllerError("CONTROLLER_INTERNAL_ERROR", f"{type(error).__name__}: {error}")
            return unexpected.to_payload()
        return {"ok": True, **result}
