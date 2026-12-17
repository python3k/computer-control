from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from .conftest import create_app
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.image_folder import ImageFolder
from .conftest import TEST_PID, client_for
from .fake_camera_worker import FakeBehaviour, FakeWorkerLauncher
from .wait import post_in_background, wait_until

HELD = FakeBehaviour(hold=True)


@pytest.mark.parametrize("launcher", [HELD], indirect=True)
def test_a_second_capture_while_one_runs_answers_camera_busy(client: TestClient, started: dict, launcher) -> None:
    thread, first = post_in_background(client, "/snapshot")
    assert launcher.current.capture_started.wait(5)

    second = client.post("/clip", json={"seconds": 1}).json()
    status_while_busy = client.get("/status").json()
    launcher.current.release()
    thread.join(5)

    assert second["error"]["code"] == "CAMERA_BUSY"
    assert status_while_busy["busy"] is True
    assert status_while_busy["capturing"] == "snapshot"
    assert first["ok"] is True
    assert len(launcher.current.captures) == 1
    assert client.get("/status").json()["busy"] is False


@pytest.mark.parametrize("launcher", [FakeBehaviour(outcome="fail", fail_code="CAMERA_BUSY", fail_hresult="0xC00D3704")], indirect=True)
def test_camera_held_by_another_app_answers_camera_busy(client: TestClient, started: dict) -> None:
    reply = client.post("/snapshot").json()

    assert reply["error"]["code"] == "CAMERA_BUSY"
    assert client.get("/status").json()["last_error"]["code"] == "CAMERA_BUSY"


@pytest.mark.parametrize("settings", [{"snapshot_timeout_s": 0.2, "watchdog_margin_s": 0.1}], indirect=True)
@pytest.mark.parametrize("launcher", [FakeBehaviour(outcome="hang")], indirect=True)
def test_a_hung_capture_answers_timeout_and_the_worker_is_restarted(client: TestClient, started: dict, launcher) -> None:
    hung_worker = launcher.current

    reply = client.post("/snapshot").json()

    assert reply["error"]["code"] == "TIMEOUT"
    assert hung_worker.killed is True
    assert launcher.wait_for_launch_count(2)
    assert wait_until(lambda: client.get("/status").json()["camera_worker"]["restarts"] == 1)
    assert client.get("/status").json()["busy"] is False


@pytest.mark.parametrize("launcher", [HELD], indirect=True)
def test_worker_dying_during_a_capture_answers_engine_not_ready(client: TestClient, started: dict, launcher) -> None:
    first_worker = launcher.current
    thread, reply = post_in_background(client, "/snapshot")
    assert first_worker.capture_started.wait(5)

    first_worker.die()
    thread.join(5)

    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert launcher.wait_for_launch_count(2)


def test_a_restarted_worker_takes_the_next_snapshot(client: TestClient, started: dict, launcher) -> None:
    launcher.current.die()
    assert launcher.wait_for_launch_count(2)
    assert wait_until(lambda: client.get("/status").json()["camera_worker"]["alive"])

    reply = client.post("/snapshot").json()
    worker = client.get("/status").json()["camera_worker"]

    assert reply["ok"] is True
    assert worker["restarts"] == 1
    assert worker["last_exit_at"] is not None
    assert len(launcher.current.captures) == 1


def test_capture_while_the_worker_is_down_answers_engine_not_ready(settings) -> None:
    launcher = FakeWorkerLauncher(launch_fails_on=frozenset(range(2, 1000)))
    folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    worker = CameraWorker(settings, launch=launcher, sleep=lambda delay_s: None)
    app = create_app(settings, worker=worker, folder=folder)
    with client_for(app) as client:
        client.post("/start")
        launcher.current.die()
        assert wait_until(lambda: launcher.attempts >= 3)

        reply = client.post("/snapshot").json()

    assert reply["error"]["code"] == "ENGINE_NOT_READY"


@pytest.mark.parametrize("launcher", [HELD], indirect=True)
def test_switching_off_during_a_capture_stops_it(client: TestClient, started: dict, launcher) -> None:
    capturing_worker = launcher.current
    thread, reply = post_in_background(client, "/clip", {"seconds": 10})
    assert capturing_worker.capture_started.wait(5)

    client.post("/toggle", json={"on": False})
    thread.join(5)

    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert capturing_worker.killed is True
    assert launcher.wait_for_launch_count(2)
