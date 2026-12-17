from __future__ import annotations

from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from .fake_camera_worker import FakeBehaviour


def test_snapshot_returns_the_image_and_its_size(client: TestClient, started: dict, folder) -> None:
    reply = client.post("/snapshot").json()

    assert reply["ok"] is True
    assert Path(reply["path"]).parent == folder.path
    assert Path(reply["path"]).is_file()
    assert reply["width"] == 1280
    assert reply["height"] == 720
    assert reply["capture_s"] == 0.7
    assert reply["dark"] is False
    assert reply["mean_brightness"] == 120.0


def test_snapshot_sends_the_settings_to_the_worker(client: TestClient, started: dict, launcher, folder) -> None:
    client.post("/snapshot", json={"max_edge_px": 640})

    command = launcher.current.captures[0]

    assert command["command"] == "snapshot"
    assert command["out_dir"] == str(folder.path)
    assert command["max_edge_px"] == 640
    assert command["settle_ms"] == 600
    assert command["timeout_s"] == 15.0


@pytest.mark.parametrize("launcher", [FakeBehaviour(dark=True)], indirect=True)
def test_snapshot_flags_a_dark_frame(client: TestClient, started: dict) -> None:
    reply = client.post("/snapshot").json()

    assert reply["dark"] is True


def test_snapshot_is_recorded_as_the_last_capture(client: TestClient, started: dict) -> None:
    reply = client.post("/snapshot").json()

    last_capture = client.get("/status").json()["last_capture"]

    assert last_capture["kind"] == "snapshot"
    assert last_capture["capture_s"] == 0.7
    assert last_capture["path"] == reply["path"]
    assert last_capture["at"] is not None
    assert last_capture["took_s"] >= 0


@pytest.mark.parametrize("max_edge_px", [63, 4097])
def test_snapshot_refuses_a_long_edge_out_of_range(client: TestClient, started: dict, max_edge_px: int) -> None:
    response = client.post("/snapshot", json={"max_edge_px": max_edge_px})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_clip_returns_the_video_and_its_frames(client: TestClient, started: dict, folder) -> None:
    reply = client.post("/clip", json={"seconds": 4, "frames": 3}).json()

    assert reply["ok"] is True
    assert Path(reply["path"]).suffix == ".mp4"
    assert Path(reply["path"]).parent == folder.path
    assert reply["seconds"] == 4.0
    assert [frame["at_s"] for frame in reply["frames"]] == [0.67, 2.0, 3.33]
    assert all(Path(frame["path"]).is_file() for frame in reply["frames"])


def test_clip_takes_five_frames_when_none_are_asked(client: TestClient, started: dict, launcher) -> None:
    reply = client.post("/clip", json={"seconds": 2}).json()

    assert len(reply["frames"]) == 5
    assert launcher.current.captures[0]["frames"] == 5


def test_clip_with_no_frames_returns_only_the_video(client: TestClient, started: dict) -> None:
    reply = client.post("/clip", json={"seconds": 1, "frames": 0}).json()

    assert reply["frames"] == []


@pytest.mark.parametrize("body", [{"seconds": 11}, {"seconds": 0}, {"seconds": 2, "frames": 21}, {"frames": 3}, {"seconds": 2, "fps": 5}])
def test_clip_refuses_a_request_out_of_bounds(client: TestClient, started: dict, body: dict) -> None:
    response = client.post("/clip", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize(
    "launcher",
    [FakeBehaviour(outcome="fail", fail_code="CAMERA_ACCESS_DENIED", fail_hresult="0x80070005")],
    indirect=True,
)
def test_a_worker_failure_passes_its_code_and_hresult_through(client: TestClient, started: dict) -> None:
    reply = client.post("/snapshot").json()
    last_error = client.get("/status").json()["last_error"]

    assert reply["error"]["code"] == "CAMERA_ACCESS_DENIED"
    assert reply["error"]["details"] == {"hresult": "0x80070005"}
    assert last_error["code"] == "CAMERA_ACCESS_DENIED"
    assert last_error["kind"] == "snapshot"


@pytest.mark.parametrize("launcher", [FakeBehaviour(outcome="fail", fail_code="CAMERA_NOT_PRESENT")], indirect=True)
def test_camera_not_present_marks_the_camera_absent(client: TestClient, started: dict) -> None:
    reply = client.post("/clip", json={"seconds": 1}).json()
    status = client.get("/status").json()

    assert reply["error"]["code"] == "CAMERA_NOT_PRESENT"
    assert status["camera_present"] is False
