from __future__ import annotations

import shutil
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from .conftest import create_app
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.image_folder import ImageFolder
from .conftest import TEST_PID, client_for
from .fake_camera_worker import FakeBehaviour, FakeWorkerLauncher
from .fake_key import FakeKey
from .wait import post_in_background, wait_until

LIVE_PID = 5151
ENDED_PID = 6161


def write_old_image(folder: Path) -> Path:
    folder.mkdir(parents=True, exist_ok=True)
    image = folder / "old.jpg"
    image.write_bytes(b"old")
    return image


def test_start_empties_this_process_folder(settings) -> None:
    folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    old_image = write_old_image(folder.path)

    folder.prepare()

    assert folder.path.is_dir()
    assert not old_image.exists()


def test_start_removes_folders_of_ended_processes_and_keeps_running_ones(settings) -> None:
    root = settings.image_root
    live_image = write_old_image(root / f"run-{LIVE_PID}")
    ended_image = write_old_image(root / f"run-{ENDED_PID}")
    other_file = write_old_image(root / "not-a-run-folder")
    folder = ImageFolder(root, pid=TEST_PID, process_alive=lambda pid: pid == LIVE_PID)

    folder.prepare()

    assert live_image.exists()
    assert not ended_image.parent.exists()
    assert other_file.exists()


def test_stop_removes_the_images_of_this_process(settings) -> None:
    folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    app = create_app(settings, worker=CameraWorker(settings, launch=FakeWorkerLauncher()), folder=folder)
    with client_for(app) as client:
        client.post("/start")
        reply = client.post("/snapshot").json()
        image_existed = Path(reply["path"]).is_file()

    assert image_existed is True
    assert not folder.path.exists()


def test_switching_camera_mode_off_empties_the_folder_and_keeps_it(client: TestClient, started: dict,
                                                                    folder: ImageFolder) -> None:
    snapshot = Path(client.post("/snapshot").json()["path"])
    left_by_a_failed_capture = folder.path / "cc_clip_failed.mp4"
    left_by_a_failed_capture.write_bytes(b"partial")

    client.post("/toggle", json={"on": False})

    assert snapshot.exists() is False
    assert left_by_a_failed_capture.exists() is False
    assert folder.path.is_dir()
    assert list(folder.path.iterdir()) == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_camera_key_switching_off_empties_the_folder(client: TestClient, key: FakeKey, folder: ImageFolder) -> None:
    client.post("/start")
    assert wait_until(lambda: key.light_on is True)
    snapshot = Path(client.post("/snapshot").json()["path"])

    key.tap()
    assert wait_until(lambda: client.get("/status").json()["toggle_on"] is False)

    assert snapshot.exists() is False
    assert list(folder.path.iterdir()) == []


@pytest.mark.parametrize("launcher", [FakeBehaviour(hold=True)], indirect=True)
def test_switching_off_during_a_capture_leaves_the_folder_empty(client: TestClient, started: dict,
                                                                launcher: FakeWorkerLauncher,
                                                                folder: ImageFolder) -> None:
    earlier = folder.path / "cc_snapshot_earlier.jpg"
    earlier.write_bytes(b"earlier")
    thread, reply = post_in_background(client, "/snapshot")
    assert launcher.current.capture_started.wait(5)

    client.post("/toggle", json={"on": False})
    thread.join(5)

    assert reply["error"]["code"] == "CAMERA_MODE_OFF"
    assert list(folder.path.iterdir()) == []


def test_a_capture_creates_the_folder_again_when_something_removed_it(client: TestClient, started: dict,
                                                                       folder: ImageFolder) -> None:
    shutil.rmtree(folder.path)

    reply = client.post("/snapshot").json()

    assert reply["ok"] is True
    assert Path(reply["path"]).is_file()
    assert folder.path.is_dir()


def test_an_off_while_camera_mode_is_already_off_is_safe(client: TestClient, folder: ImageFolder) -> None:
    reply = client.post("/toggle", json={"on": False}).json()

    assert reply == {"ok": True, "toggle_on": False}
    assert folder.path.is_dir()
