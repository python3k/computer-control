from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from .conftest import create_app
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.image_folder import ImageFolder
from .conftest import TEST_PID, client_for
from .fake_camera_worker import FakeWorkerLauncher


def test_start_switches_camera_mode_on(client: TestClient) -> None:
    reply = client.post("/start").json()
    status = client.get("/status").json()

    assert reply == {"ok": True, "toggle_on": True}
    assert status["toggle_on"] is True
    assert status["enabled_by_caller"] is True
    assert status["off_reason"] is None


def test_toggle_switches_camera_mode_off_and_on(client: TestClient, started: dict) -> None:
    off = client.post("/toggle", json={"on": False}).json()
    off_status = client.get("/status").json()
    on = client.post("/toggle", json={"on": True}).json()

    assert off == {"ok": True, "toggle_on": False}
    assert off_status["off_reason"] == "toggle"
    assert off_status["enabled_by_caller"] is False
    assert on == {"ok": True, "toggle_on": True}


def test_toggle_refuses_a_value_that_is_not_a_boolean(client: TestClient) -> None:
    response = client.post("/toggle", json={"on": "yes"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_snapshot_is_refused_while_camera_mode_is_off(client: TestClient, launcher) -> None:
    reply = client.post("/snapshot").json()

    assert reply["ok"] is False
    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert launcher.current.captures == []


def test_clip_is_refused_while_camera_mode_is_off(client: TestClient, launcher) -> None:
    reply = client.post("/clip", json={"seconds": 2}).json()

    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert launcher.current.captures == []


def test_snapshot_is_refused_after_a_toggle_off(client: TestClient, started: dict, launcher) -> None:
    client.post("/toggle", json={"on": False})

    reply = client.post("/snapshot").json()

    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert launcher.current.captures == []


def test_a_restart_comes_back_with_camera_mode_off(settings, tmp_path: Path) -> None:
    first_launcher = FakeWorkerLauncher()
    first_folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    first_app = create_app(settings, worker=CameraWorker(settings, launch=first_launcher), folder=first_folder)
    with client_for(first_app) as first_client:
        first_client.post("/start")

    second_launcher = FakeWorkerLauncher()
    second_folder = ImageFolder(settings.image_root, pid=TEST_PID + 1, process_alive=lambda pid: False)
    second_app = create_app(settings, worker=CameraWorker(settings, launch=second_launcher), folder=second_folder)
    with client_for(second_app) as second_client:
        status = second_client.get("/status").json()
        reply = second_client.post("/snapshot").json()

    assert status["toggle_on"] is False
    assert status["off_reason"] == "start_up"
    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
