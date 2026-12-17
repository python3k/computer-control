from __future__ import annotations

import asyncio
import json
import tempfile
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from computer_controller.api.cc import CameraService, CcModule, build_cc_settings
from computer_controller.app import ModuleStartError
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.cc.camera_worker import CameraWorker, PipedWorkerProcess, powershell_worker_command
from computer_controller.modules.cc.config import ControllerSettings
from computer_controller.modules.cc.hotkey import WindowsKeyState
from computer_controller.modules.cc.image_folder import ImageFolder
from computer_controller.settings import ControllerSettings as AppSettings

from .conftest import CC_BASE_URL, CLIENT_HEADERS, TEST_PID, RealCameraBlocked
from .fake_camera_worker import FakeWorkerLauncher


def build_app_settings() -> AppSettings:
    log_dir = Path(tempfile.mkdtemp(prefix="cc-test-logs-"))
    return AppSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=log_dir)


def test_settings_come_from_the_cc_environment_with_the_app_host_and_port(monkeypatch: pytest.MonkeyPatch,
                                                                         tmp_path: Path) -> None:
    monkeypatch.setenv("CC_PORT", "8886")
    monkeypatch.setenv("CC_IMAGE_DIR", str(tmp_path))
    monkeypatch.setenv("CC_LOOK_IDLE_S", "45")

    settings = build_cc_settings(build_app_settings())

    assert (settings.host, settings.port) == ("127.0.0.1", 8890)
    assert settings.image_root == tmp_path
    assert settings.look_idle_s == 45.0
    assert settings.device_name == "Integrated Webcam"


def test_image_root_defaults_to_the_apps_own_folder(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CC_IMAGE_DIR", "restored after the test")
    monkeypatch.delenv("CC_IMAGE_DIR")
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    settings = build_cc_settings(build_app_settings())

    assert settings.image_root == tmp_path / "computer-controller" / "cc"


def test_a_user_set_image_dir_wins_over_the_apps_default(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("CC_IMAGE_DIR", str(tmp_path / "mine"))
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))

    settings = build_cc_settings(build_app_settings())

    assert settings.image_root == tmp_path / "mine"


def test_a_worker_that_cannot_start_stops_the_app_with_cc_named_and_cleans_up(settings: ControllerSettings) -> None:
    folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)

    def refuse_to_launch() -> PipedWorkerProcess:
        raise OSError("no powershell")

    service = CameraService(settings, CameraWorker(settings, launch=refuse_to_launch), folder, None)
    module = CcModule(build_settings=lambda app_settings: settings, read_key=lambda cc_settings, configured_key: None,
                      create_service=lambda cc_settings, key: service)
    app = create_controller_app(build_app_settings(), [module])

    with pytest.raises(ModuleStartError, match="'cc'"):
        with TestClient(app):
            pass

    assert not folder.path.exists()


def test_stop_before_start_does_nothing() -> None:
    module = CcModule()

    asyncio.run(module.stop())

    with pytest.raises(RuntimeError, match="CC is not started"):
        module.service


def test_stop_kills_the_worker_and_removes_the_image_folder(settings: ControllerSettings) -> None:
    launcher = FakeWorkerLauncher()
    folder = ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False)
    service = CameraService(settings, CameraWorker(settings, launch=launcher), folder, None)
    module = CcModule(build_settings=lambda app_settings: settings, read_key=lambda cc_settings, configured_key: None,
                      create_service=lambda cc_settings, key: service)
    app = create_controller_app(build_app_settings(), [module])

    with TestClient(app, base_url=CC_BASE_URL, headers=CLIENT_HEADERS) as client:
        folder_while_running = Path(client.get("/status").json()["image_folder"]).is_dir()

    assert folder_while_running is True
    assert launcher.current.is_alive() is False
    assert not folder.path.exists()


def test_the_middleware_leaves_other_prefixes_alone(settings: ControllerSettings) -> None:
    service = CameraService(settings, CameraWorker(settings, launch=FakeWorkerLauncher()),
                            ImageFolder(settings.image_root, pid=TEST_PID, process_alive=lambda pid: False), None)
    module = CcModule(build_settings=lambda app_settings: settings, read_key=lambda cc_settings, configured_key: None,
                      create_service=lambda cc_settings, key: service)
    app = create_controller_app(build_app_settings(), [module])

    with TestClient(app, base_url="http://127.0.0.1:8890") as client:
        root_health = client.get("/health", headers={"Host": "evil.example"})

    assert root_health.status_code == 200


def test_the_guard_refuses_a_capture_on_the_real_worker() -> None:
    process = PipedWorkerProcess(powershell_worker_command("Integrated Webcam"))
    try:
        with pytest.raises(RealCameraBlocked):
            process.send(json.dumps({"command": "snapshot", "id": "s1"}))
    finally:
        process.kill()


def test_the_guard_refuses_the_real_camera_key() -> None:
    with pytest.raises(RealCameraBlocked):
        WindowsKeyState(0x91)


@pytest.mark.e2e
def test_the_real_module_starts_with_camera_mode_off() -> None:
    app = create_controller_app(build_app_settings(), [CcModule()])

    with TestClient(app, base_url=CC_BASE_URL, headers=CLIENT_HEADERS) as client:
        status = client.get("/status").json()

    assert status["toggle_on"] is False
    assert status["off_reason"] == "start_up"
    assert status["camera_key"]["name"] == "scrolllock"
