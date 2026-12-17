from __future__ import annotations

import asyncio
import functools
import tempfile
import time
from pathlib import Path
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from conftest import VC_BASE_URL
from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_detector import FakeSpeechScorerLoader
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import FakeWhisperLoader
from computer_controller.api.vc import VcModule, VoiceCall, read_windows_keys
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.vc.config import ControllerSettings
from computer_controller.modules.vc.speech_detector import SpeechDetector
from computer_controller.modules.vc.speech_in import SpeechIn
from computer_controller.modules.vc.speech_out import SpeechOut
from computer_controller.modules.vc.stt import SpeechToText
from computer_controller.settings import ConfiguredKey
from computer_controller.settings import ControllerSettings as AppSettings
from wait import wait_until

SECOND_ROW_KEY = 0xDE
SHIFT = 0x10
ESC = 0x1B
LEFT_SHIFT = 0xA0
POLLS_SETTLE_S = 0.1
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
    log_dir = Path(tempfile.mkdtemp(prefix="vc-test-logs-"))
    return AppSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=log_dir, keys=keys)


def build_module(settings: ControllerSettings, keyboard: FakeKeyboard, speech: SpeechOut, speech_in: SpeechIn) -> VcModule:
    read_keys = functools.partial(read_windows_keys, open_key=keyboard.open_key)
    return VcModule(
        build_settings=lambda app_settings: settings,
        read_keys=read_keys,
        create_call=lambda vc_settings, states: VoiceCall(vc_settings, speech, speech_in, states),
    )


@pytest.fixture
def keyboard() -> FakeKeyboard:
    return FakeKeyboard()


@pytest.fixture
def configured_keys(request: pytest.FixtureRequest) -> dict[str, ConfiguredKey]:
    return getattr(request, "param", {"microphone": MICROPHONE, "camera": CAMERA})


@pytest.fixture
def keyed_client(
    settings: ControllerSettings,
    launcher: FakeWorkerLauncher,
    microphone: FakeMicrophoneOpener,
    whisper: FakeWhisperLoader,
    speech_scorer: FakeSpeechScorerLoader,
    keyboard: FakeKeyboard,
    configured_keys: dict[str, ConfiguredKey],
) -> Iterator[TestClient]:
    speech = SpeechOut(settings, launch=launcher)
    stt = SpeechToText(settings, load=whisper)
    speech_detector = SpeechDetector(settings, load=speech_scorer)
    speech_in = SpeechIn(settings, voice=speech, stt=stt, open_microphone=microphone, speech_detector=speech_detector)
    module = build_module(settings, keyboard, speech, speech_in)
    app = create_controller_app(build_app_settings(configured_keys), [module])
    with TestClient(app, base_url=VC_BASE_URL, raise_server_exceptions=False) as test_client:
        yield test_client


def toggle_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


def test_the_configured_microphone_key_is_read_with_shift_and_esc_and_no_left_shift_reader(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    status = keyed_client.get("/status").json()

    assert set(keyboard.keys) == {SECOND_ROW_KEY, SHIFT, ESC}
    assert LEFT_SHIFT not in keyboard.keys
    assert status["voice_key"]["name"] == "0xde"


def test_the_key_without_shift_switches_the_microphone(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")

    keyboard.keys[SECOND_ROW_KEY].tap()
    wait_until(lambda: toggle_on(keyed_client) is False)
    keyboard.keys[SECOND_ROW_KEY].tap()
    wait_until(lambda: toggle_on(keyed_client) is True)


def test_the_key_with_shift_held_leaves_the_microphone_alone(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")
    shift = keyboard.keys[SHIFT]

    shift.hold()
    keyboard.keys[SECOND_ROW_KEY].hold()
    time.sleep(POLLS_SETTLE_S)
    status_while_held = keyed_client.get("/status").json()
    keyboard.keys[SECOND_ROW_KEY].let_go()
    time.sleep(GESTURE_SETTLE_S)
    shift.let_go()

    assert status_while_held["voice_key"]["down"] is False
    assert toggle_on(keyed_client) is True


def test_vc_never_presses_a_key_that_has_no_light(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")
    keyboard.keys[SECOND_ROW_KEY].tap()
    wait_until(lambda: toggle_on(keyed_client) is False)
    keyed_client.post("/toggle", json={"on": True})

    status = keyed_client.get("/status").json()

    assert keyboard.keys[SECOND_ROW_KEY].vc_presses == 0
    assert status["voice_key"]["light"] is False


@pytest.mark.parametrize("configured_keys", [{"camera": CAMERA}], indirect=True)
def test_a_missing_microphone_key_binds_no_voice_key(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    status = keyed_client.get("/status").json()

    assert set(keyboard.keys) == {ESC}
    assert status["voice_key"] is None


def test_a_microphone_key_the_core_refuses_fails_the_start_naming_the_file_and_the_key(settings: ControllerSettings, keyboard: FakeKeyboard) -> None:
    refused = ConfiguredKey(purpose="microphone", key="lshift", with_shift=False, config_file=CONFIG_FILE)
    module = VcModule(
        build_settings=lambda app_settings: settings,
        read_keys=functools.partial(read_windows_keys, open_key=keyboard.open_key),
    )

    with pytest.raises(ValueError) as raised:
        asyncio.run(module.start(build_app_settings({"microphone": refused})))

    assert f"{CONFIG_FILE}: 'keys.microphone'" in str(raised.value)


def test_a_push_to_talk_start_is_refused(keyed_client: TestClient) -> None:
    response = keyed_client.post("/start", json={"mode": "ptt"})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_a_start_names_the_only_mode_and_status_shows_no_push_to_talk_key(keyed_client: TestClient) -> None:
    started = keyed_client.post("/start", json={"mode": "continuous"}).json()
    status = keyed_client.get("/status").json()

    assert started["mode"] == "continuous"
    assert status["mode"] == "continuous"
    assert status["ptt_key"] is None


SCROLL_LOCK = 0x91
SCROLL_LOCK_MICROPHONE = ConfiguredKey(purpose="microphone", key="scrolllock", with_shift=False, config_file=CONFIG_FILE)


@pytest.mark.parametrize("configured_keys", [{"microphone": SCROLL_LOCK_MICROPHONE, "camera": CAMERA}], indirect=True)
def test_a_configured_scroll_lock_microphone_key_shows_the_microphone_state_on_its_light(keyed_client: TestClient, keyboard: FakeKeyboard) -> None:
    keyed_client.post("/start")
    scroll_lock = keyboard.keys[SCROLL_LOCK]
    light_when_open = scroll_lock.light_on

    scroll_lock.tap()
    wait_until(lambda: toggle_on(keyed_client) is False)
    time.sleep(GESTURE_SETTLE_S)
    status = keyed_client.get("/status").json()

    assert light_when_open is True
    assert scroll_lock.light_on is False
    assert status["voice_key"]["name"] == "scrolllock"
    assert status["voice_key"]["light"] is False
