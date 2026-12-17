from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from .fake_camera_worker import FakeBehaviour
from .wait import wait_until


def test_health_names_the_service(client: TestClient) -> None:
    reply = client.get("/health").json()

    assert reply == {"status": "ok", "service": "camera-control"}


def test_status_at_start_shows_camera_mode_off_and_nothing_captured(client: TestClient) -> None:
    status = client.get("/status").json()

    assert status["ok"] is True
    assert status["service"] == "camera-control"
    assert status["toggle_on"] is False
    assert status["enabled_by_caller"] is False
    assert status["off_reason"] == "start_up"
    assert status["busy"] is False
    assert status["capturing"] is None
    assert status["last_capture"] is None
    assert status["last_error"] is None
    assert status["watch_mode"] == "off"
    assert status["camera_key"] is None
    assert status["camera_worker"]["alive"] is True


def test_status_reports_the_camera_the_probe_found(client: TestClient) -> None:
    assert wait_until(lambda: client.get("/status").json()["camera_present"] is True)

    worker = client.get("/status").json()["camera_worker"]

    assert worker["cameras_seen"] == ["Integrated Webcam"]


@pytest.mark.parametrize("launcher", [FakeBehaviour(camera_present=False)], indirect=True)
def test_status_reports_no_camera_when_the_probe_finds_none(client: TestClient) -> None:
    assert wait_until(lambda: client.get("/status").json()["camera_present"] is False)


def test_probe_is_sent_to_the_worker_at_start(client: TestClient, launcher) -> None:
    assert wait_until(lambda: len(launcher.current.commands) == 1)

    assert launcher.current.commands[0]["command"] == "probe"
