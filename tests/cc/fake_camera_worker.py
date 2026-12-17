from __future__ import annotations

import json
import queue
import threading
from dataclasses import dataclass, field
from pathlib import Path
from typing import Literal

Outcome = Literal["ok", "fail", "hang", "die"]

HOLD_LIMIT_S = 5.0
FAKE_JPEG = b"\xff\xd8\xff\xe0fake-jpeg\xff\xd9"
FAKE_MP4 = b"\x00\x00\x00\x18ftypmp42fake-mp4"


@dataclass(slots=True, frozen=True)
class FakeBehaviour:
    outcome: Outcome = "ok"
    fail_code: str = "CAPTURE_FAILED"
    fail_hresult: str = ""
    hold: bool = False
    camera_present: bool = True
    dark: bool = False


class FakeCameraProcess:
    """Opens no camera: answers the camera worker's JSON line protocol with scripted events and writes small fake
    files into the folder each capture names.

    With hold set, a capture waits until `release` is called (or it is killed) before it answers, so a test can act
    while it runs. `hang` never answers; `die` exits during the capture.
    """

    def __init__(self, behaviour: FakeBehaviour, exits_at_start: bool = False) -> None:
        self.behaviour = behaviour
        self._lines: queue.Queue[str | None] = queue.Queue()
        self._alive = True
        self._release = threading.Event()
        self._killed = threading.Event()
        self.capture_started = threading.Event()
        self.commands: list[dict] = []
        self._emit({"event": "ready", "id": None})
        if exits_at_start:
            self.die()

    def send(self, line: str) -> None:
        if not self._alive:
            raise BrokenPipeError("fake camera worker is dead")
        command = json.loads(line)
        self.commands.append(command)
        name = command["command"]
        if name == "probe":
            names = ["Integrated Webcam"] if self.behaviour.camera_present else []
            self._emit({"event": "probed", "id": command["id"], "present": self.behaviour.camera_present, "names": names})
            return
        if name == "ping":
            self._emit({"event": "pong", "id": command["id"]})
            return
        thread = threading.Thread(target=self._capture, args=(command,), daemon=True)
        thread.start()

    @property
    def captures(self) -> list[dict]:
        return [command for command in self.commands if command["command"] in ("snapshot", "clip")]

    def read_line(self) -> str | None:
        return self._lines.get()

    def is_alive(self) -> bool:
        return self._alive

    def kill(self) -> None:
        self._killed.set()
        self.die()

    @property
    def killed(self) -> bool:
        return self._killed.is_set()

    def die(self) -> None:
        if not self._alive:
            return
        self._alive = False
        self._lines.put(None)

    def release(self) -> None:
        self._release.set()

    def _capture(self, command: dict) -> None:
        self.capture_started.set()
        behaviour = self.behaviour
        if behaviour.hold:
            self._release.wait(HOLD_LIMIT_S)
        if not self._alive:
            return
        if behaviour.outcome == "hang":
            return
        if behaviour.outcome == "die":
            self.die()
            return
        if behaviour.outcome == "fail":
            event = {"event": "failed", "id": command["id"], "code": behaviour.fail_code, "message": f"fake {behaviour.fail_code}", "hresult": behaviour.fail_hresult}
            self._emit(event)
            return
        result = self._snapshot(command) if command["command"] == "snapshot" else self._clip(command)
        self._emit({"event": "done", "id": command["id"], "result": result})

    def _snapshot(self, command: dict) -> dict:
        path = Path(command["out_dir"]) / f"cc_snapshot_{command['id']}.jpg"
        path.write_bytes(FAKE_JPEG)
        edge = command["max_edge_px"]
        return {"path": str(path), "width": edge, "height": edge * 9 // 16, "capture_s": 0.7, "dark": self.behaviour.dark, "mean_brightness": 5.0 if self.behaviour.dark else 120.0}

    def _clip(self, command: dict) -> dict:
        out_dir = Path(command["out_dir"])
        video = out_dir / f"cc_clip_{command['id']}.mp4"
        video.write_bytes(FAKE_MP4)
        seconds = command["seconds"]
        count = command["frames"]
        frames = []
        for index in range(count):
            frame_path = out_dir / f"cc_clip_{command['id']}_frame{index + 1:02d}.jpg"
            frame_path.write_bytes(FAKE_JPEG)
            at_s = round(seconds * (index + 0.5) / count, 2)
            frames.append({"path": str(frame_path), "at_s": at_s, "width": 1280, "height": 720, "dark": False})
        return {"path": str(video), "seconds": float(seconds), "capture_s": seconds + 1.0, "frames": frames}

    def _emit(self, event: dict) -> None:
        if self._alive:
            self._lines.put(json.dumps(event))


@dataclass(slots=True)
class FakeWorkerLauncher:
    behaviour: FakeBehaviour = field(default_factory=FakeBehaviour)
    launch_fails_on: frozenset[int] = frozenset()
    attempts: int = 0
    launched: list[FakeCameraProcess] = field(default_factory=list)
    launched_event: threading.Condition = field(default_factory=threading.Condition)

    def __call__(self) -> FakeCameraProcess:
        self.attempts += 1
        if self.attempts in self.launch_fails_on:
            raise RuntimeError(f"fake launch {self.attempts} fails")
        process = FakeCameraProcess(self.behaviour)
        with self.launched_event:
            self.launched.append(process)
            self.launched_event.notify_all()
        return process

    @property
    def current(self) -> FakeCameraProcess:
        return self.launched[-1]

    def wait_for_launch_count(self, count: int, timeout_s: float = 5.0) -> bool:
        with self.launched_event:
            return self.launched_event.wait_for(lambda: len(self.launched) >= count, timeout_s)
