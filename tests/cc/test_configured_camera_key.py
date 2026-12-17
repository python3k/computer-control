from __future__ import annotations

import asyncio
import functools
import tempfile
import time
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from computer_controller.api.cc import BoundKey, CameraService, CcModule, read_windows_camera_key
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.cc.camera_worker import CameraWorker
from computer_controller.modules.cc.config import ControllerSettings
from computer_controller.modules.cc.image_folder import ImageFolder
from computer_controller.settings import ConfiguredKey
from computer_controller.settings import ControllerSettings as AppSettings

from .conftest import APP_PORT, client_for
from .fake_camera_worker import FakeWorkerLauncher
from .fake_key import FakeKey
from .wait import wait_until

SECOND_ROW_KEY = 0xDE
SHIFT = 0x10
GESTURE_SETTLE_S = 0.8
CONFIG_FILE = Path("computer-controller.json")
MICROPHONE = ConfiguredKey(purpose="microphone", key="0xDE", with_shift=False, config_file=CONFIG_FILE)
CAMERA = ConfiguredKey(purpose="camera", key="0xDE", with_shift=True, config_file=CONFIG_FILE)


class FakeKeyboard:
    def __init__(self) -> None:
        self.keys: dict[int, FakeKey] = {}

    def open_key(self, code: int) -> FakeKey:
        key = FakeKey()
        self.keys[code] = key
        return key


def build_app_settings(keys: dict[str, ConfiguredKey]) -> AppSettings:
    log_dir = Path(tempfile.mkdtemp(prefix="cc-test-logs-"))
    return AppSettings(host="127.0.0.1", port=APP_PORT, auth_mode="disabled", bearer_token=None, log_dir=log_dir, keys=keys)


def build_module(settings: ControllerSettings, keyboard: FakeKeyboard) -> CcModule:
    folder = ImageFolder(settings.image_root, pid=4242, process_alive=lambda pid: False)

    def create_service(cc_settings: ControllerSettings, camera_key: BoundKey | None) -> CameraService:
        worker = CameraWorker(cc_settings, launch=FakeWorkerLauncher())
        return CameraService(cc_settings, worker, folder, camera_key)

    return CcModule(
        build_settings=lambda app_settings: settings,
        read_key=functools.partial(read_windows_camera_key, open_key=keyboard.open_key),
        create_service=create_service,
    )


@pytest.fixture
def keyboard() -> FakeKeyboard:
    return FakeKeyboard()


@pytest.fixture
def configured_keys(request: pytest.FixtureRequest) -> dict[str, ConfiguredKey]:
    return getattr(request, "param", {"microphone": MICROPHONE, "camera": CAMERA})


@pytest.fixture
def keyed_client(settings: ControllerSettings, keyboard: FakeKeyboard, configured_keys: dict[str, ConfiguredKey]) -> Iterator[TestClient]:
    module = build_module(settings, keyboard)
    app = create_controller_app(build_app_settings(configured_keys), [module])
    with client_for(app) as test_client:
        yield test_client


def camera_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


def test_cc_reads_the_configured_camera_key_and_shift(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    status = keyed_client.get("/status").json()

    assert set(keyboard.keys) == {SECOND_ROW_KEY, SHIFT}
    assert status["camera_key"]["name"] == "0xde"


def test_the_key_with_shift_switches_camera_mode(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")
    shift = keyboard.keys[SHIFT]

    shift.hold()
    keyboard.keys[SECOND_ROW_KEY].tap()
    switched_off = wait_until(lambda: camera_on(keyed_client) is False)
    shift.let_go()

    assert switched_off is True


def test_the_key_without_shift_leaves_camera_mode_alone(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")

    keyboard.keys[SECOND_ROW_KEY].tap()
    time.sleep(GESTURE_SETTLE_S)

    assert camera_on(keyed_client) is True


def test_cc_never_presses_a_key_that_has_no_light(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")
    keyed_client.post("/toggle", json={"on": False})

    status = keyed_client.get("/status").json()

    assert keyboard.keys[SECOND_ROW_KEY].cc_presses == 0
    assert status["camera_key"]["light"] is False


@pytest.mark.parametrize("configured_keys", [{"microphone": MICROPHONE}], indirect=True)
def test_a_missing_camera_key_binds_no_camera_key(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    status = keyed_client.get("/status").json()

    assert keyboard.keys == {}
    assert status["camera_key"] is None


def test_a_camera_key_the_core_refuses_fails_the_start_naming_the_file_and_the_key(settings: ControllerSettings, keyboard: FakeKeyboard) -> None:
    refused = ConfiguredKey(purpose="camera", key="capslock", with_shift=False, config_file=CONFIG_FILE)
    module = build_module(settings, keyboard)

    with pytest.raises(ValueError) as raised:
        asyncio.run(module.start(build_app_settings({"camera": refused})))

    assert f"{CONFIG_FILE}: 'keys.camera'" in str(raised.value)
