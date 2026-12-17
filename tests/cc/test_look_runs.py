from __future__ import annotations

import dataclasses
import sys
import threading
import time
from pathlib import Path
from typing import Any

import pytest
from fastapi.testclient import TestClient

from .conftest import create_app
from computer_controller.modules.cc.camera import Camera
from computer_controller.modules.cc.camera_switch import CameraSwitch
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.config import ControllerSettings
from computer_controller.modules.cc.errors import ControllerError
from computer_controller.modules.cc.image_folder import ImageFolder
from computer_controller.modules.cc.look_loop import LookRun, LookSettings
from .conftest import client_for
from .fake_camera_worker import FakeBehaviour, FakeWorkerLauncher
from .fake_key import FakeKey
from .fake_look_clock import FakeLookClock
from .wait import post_in_background, wait_until

QUIET_S = 0.1


@pytest.fixture
def look_clock() -> FakeLookClock:
    return FakeLookClock()


def run_status(client: TestClient) -> dict | None:
    return client.get("/status").json()["looks"]


def wait_for_looks(client: TestClient, count: int) -> bool:
    return wait_until(lambda: run_status(client)["looks"] >= count)


def wait_for_stop(client: TestClient) -> bool:
    return wait_until(lambda: run_status(client)["state"] == "stopped")


def advance_and_wait_for_looks(client: TestClient, look_clock: FakeLookClock, seconds: float, count: int) -> None:
    look_clock.advance(seconds)
    assert wait_for_looks(client, count)


def get_in_background(client: TestClient, path: str) -> tuple[threading.Thread, dict]:
    reply: dict = {}

    def call() -> None:
        reply.update(client.get(path).json())

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread, reply


def newest_path(client: TestClient) -> Path:
    newest = run_status(client)["newest"]
    return Path(newest["path"])


def test_looks_start_only_while_camera_mode_is_on(client: TestClient, launcher: FakeWorkerLauncher) -> None:
    reply = client.post("/looks").json()

    assert reply["ok"] is False
    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert run_status(client) is None
    assert launcher.current.captures == []


def test_a_run_looks_at_once_then_every_five_seconds_at_640_pixels(client: TestClient, started: dict,
                                                                   look_clock: FakeLookClock,
                                                                   launcher: FakeWorkerLauncher) -> None:
    reply = client.post("/looks").json()
    assert wait_for_looks(client, 1)
    look_clock.advance(4.9)
    time.sleep(QUIET_S)
    looks_before_the_interval = run_status(client)["looks"]
    advance_and_wait_for_looks(client, look_clock, 0.1, 2)

    status = client.get("/status").json()

    assert reply == {"ok": True, "run": 1, "interval_s": 5.0, "max_looks": 60, "max_edge_px": 640, "idle_s": 60.0}
    assert looks_before_the_interval == 1
    assert [command["max_edge_px"] for command in launcher.current.captures] == [640, 640]
    assert status["last_capture"]["kind"] == "look"


def test_a_second_start_answers_busy_with_the_running_run(client: TestClient, started: dict) -> None:
    client.post("/looks")

    reply = client.post("/looks", json={"interval_s": 10}).json()

    assert reply["ok"] is False
    assert reply["error"]["code"] == "CAMERA_BUSY"
    assert reply["error"]["details"] == {"run": 1}
    assert run_status(client)["interval_s"] == 5.0


def test_a_new_run_can_start_once_the_last_one_stopped(client: TestClient, started: dict) -> None:
    client.post("/looks")
    client.post("/looks/stop")

    reply = client.post("/looks").json()

    assert reply["ok"] is True
    assert reply["run"] == 2


@pytest.mark.parametrize("settings", [{"look_interval_s": 7.0}], indirect=True)
def test_the_interval_setting_spaces_the_looks(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    look_clock.advance(5)
    time.sleep(QUIET_S)
    looks_at_five_seconds = run_status(client)["looks"]
    advance_and_wait_for_looks(client, look_clock, 2, 2)

    assert looks_at_five_seconds == 1
    assert run_status(client)["interval_s"] == 7.0


def test_a_start_request_can_set_its_own_interval(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    reply = client.post("/looks", json={"interval_s": 10}).json()
    assert wait_for_looks(client, 1)
    look_clock.advance(5)
    time.sleep(QUIET_S)
    looks_at_five_seconds = run_status(client)["looks"]
    advance_and_wait_for_looks(client, look_clock, 5, 2)

    assert reply["interval_s"] == 10.0
    assert looks_at_five_seconds == 1


@pytest.mark.parametrize("body", [{"interval_s": 4.9}, {"interval_s": 601}, {"max_looks": 0}, {"max_looks": 501},
                                  {"max_edge_px": 63}, {"camera": "x"}])
def test_start_requests_out_of_range_are_refused(client: TestClient, started: dict, body: dict) -> None:
    response = client.post("/looks", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_a_start_request_may_not_raise_the_cap_above_the_setting(client: TestClient, started: dict) -> None:
    response = client.post("/looks", json={"max_looks": 61})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "above CC's cap of 60" in response.json()["error"]["message"]
    assert run_status(client) is None


@pytest.mark.parametrize("settings", [{"look_max_looks": 2}], indirect=True)
def test_a_start_request_may_lower_the_cap(client: TestClient, started: dict) -> None:
    lowered = client.post("/looks", json={"max_looks": 1}).json()
    client.post("/looks/stop")
    at_the_setting = client.post("/looks", json={"max_looks": 2}).json()

    assert lowered["max_looks"] == 1
    assert at_the_setting["max_looks"] == 2


def test_an_interval_setting_under_five_seconds_is_refused(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("CC_LOOK_INTERVAL_S", "4")

    with pytest.raises(ValueError):
        ControllerSettings.from_env()


def test_the_cap_stops_the_run_after_its_last_look_is_handed_out(client: TestClient, started: dict,
                                                                 look_clock: FakeLookClock) -> None:
    client.post("/looks", json={"max_looks": 2})
    assert wait_for_looks(client, 1)
    look_clock.advance(5)
    assert wait_for_stop(client)

    last_look = client.get("/looks/next?run=1&after=1&timeout_s=1").json()
    stopped = client.get("/looks/next?run=1&after=2&timeout_s=1").json()

    assert last_look["outcome"] == "look"
    assert last_look["seq"] == 2
    assert stopped == {"ok": True, "outcome": "stopped", "run": 1, "reason": "cap", "looks": 2}


def test_switching_camera_mode_off_stops_the_run(client: TestClient, started: dict) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)

    client.post("/toggle", json={"on": False})
    assert wait_for_stop(client)
    stopped = client.get("/looks/next?run=1&after=1&timeout_s=1").json()

    assert stopped["outcome"] == "stopped"
    assert stopped["reason"] == "camera_off"
    assert stopped["off_reason"] == "toggle"
    assert "switched off" in stopped["message"]


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_camera_key_stops_the_run(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    assert wait_until(lambda: key.light_on is True)
    client.post("/looks")
    assert wait_for_looks(client, 1)

    key.tap()
    assert wait_for_stop(client)
    stopped = client.get("/looks/next?run=1&after=1&timeout_s=1").json()

    assert stopped["reason"] == "camera_off"
    assert stopped["off_reason"] == "key"


def test_a_run_nobody_collects_ends_after_sixty_seconds(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    look_clock.advance(59)
    time.sleep(QUIET_S)
    state_before = run_status(client)["state"]
    look_clock.advance(1)
    assert wait_for_stop(client)

    assert state_before == "running"
    assert run_status(client)["reason"] == "idle"


def test_each_collect_starts_the_sixty_seconds_again(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks", json={"interval_s": 600})
    assert wait_for_looks(client, 1)
    look_clock.advance(50)
    time.sleep(QUIET_S)
    answer = client.get("/looks/next?run=1&after=0&timeout_s=1").json()
    look_clock.advance(59)
    time.sleep(QUIET_S)
    state_before = run_status(client)["state"]
    look_clock.advance(1)
    assert wait_for_stop(client)

    assert answer["outcome"] == "look"
    assert state_before == "running"
    assert run_status(client)["reason"] == "idle"


@pytest.mark.parametrize("settings", [{"look_idle_s": 30.0}], indirect=True)
def test_a_caller_gone_after_its_last_collect_ends_the_run_the_idle_time_after_that_collect_started(
        client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks", json={"interval_s": 600})
    assert wait_for_looks(client, 1)
    poll, answer = get_in_background(client, "/looks/next?run=1&after=1000&timeout_s=20")
    assert wait_until(lambda: run_status(client)["collecting"] is True)
    look_clock.advance(20)
    poll.join(5)
    look_clock.advance(9)
    time.sleep(QUIET_S)
    state_before = run_status(client)["state"]
    look_clock.advance(1)
    assert wait_for_stop(client)

    assert answer["outcome"] == "timeout"
    assert state_before == "running"
    assert run_status(client)["reason"] == "idle"


@pytest.mark.parametrize("settings", [{"look_idle_s": 30.0}], indirect=True)
def test_a_collect_waiting_as_long_as_the_idle_time_is_refused(client: TestClient, started: dict) -> None:
    client.post("/looks")

    response = client.get("/looks/next?run=1&timeout_s=30")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert run_status(client)["collecting"] is False


def test_the_long_poll_answers_the_newest_look_and_how_many_were_skipped(client: TestClient, started: dict,
                                                                        look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    advance_and_wait_for_looks(client, look_clock, 5, 2)
    advance_and_wait_for_looks(client, look_clock, 5, 3)

    answer = client.get("/looks/next?run=1&after=0&timeout_s=1").json()

    assert answer["outcome"] == "look"
    assert answer["seq"] == 3
    assert answer["skipped"] == 2
    assert answer["looks"] == 3
    assert Path(answer["path"]).is_file()
    assert answer["asked_at"] <= answer["at"]
    assert answer["dark"] is False


def test_the_long_poll_waits_for_the_next_look(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    poll, answer = get_in_background(client, "/looks/next?run=1&after=1&timeout_s=30")
    assert wait_until(lambda: run_status(client)["collecting"] is True)
    look_clock.advance(5)
    poll.join(5)

    assert answer["outcome"] == "look"
    assert answer["seq"] == 2
    assert answer["skipped"] == 0


def test_the_long_poll_times_out_with_no_new_look(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks", json={"interval_s": 30})
    assert wait_for_looks(client, 1)
    poll, answer = get_in_background(client, "/looks/next?run=1&after=1&timeout_s=10")
    assert wait_until(lambda: run_status(client)["collecting"] is True)
    look_clock.advance(10)
    poll.join(5)

    assert answer == {"ok": True, "outcome": "timeout", "run": 1, "after": 1, "looks": 1}


def test_collecting_from_a_run_that_is_not_the_latest_is_refused(client: TestClient, started: dict) -> None:
    nothing_started = client.get("/looks/next?timeout_s=1").json()
    client.post("/looks")

    wrong_run = client.get("/looks/next?run=7&timeout_s=1").json()

    assert nothing_started["error"]["code"] == "LOOK_RUN_NOT_FOUND"
    assert wrong_run["error"]["code"] == "LOOK_RUN_NOT_FOUND"


@pytest.mark.parametrize("launcher", [FakeBehaviour(hold=True)], indirect=True)
def test_a_snapshot_on_request_during_a_look_waits_for_it_and_succeeds(client: TestClient, started: dict,
                                                                       launcher: FakeWorkerLauncher) -> None:
    client.post("/looks")
    assert launcher.current.capture_started.wait(5)
    thread, reply = post_in_background(client, "/snapshot")
    time.sleep(QUIET_S)
    capturing_while_waiting = client.get("/status").json()["capturing"]
    launcher.current.release()
    thread.join(5)

    assert capturing_while_waiting == "look"
    assert reply["ok"] is True
    assert Path(reply["path"]).is_file()
    assert wait_for_looks(client, 1)


@pytest.mark.parametrize("launcher", [FakeBehaviour(hold=True)], indirect=True)
def test_a_look_tick_during_a_snapshot_on_request_is_skipped(client: TestClient, started: dict,
                                                             launcher: FakeWorkerLauncher,
                                                             look_clock: FakeLookClock) -> None:
    thread, reply = post_in_background(client, "/snapshot")
    assert launcher.current.capture_started.wait(5)
    client.post("/looks")
    assert wait_until(lambda: run_status(client)["busy_ticks"] == 1)
    launcher.current.release()
    thread.join(5)
    advance_and_wait_for_looks(client, look_clock, 5, 1)

    assert reply["ok"] is True
    assert run_status(client)["looks"] == 1
    assert run_status(client)["state"] == "running"


class StepWorker:
    """Answers each capture only when the test releases it, so a test decides which capture ends when."""

    def __init__(self) -> None:
        self.releases: list[threading.Event] = []

    def submit(self, command: dict[str, Any]) -> threading.Event:
        release = threading.Event()
        self.releases.append(release)
        return release

    def wait(self, request: threading.Event, limit_s: float) -> dict[str, Any]:
        if not request.wait(limit_s):
            raise ControllerError("TIMEOUT", "step worker not released")
        return {"path": None, "capture_s": 0.1}

    def abort_pending(self, error: ControllerError) -> bool:
        return False


def test_a_snapshot_waiting_for_a_look_is_not_beaten_by_the_next_look(settings: ControllerSettings,
                                                                      folder: ImageFolder) -> None:
    quick = dataclasses.replace(settings, snapshot_timeout_s=0.5, watchdog_margin_s=0.5)
    worker = StepWorker()
    switch = CameraSwitch()
    switch.set_camera(True, "toggle")
    camera = Camera(quick, worker, switch, folder)
    second_look: dict[str, Any] = {}

    def two_looks_back_to_back() -> None:
        camera.snapshot(640, kind="look")
        try:
            second_look.update(camera.snapshot(640, kind="look"))
        except ControllerError as error:
            second_look.update(error.to_payload())

    looks = threading.Thread(target=two_looks_back_to_back, daemon=True)
    looks.start()
    assert wait_until(lambda: len(worker.releases) == 1)
    snapshot: dict[str, Any] = {}
    request = threading.Thread(target=lambda: snapshot.update(camera.snapshot(1280)), daemon=True)
    request.start()
    time.sleep(QUIET_S)
    switch_interval = sys.getswitchinterval()
    sys.setswitchinterval(1.0)
    try:
        worker.releases[0].set()
        assert wait_until(lambda: len(worker.releases) == 2)
    finally:
        sys.setswitchinterval(switch_interval)
    worker.releases[1].set()
    request.join(5)
    looks.join(5)

    assert snapshot == {"path": None, "capture_s": 0.1}
    assert second_look["error"]["code"] == "CAMERA_BUSY"


@pytest.mark.parametrize("launcher", [FakeBehaviour(outcome="fail", fail_code="CAMERA_BUSY")], indirect=True)
def test_three_busy_looks_in_a_row_stop_the_run(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_until(lambda: run_status(client)["busy_in_a_row"] == 1)
    look_clock.advance(5)
    assert wait_until(lambda: run_status(client)["busy_in_a_row"] == 2)
    look_clock.advance(5)
    assert wait_for_stop(client)

    stopped = client.get("/looks/next?run=1&after=0&timeout_s=1").json()

    assert stopped["reason"] == "camera_busy"
    assert stopped["busy_looks"] == 3
    assert stopped["error"]["code"] == "CAMERA_BUSY"
    assert run_status(client)["busy_ticks"] == 3


@pytest.mark.parametrize("launcher", [FakeBehaviour(outcome="fail")], indirect=True)
def test_three_failed_looks_in_a_row_stop_the_run(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_until(lambda: run_status(client)["failures_in_a_row"] == 1)
    look_clock.advance(5)
    assert wait_until(lambda: run_status(client)["failures_in_a_row"] == 2)
    look_clock.advance(5)
    assert wait_for_stop(client)

    stopped = client.get("/looks/next?run=1&after=0&timeout_s=1").json()

    assert stopped["reason"] == "failed"
    assert stopped["failures"] == 3
    assert stopped["error"]["code"] == "CAPTURE_FAILED"


def test_only_the_last_three_look_images_are_kept_while_the_run_goes_on(client: TestClient, started: dict,
                                                                        look_clock: FakeLookClock) -> None:
    client.post("/looks")
    paths: list[Path] = []
    assert wait_for_looks(client, 1)
    paths.append(newest_path(client))
    for count in (2, 3, 4):
        advance_and_wait_for_looks(client, look_clock, 5, count)
        paths.append(newest_path(client))

    assert [path.is_file() for path in paths] == [False, True, True, True]


def test_a_stopped_run_keeps_only_its_newest_image_until_the_next_run_looks(client: TestClient, started: dict,
                                                                             look_clock: FakeLookClock) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    first = newest_path(client)
    advance_and_wait_for_looks(client, look_clock, 5, 2)
    newest = newest_path(client)
    stop_reply = client.post("/looks/stop").json()
    kept_after_the_stop = [first.is_file(), newest.is_file()]
    client.post("/looks")
    assert wait_for_looks(client, 1)

    assert stop_reply == {"ok": True, "stopped": True, "run": 1, "looks": 2}
    assert kept_after_the_stop == [False, True]
    assert newest.is_file() is False
    assert newest_path(client).is_file() is True


def test_stopping_with_no_run_running_is_safe(client: TestClient, started: dict) -> None:
    nothing = client.post("/looks/stop").json()
    client.post("/looks")
    first = client.post("/looks/stop").json()
    second = client.post("/looks/stop").json()

    assert nothing == {"ok": True, "stopped": False, "run": None}
    assert first["stopped"] is True
    assert second["stopped"] is False
    assert run_status(client)["reason"] == "stop"


def test_status_shows_the_run(client: TestClient, started: dict, look_clock: FakeLookClock) -> None:
    client.post("/looks", json={"max_looks": 10, "max_edge_px": 320})
    assert wait_for_looks(client, 1)

    looks = run_status(client)

    assert looks["run"] == 1
    assert looks["state"] == "running"
    assert looks["reason"] is None
    assert looks["interval_s"] == 5.0
    assert looks["max_looks"] == 10
    assert looks["max_edge_px"] == 320
    assert looks["looks"] == 1
    assert looks["busy_ticks"] == 0
    assert looks["failures_in_a_row"] == 0
    assert looks["collecting"] is False
    assert looks["started_at"]
    assert looks["stopped_at"] is None
    assert looks["newest"]["seq"] == 1
    assert Path(looks["newest"]["path"]).is_file()


def test_stopping_cc_stops_a_running_run_and_ends_its_thread(settings: ControllerSettings, worker: CameraWorker,
                                                              folder: ImageFolder, look_clock: FakeLookClock) -> None:
    app = create_app(settings, worker=worker, folder=folder, look_clock=look_clock)
    with client_for(app) as client:
        client.post("/start")
        client.post("/looks")
        assert wait_for_looks(client, 1)
        run = app.state.looks.latest

    assert run.status()["reason"] == "shutdown"
    assert run.thread_ended is True


def test_switching_camera_mode_off_deletes_the_newest_look_too(client: TestClient, started: dict) -> None:
    client.post("/looks")
    assert wait_for_looks(client, 1)
    newest = newest_path(client)

    client.post("/toggle", json={"on": False})

    assert newest.is_file() is False


def make_run(replies: list[dict[str, Any]], clock: FakeLookClock, starts: list[float],
             slow_first_s: float = 0.0, max_looks: int = 3) -> LookRun:
    settings = LookSettings(interval_s=5.0, max_looks=max_looks, max_edge_px=640, idle_s=1000.0)

    def take(max_edge_px: int) -> dict[str, Any]:
        starts.append(clock.now())
        if len(starts) == 1:
            clock.advance(slow_first_s)
        return replies.pop(0)

    def clock_time() -> str:
        return f"t{clock.now():g}"

    return LookRun(1, settings, take, clock, delete_file=lambda path: None, now_iso=clock_time)


def test_a_slow_look_starts_the_next_one_at_once_without_catching_up() -> None:
    clock = FakeLookClock()
    starts: list[float] = []
    good = {"ok": True, "path": "look.jpg", "dark": False}
    run = make_run([good, good, good], clock, starts, slow_first_s=12.0)
    run.start()
    assert wait_until(lambda: run.status()["looks"] == 2)
    clock.advance(5)
    run.join(5)

    assert starts == [0.0, 12.0, 17.0]
    assert run.status()["reason"] == "cap"


def test_a_good_look_between_failures_resets_the_failure_count() -> None:
    clock = FakeLookClock()
    starts: list[float] = []
    failure = {"ok": False, "error": {"code": "CAPTURE_FAILED", "message": "fake"}}
    good = {"ok": True, "path": "look.jpg", "dark": False}
    run = make_run([failure, failure, good, failure, failure, good], clock, starts, max_looks=2)
    run.start()
    for count in range(1, 6):
        assert wait_until(lambda: len(starts) == count)
        clock.advance(5)
    run.join(5)

    assert run.status()["reason"] == "cap"
    assert run.status()["looks"] == 2


def test_a_look_carries_when_it_was_asked_and_when_it_came_back() -> None:
    clock = FakeLookClock()
    starts: list[float] = []
    good = {"ok": True, "path": "look.jpg", "dark": False}
    run = make_run([good], clock, starts, slow_first_s=2.0, max_looks=1)
    run.start()
    run.join(5)

    newest = run.status()["newest"]

    assert newest["asked_at"] == "t0"
    assert newest["at"] == "t2"
    assert newest["took_s"] == 2.0


def test_a_good_look_between_busy_looks_resets_the_busy_count() -> None:
    clock = FakeLookClock()
    starts: list[float] = []
    busy = {"ok": False, "error": {"code": "CAMERA_BUSY", "message": "fake"}}
    good = {"ok": True, "path": "look.jpg", "dark": False}
    run = make_run([busy, busy, good, busy, busy, good], clock, starts, max_looks=2)
    run.start()
    for count in range(1, 6):
        assert wait_until(lambda: len(starts) == count)
        clock.advance(5)
    run.join(5)

    assert run.status()["reason"] == "cap"
    assert run.status()["busy_ticks"] == 4


def test_looks_skipped_for_a_capture_inside_cc_never_stop_the_run() -> None:
    clock = FakeLookClock()
    starts: list[float] = []
    taken_in_cc = {"ok": False, "error": {"code": "CAMERA_BUSY", "message": "fake"}, "taken_in_cc": True}
    good = {"ok": True, "path": "look.jpg", "dark": False}
    run = make_run([taken_in_cc, taken_in_cc, taken_in_cc, taken_in_cc, good], clock, starts, max_looks=1)
    run.start()
    for count in range(1, 5):
        assert wait_until(lambda: len(starts) == count)
        clock.advance(5)
    run.join(5)

    assert run.status()["reason"] == "cap"
    assert run.status()["busy_ticks"] == 4
    assert run.status()["busy_in_a_row"] == 0
