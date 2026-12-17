from __future__ import annotations

from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from .conftest import create_app
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.config import ControllerSettings
from computer_controller.modules.cc.image_folder import ImageFolder
from .conftest import CC_BASE_URL

JSON = {"Content-Type": "application/json"}


@pytest.fixture
def bare_client(settings: ControllerSettings, worker: CameraWorker, folder: ImageFolder) -> Iterator[TestClient]:
    app = create_app(settings, worker=worker, folder=folder)
    with TestClient(app, base_url=CC_BASE_URL) as test_client:
        yield test_client


def camera_mode(client: TestClient) -> bool:
    return client.get("/status", headers=JSON).json()["toggle_on"]


@pytest.mark.parametrize("content_type", [None, "text/plain", "application/x-www-form-urlencoded", "multipart/form-data"])
def test_a_start_without_a_json_content_type_is_refused(bare_client: TestClient, content_type: str | None) -> None:
    headers = {} if content_type is None else {"Content-Type": content_type}

    response = bare_client.post("/start", headers=headers)

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REQUEST_NOT_FROM_A_CLIENT"
    assert camera_mode(bare_client) is False


def test_a_toggle_with_a_text_body_is_refused(bare_client: TestClient) -> None:
    response = bare_client.post("/toggle", content='{"on": true}', headers={"Content-Type": "text/plain"})

    assert response.status_code == 403
    assert camera_mode(bare_client) is False


@pytest.mark.parametrize("host", ["evil.example:8890", "127.0.0.1:9999", "192.168.1.5:8890", ""])
def test_a_request_for_another_host_is_refused(bare_client: TestClient, host: str) -> None:
    response = bare_client.post("/start", headers={**JSON, "Host": host})

    assert response.status_code == 403
    assert response.json()["error"]["code"] == "REQUEST_NOT_FROM_A_CLIENT"
    assert camera_mode(bare_client) is False


@pytest.mark.parametrize("path", ["/snapshot", "/looks", "/looks/stop"])
def test_captures_and_looks_without_a_json_content_type_are_refused(bare_client: TestClient, path: str) -> None:
    bare_client.post("/start", headers=JSON)

    response = bare_client.post(path)

    assert response.status_code == 403


def test_a_collect_without_a_json_content_type_is_refused_and_does_not_count(bare_client: TestClient) -> None:
    bare_client.post("/start", headers=JSON)
    bare_client.post("/looks", headers=JSON)

    response = bare_client.get("/looks/next?timeout_s=1")

    assert response.status_code == 403
    assert bare_client.get("/status", headers=JSON).json()["looks"]["collecting"] is False


def test_localhost_with_a_json_content_type_is_accepted(bare_client: TestClient) -> None:
    response = bare_client.post("/start", headers={"Content-Type": "application/json; charset=utf-8",
                                                   "Host": "localhost:8890"})

    assert response.json() == {"ok": True, "toggle_on": True}


def test_health_stays_open(bare_client: TestClient) -> None:
    response = bare_client.get("/health", headers={"Host": "evil.example"})

    assert response.json() == {"status": "ok", "service": "camera-control"}
