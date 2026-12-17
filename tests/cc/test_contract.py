from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from computer_controller.modules.cc.config import ControllerSettings

from .conftest import CC_BASE_URL, create_app

STATUS_KEYS = {
    "ok", "service", "toggle_on", "enabled_by_caller", "off_reason", "camera_present", "device_name", "busy",
    "capturing", "last_capture", "last_error", "watch_mode", "looks", "camera_key", "image_folder", "camera_worker",
}


def test_health_answers_the_original_service_name(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "camera-control"}


def test_health_needs_no_json_content_type_and_no_local_host(settings: ControllerSettings) -> None:
    with TestClient(create_app(settings), base_url=CC_BASE_URL) as bare_client:
        response = bare_client.get("/health", headers={"Host": "evil.example"})

    assert response.json() == {"status": "ok", "service": "camera-control"}


def test_status_has_every_field_the_skill_reads_and_camera_mode_is_off(client: TestClient) -> None:
    status = client.get("/status").json()

    assert STATUS_KEYS <= set(status)
    assert status["toggle_on"] is False
    assert status["off_reason"] == "start_up"
    assert status["watch_mode"] == "off"
    assert set(status["camera_worker"]) == {"alive", "restarts", "last_exit_at", "failing", "cameras_seen"}


def test_start_and_toggle_answer_ok_and_the_mode(client: TestClient) -> None:
    started = client.post("/start")
    switched_off = client.post("/toggle", json={"on": False})

    assert (started.status_code, started.json()) == (200, {"ok": True, "toggle_on": True})
    assert (switched_off.status_code, switched_off.json()) == (200, {"ok": True, "toggle_on": False})


def test_a_capture_while_off_answers_camera_mode_off_with_status_200(client: TestClient) -> None:
    response = client.post("/snapshot")

    body = response.json()
    assert response.status_code == 200
    assert body["ok"] is False
    assert body["error"]["code"] == "CAMERA_MODE_OFF"
    assert set(body["error"]) <= {"code", "message", "details"}


@pytest.mark.parametrize(("path", "body"), [("/toggle", {"on": "yes"}), ("/clip", {"seconds": 11}),
                                            ("/snapshot", {"max_edge_px": 1, "extra": 1})])
def test_a_bad_body_answers_422_invalid_request_with_the_field_named(client: TestClient, path: str, body: dict) -> None:
    response = client.post(path, json=body)

    assert response.status_code == 422
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert response.json()["error"]["message"].startswith("body")


def test_a_collect_wait_as_long_as_the_idle_time_answers_422(client: TestClient) -> None:
    response = client.get("/looks/next?timeout_s=60")

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert "CC_LOOK_IDLE_S" in response.json()["error"]["message"]


def test_a_request_without_json_content_type_answers_403_request_not_from_a_client(settings: ControllerSettings) -> None:
    with TestClient(create_app(settings), base_url=CC_BASE_URL) as bare_client:
        response = bare_client.post("/start")

    assert response.status_code == 403
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "REQUEST_NOT_FROM_A_CLIENT"


def test_the_app_port_is_the_accepted_local_host(settings: ControllerSettings) -> None:
    with TestClient(create_app(settings), base_url=CC_BASE_URL) as bare_client:
        accepted = bare_client.post("/start", headers={"Content-Type": "application/json", "Host": "localhost:8890"})
        refused = bare_client.post("/start", headers={"Content-Type": "application/json", "Host": "127.0.0.1:8886"})

    assert accepted.json() == {"ok": True, "toggle_on": True}
    assert refused.status_code == 403


def test_an_unexpected_error_answers_controller_internal_error(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    from computer_controller.modules.cc.camera_worker import CameraWorker

    def explode(self: CameraWorker) -> dict:
        raise RuntimeError("boom")

    monkeypatch.setattr(CameraWorker, "worker_status", explode)

    response = client.get("/status")

    assert response.status_code == 200
    assert response.json() == {"ok": False, "error": {"code": "CONTROLLER_INTERNAL_ERROR", "message": "boom"}}


def test_routes_live_only_under_the_cc_prefix(client: TestClient) -> None:
    response = client.get("http://127.0.0.1:8890/status")

    assert response.status_code == 404


def test_root_health_lists_cc_started(settings: ControllerSettings, tmp_path: Path) -> None:
    with TestClient(create_app(settings), base_url="http://127.0.0.1:8890") as root_client:
        reply = root_client.get("/health").json()

    assert reply["modules"] == {"cc": "started"}
