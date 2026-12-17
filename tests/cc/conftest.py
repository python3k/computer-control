from __future__ import annotations

import dataclasses
import json
import tempfile
from pathlib import Path
from typing import Iterator

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from computer_controller.api.cc import BoundKey, CameraService, CcModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.cc import hotkey
from computer_controller.modules.cc.camera_worker import CameraWorker, PipedWorkerProcess
from computer_controller.modules.cc.config import ControllerSettings
from computer_controller.modules.cc.hotkey import KeyName, KeyState
from computer_controller.modules.cc.image_folder import ImageFolder
from computer_controller.modules.cc.look_loop import LookClock
from computer_controller.settings import ControllerSettings as AppSettings

from .fake_camera_worker import FakeBehaviour, FakeWorkerLauncher

TEST_PID = 4242
APP_PORT = 8890
CC_BASE_URL = f"http://127.0.0.1:{APP_PORT}/cc"
CLIENT_HEADERS = {"Content-Type": "application/json"}
LONGEST_COLLECT_S = 3600.0
COMMANDS_THAT_OPEN_THE_CAMERA = frozenset({"snapshot", "clip"})
SCROLL_LOCK = KeyName(name="scrolllock", code=0x91)


class RealCameraBlocked(RuntimeError):
    pass


@pytest.fixture(autouse=True)
def block_the_real_camera_and_keys(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("e2e") is not None:
        return
    original_send = PipedWorkerProcess.send

    def send_without_opening_the_camera(self: PipedWorkerProcess, line: str) -> None:
        command = _command_named_in(line)
        if command in COMMANDS_THAT_OPEN_THE_CAMERA:
            raise RealCameraBlocked(f"test tried to open the real camera with the worker command {command!r}")
        original_send(self, line)

    def refuse_real_keys(self: object, code: int) -> None:
        raise RealCameraBlocked("test tried to read or press the real camera key")

    monkeypatch.setattr(PipedWorkerProcess, "send", send_without_opening_the_camera)
    monkeypatch.setattr(hotkey.WindowsKeyState, "__init__", refuse_real_keys)


def _command_named_in(line: str) -> object:
    try:
        sent = json.loads(line)
    except json.JSONDecodeError:
        return None
    return sent.get("command") if isinstance(sent, dict) else None


def create_app(
    settings: ControllerSettings,
    worker: CameraWorker | None = None,
    folder: ImageFolder | None = None,
    key_state: KeyState | None = None,
    look_clock: LookClock | None = None,
) -> FastAPI:
    camera_worker = worker or CameraWorker(settings, launch=FakeWorkerLauncher())
    images = folder or ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    camera_key = None if key_state is None else BoundKey(state=key_state, name=SCROLL_LOCK, has_light=True)
    service = CameraService(settings, camera_worker, images, camera_key, look_clock)
    module = CcModule(
        build_settings=lambda app_settings: settings,
        read_key=lambda cc_settings, configured_key: camera_key,
        create_service=lambda cc_settings, key: service,
    )
    log_dir = Path(tempfile.mkdtemp(prefix="cc-test-logs-"))
    app_settings = AppSettings(host="127.0.0.1", port=APP_PORT, auth_mode="disabled", bearer_token=None, log_dir=log_dir)
    app = create_controller_app(app_settings, [module])
    app.state.looks = service.looks
    return app


def client_for(app: FastAPI, raise_server_exceptions: bool = True) -> TestClient:
    return TestClient(app, base_url=CC_BASE_URL, headers=CLIENT_HEADERS, raise_server_exceptions=raise_server_exceptions)


def build_settings(image_root: Path, **overrides) -> ControllerSettings:
    values = {
        "host": "127.0.0.1",
        "port": APP_PORT,
        "device_name": "Integrated Webcam",
        "image_root": image_root,
        "settle_ms": 600,
        "snapshot_timeout_s": 15.0,
        "clip_extra_s": 15.0,
        "frames_timeout_s": 15.0,
        "watchdog_margin_s": 5.0,
        "worker_restart_delay_s": 0.0,
        "worker_restart_max_delay_s": 0.0,
        "worker_stable_after_s": 60.0,
        "camera_key": "scrolllock",
        "look_interval_s": 5.0,
        "look_max_looks": 60,
        "look_idle_s": 60.0,
    }
    values.update(overrides)
    return ControllerSettings(**values)


@pytest.fixture
def settings(request: pytest.FixtureRequest, tmp_path: Path) -> ControllerSettings:
    overrides = getattr(request, "param", None) or {}
    return build_settings(tmp_path / "images", **overrides)


@pytest.fixture
def launcher(request: pytest.FixtureRequest) -> FakeWorkerLauncher:
    behaviour = getattr(request, "param", None) or FakeBehaviour()
    return FakeWorkerLauncher(behaviour=behaviour)


@pytest.fixture
def key(request: pytest.FixtureRequest) -> KeyState | None:
    return getattr(request, "param", None)


@pytest.fixture
def folder(settings: ControllerSettings) -> ImageFolder:
    return ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)


@pytest.fixture
def worker(settings: ControllerSettings, launcher: FakeWorkerLauncher) -> CameraWorker:
    return CameraWorker(settings, launch=launcher)


@pytest.fixture
def look_clock() -> LookClock | None:
    return None


@pytest.fixture
def client(settings: ControllerSettings, worker: CameraWorker, folder: ImageFolder, key: KeyState | None,
           look_clock: LookClock | None) -> Iterator[TestClient]:
    app = create_app(settings, worker=worker, folder=folder, key_state=key, look_clock=look_clock)
    with client_for(app, raise_server_exceptions=False) as test_client:
        yield test_client
        end_open_collects(look_clock)


def end_open_collects(look_clock: LookClock | None) -> None:
    advance = getattr(look_clock, "advance", None)
    if advance is not None:
        advance(LONGEST_COLLECT_S)


@pytest.fixture
def started(client: TestClient) -> dict:
    response = client.post("/start")
    return response.json()
