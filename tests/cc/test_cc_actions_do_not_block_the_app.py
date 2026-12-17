from __future__ import annotations

import threading
import time
from collections.abc import Callable
from typing import Any

import pytest
from fastapi.testclient import TestClient

from computer_controller.modules.cc.camera import Camera
from computer_controller.modules.cc.hotkey import CameraKey
from .fake_camera_worker import FakeBehaviour
from .fake_key import FakeKey
from .wait import post_in_background, wait_until

ROOT_HEALTH_URL = "http://127.0.0.1:8890/health"
SLOW_CAPTURE_LIMIT_S = 5.0
CC_THREAD_NAME_PREFIX = "cc-actions"
HELD_CAPTURE = FakeBehaviour(hold=True)
SNAPSHOT_SETTLE_S = 0.2


def record_the_threads_of(monkeypatch: pytest.MonkeyPatch, owner: type, method_names: tuple[str, ...]) -> dict[str, list[str]]:
    thread_names: dict[str, list[str]] = {}
    for method_name in method_names:
        original = getattr(owner, method_name)
        recording = _recording(original, method_name, thread_names)
        monkeypatch.setattr(owner, method_name, recording)
    return thread_names


def _recording(original: Callable[..., Any], method_name: str, thread_names: dict[str, list[str]]) -> Callable[..., Any]:
    def record_then_call(self: object, *args: Any, **kwargs: Any) -> Any:
        thread_names.setdefault(method_name, []).append(threading.current_thread().name)
        return original(self, *args, **kwargs)

    return record_then_call


def test_camera_calls_run_on_cc_actions_threads(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    thread_names = record_the_threads_of(monkeypatch, Camera, ("set_mode", "snapshot", "clip"))

    client.post("/start")
    client.post("/snapshot")
    client.post("/clip", json={"seconds": 1, "frames": 1})
    client.post("/toggle", json={"on": False})

    recorded = [name for names in thread_names.values() for name in names]
    assert sorted(thread_names) == ["clip", "set_mode", "snapshot"]
    assert all(name.startswith(CC_THREAD_NAME_PREFIX) for name in recorded)


@pytest.mark.parametrize("key", [FakeKey(light_on=False)], indirect=True)
def test_the_camera_key_light_is_set_on_a_cc_actions_thread(client: TestClient, key: FakeKey, monkeypatch: pytest.MonkeyPatch) -> None:
    thread_names = record_the_threads_of(monkeypatch, CameraKey, ("show_on_light",))

    client.post("/start")

    assert key.light_on is True
    assert all(name.startswith(CC_THREAD_NAME_PREFIX) for name in thread_names["show_on_light"])


@pytest.mark.parametrize("launcher", [HELD_CAPTURE], indirect=True)
def test_root_health_answers_while_a_slow_capture_runs(client: TestClient, started: dict, launcher) -> None:
    capture_thread, capture_reply = post_in_background(client, "/snapshot")
    assert launcher.current.capture_started.wait(SLOW_CAPTURE_LIMIT_S)

    health_reply = client.get(ROOT_HEALTH_URL)
    capture_still_running = capture_thread.is_alive()
    launcher.current.release()
    capture_thread.join(SLOW_CAPTURE_LIMIT_S)

    assert health_reply.status_code == 200
    assert capture_still_running
    assert capture_reply["ok"] is True


@pytest.mark.parametrize("launcher", [HELD_CAPTURE], indirect=True)
def test_switching_camera_mode_off_stops_a_running_clip_without_waiting_for_it(client: TestClient, started: dict, launcher) -> None:
    clip_thread, clip_reply = post_in_background(client, "/clip", {"seconds": 1, "frames": 1})
    assert launcher.current.capture_started.wait(SLOW_CAPTURE_LIMIT_S)

    off_reply = client.post("/toggle", json={"on": False}).json()
    clip_thread.join(SLOW_CAPTURE_LIMIT_S)

    assert off_reply == {"ok": True, "toggle_on": False}
    assert clip_reply["error"]["code"] == "CAMERA_MODE_OFF"


@pytest.mark.parametrize("launcher", [HELD_CAPTURE], indirect=True)
def test_switching_camera_mode_off_answers_while_a_look_poll_and_a_waiting_snapshot_hold_cc_threads(
    client: TestClient, started: dict, launcher
) -> None:
    client.post("/looks", json={"interval_s": 30})
    assert launcher.current.capture_started.wait(SLOW_CAPTURE_LIMIT_S)
    poll_reply: dict = {}

    def poll_the_next_look() -> None:
        poll_reply.update(client.get("/looks/next", params={"after": 1, "timeout_s": 10}).json())

    poll_thread = threading.Thread(target=poll_the_next_look, daemon=True)
    poll_thread.start()
    snapshot_thread, snapshot_reply = post_in_background(client, "/snapshot")
    assert wait_until(lambda: client.get("/status").json()["looks"]["collecting"] is True)
    time.sleep(SNAPSHOT_SETTLE_S)

    off_reply = client.post("/toggle", json={"on": False}).json()
    snapshot_thread.join(SLOW_CAPTURE_LIMIT_S)
    poll_thread.join(SLOW_CAPTURE_LIMIT_S)

    assert off_reply == {"ok": True, "toggle_on": False}
    assert snapshot_reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert not poll_thread.is_alive()
