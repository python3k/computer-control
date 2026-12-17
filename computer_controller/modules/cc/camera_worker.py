from __future__ import annotations

import json
import logging
import subprocess
import threading
import time
from dataclasses import dataclass, field
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Callable, Protocol

from .config import ControllerSettings
from .errors import ControllerError

logger = logging.getLogger(__name__)

WORKER_SCRIPT = Path(__file__).resolve().parent / "camera_worker.ps1"
FAILING_AFTER_QUICK_EXITS = 3
MAX_BACKOFF_EXPONENT = 30
KILLED_WORKER_EXIT_WAIT_S = 2.0


class WorkerProcess(Protocol):
    def send(self, line: str) -> None: ...

    def read_line(self) -> str | None: ...

    def is_alive(self) -> bool: ...

    def kill(self) -> None: ...


class PipedWorkerProcess:
    def __init__(self, command: list[str]) -> None:
        self._process = subprocess.Popen(
            command,
            stdin=subprocess.PIPE,
            stdout=subprocess.PIPE,
            text=True,
            encoding="utf-8",
            errors="replace",
            bufsize=1,
            creationflags=subprocess.CREATE_NO_WINDOW,
        )

    def send(self, line: str) -> None:
        self._process.stdin.write(line + "\n")
        self._process.stdin.flush()

    def read_line(self) -> str | None:
        line = self._process.stdout.readline()
        if line == "":
            return None
        return line.rstrip("\r\n")

    def is_alive(self) -> bool:
        return self._process.poll() is None

    def kill(self) -> None:
        self._process.kill()
        try:
            self._process.wait(KILLED_WORKER_EXIT_WAIT_S)
        except subprocess.TimeoutExpired:
            logger.warning("The killed camera worker had not exited after %.0f s", KILLED_WORKER_EXIT_WAIT_S)


def powershell_worker_command(device_name: str) -> list[str]:
    return [
        "powershell",
        "-NoProfile",
        "-NonInteractive",
        "-ExecutionPolicy",
        "Bypass",
        "-File",
        str(WORKER_SCRIPT),
        "-DeviceName",
        device_name,
    ]


@dataclass(slots=True)
class _Request:
    request_id: str
    ended: threading.Event = field(default_factory=threading.Event)
    result: dict[str, Any] | None = None
    error: ControllerError | None = None

    def succeed(self, result: dict[str, Any]) -> None:
        self.result = result
        self.ended.set()

    def fail(self, error: ControllerError) -> None:
        self.error = error
        self.ended.set()


class CameraWorker:
    """Owns the one long-running camera worker process and the requests sent to it.

    A reader thread turns the worker's JSON event lines into request results and starts a new worker, with a growing
    delay, when the current one exits. A request not answered within its limit gets the worker killed: the only
    watchdog that also covers a hang inside a synchronous WinRT or GDI call.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        launch: Callable[[], WorkerProcess] | None = None,
        sleep: Callable[[float], None] = time.sleep,
    ) -> None:
        self._settings = settings
        self._launch = launch or self._launch_powershell_worker
        self._sleep = sleep
        self._lock = threading.Lock()
        self._send_lock = threading.Lock()
        self._pending: dict[str, _Request] = {}
        self._next_number = 0
        self._process: WorkerProcess | None = None
        self._launched_at = 0.0
        self._reader: threading.Thread | None = None
        self._shutting_down = False
        self._quick_exits = 0
        self._backoff_steps = 0
        self._last_exit_at: str | None = None
        self._camera_present: bool | None = None
        self._cameras_seen: list[str] | None = None
        self.restarts = 0

    def _launch_powershell_worker(self) -> WorkerProcess:
        command = powershell_worker_command(self._settings.device_name)
        return PipedWorkerProcess(command)

    def start(self) -> None:
        self._process = self._launch()
        self._launched_at = time.monotonic()
        self._reader = threading.Thread(target=self._read_events, name="camera-worker-reader", daemon=True)
        self._reader.start()
        self._send_probe()

    def shutdown(self) -> None:
        self._shutting_down = True
        process = self._process
        if process is not None:
            process.kill()

    @property
    def worker_alive(self) -> bool:
        process = self._process
        return process is not None and process.is_alive()

    @property
    def camera_present(self) -> bool | None:
        with self._lock:
            return self._camera_present

    def worker_status(self) -> dict[str, Any]:
        return {
            "alive": self.worker_alive,
            "restarts": self.restarts,
            "last_exit_at": self._last_exit_at,
            "failing": self._failing(),
            "cameras_seen": self._cameras_seen,
        }

    def submit(self, command: dict[str, Any]) -> _Request:
        process = self._require_worker()
        request = self._register()
        line = json.dumps({**command, "id": request.request_id})
        with self._send_lock:
            try:
                process.send(line)
            except OSError as exc:
                self._forget(request)
                raise ControllerError("ENGINE_NOT_READY", f"The camera worker did not accept the command ({exc}); it is being restarted.") from exc
        return request

    def wait(self, request: _Request, limit_s: float) -> dict[str, Any]:
        if not request.ended.wait(limit_s):
            timeout = ControllerError("TIMEOUT", f"The camera worker did not answer within {limit_s:.0f} s; it was killed and is being restarted.")
            if self._end_pending(request, timeout):
                logger.warning("Camera request %s took longer than %.1f s; killing the camera worker", request.request_id, limit_s)
                self._kill_current()
        if request.error is not None:
            raise request.error
        if request.result is None:
            raise ControllerError("CONTROLLER_INTERNAL_ERROR", "The camera request ended with neither a result nor an error.")
        return request.result

    def abort_pending(self, error: ControllerError) -> bool:
        with self._lock:
            waiting = list(self._pending.values())
            self._pending.clear()
        if not waiting:
            return False
        for request in waiting:
            request.fail(error)
        logger.info("Killing the camera worker to stop %d running capture(s): %s", len(waiting), error.message)
        self._kill_current()
        return True

    def _send_probe(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            with self._send_lock:
                process.send(json.dumps({"command": "probe", "id": "probe"}))
        except OSError:
            logger.warning("The camera worker did not accept the probe")

    def _require_worker(self) -> WorkerProcess:
        process = self._process
        if process is None or not process.is_alive():
            raise ControllerError("ENGINE_NOT_READY", "The camera worker is not running; it is being restarted.")
        return process

    def _register(self) -> _Request:
        with self._lock:
            self._next_number += 1
            request = _Request(request_id=f"c{self._next_number}")
            self._pending[request.request_id] = request
        return request

    def _forget(self, request: _Request) -> None:
        with self._lock:
            self._pending.pop(request.request_id, None)

    def _end_pending(self, request: _Request, error: ControllerError) -> bool:
        with self._lock:
            removed = self._pending.pop(request.request_id, None)
        if removed is None:
            return False
        request.fail(error)
        return True

    def _kill_current(self) -> None:
        process = self._process
        if process is None:
            return
        try:
            process.kill()
        except OSError:
            logger.exception("Camera worker could not be killed")

    def _failing(self) -> bool:
        if self._quick_exits < FAILING_AFTER_QUICK_EXITS:
            return False
        up_for_s = time.monotonic() - self._launched_at
        return not (self.worker_alive and up_for_s >= self._settings.worker_stable_after_s)

    def _read_events(self) -> None:
        while not self._shutting_down:
            try:
                self._read_one_event()
            except Exception:
                logger.exception("Camera worker event could not be handled")

    def _read_one_event(self) -> None:
        process = self._process
        line = process.read_line()
        if line is None:
            self._handle_worker_exit()
            return
        self._dispatch(line)

    def _handle_worker_exit(self) -> None:
        with self._lock:
            orphaned = list(self._pending.values())
            self._pending.clear()
        exited = ControllerError("ENGINE_NOT_READY", "The camera worker exited during the capture; it is being restarted.")
        for request in orphaned:
            request.fail(exited)
        self._last_exit_at = datetime.now(timezone.utc).isoformat(timespec="seconds")
        up_for_s = time.monotonic() - self._launched_at
        if up_for_s >= self._settings.worker_stable_after_s:
            self._quick_exits = 0
            self._backoff_steps = 0
        else:
            self._quick_exits += 1
        while not self._shutting_down:
            delay_s = self._next_restart_delay_s()
            logger.warning("Camera worker exited; restarting in %.1f s", delay_s)
            self._sleep(delay_s)
            if self._shutting_down:
                return
            try:
                process = self._launch()
            except Exception:
                logger.exception("Camera worker could not be started")
                self._quick_exits += 1
                continue
            self._process = process
            if self._shutting_down:
                process.kill()
                return
            self._launched_at = time.monotonic()
            self.restarts += 1
            self._send_probe()
            return

    def _next_restart_delay_s(self) -> float:
        exponent = min(self._backoff_steps, MAX_BACKOFF_EXPONENT)
        growing_delay_s = self._settings.worker_restart_delay_s * 2**exponent
        self._backoff_steps = exponent + 1
        return min(growing_delay_s, self._settings.worker_restart_max_delay_s)

    def _dispatch(self, line: str) -> None:
        try:
            event = json.loads(line)
        except json.JSONDecodeError:
            logger.warning("Camera worker sent a line that is not JSON: %r", line)
            return
        if not isinstance(event, dict):
            logger.warning("Camera worker sent JSON that is not an event object: %r", line)
            return
        name = event.get("event")
        if name == "ready":
            logger.info("Camera worker ready")
            return
        if name == "error":
            logger.warning("Camera worker error: %s", event.get("message"))
            return
        if name == "probed":
            self._note_probe(event)
            return
        if name not in ("done", "failed"):
            return
        with self._lock:
            request = self._pending.pop(event.get("id"), None)
        if request is None:
            return
        if name == "done":
            self._note_presence(True)
            request.succeed(event.get("result") or {})
            return
        error = _error_from(event)
        if error.code == "CAMERA_NOT_PRESENT":
            self._note_presence(False)
        request.fail(error)

    def _note_probe(self, event: dict[str, Any]) -> None:
        names = event.get("names")
        self._cameras_seen = [str(name) for name in names] if isinstance(names, list) else None
        self._note_presence(bool(event.get("present")))

    def _note_presence(self, present: bool) -> None:
        with self._lock:
            self._camera_present = present


def _error_from(event: dict[str, Any]) -> ControllerError:
    code = str(event.get("code") or "CAPTURE_FAILED")
    message = str(event.get("message") or "The capture failed.")
    hresult = event.get("hresult")
    details = {"hresult": hresult} if hresult else None
    return ControllerError(code, message, details)
