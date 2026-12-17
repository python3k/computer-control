from __future__ import annotations

import dataclasses
import sys
from pathlib import Path
from typing import Iterator

import tempfile

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

sys.path.insert(0, str(Path(__file__).resolve().parent))

from fake_microphone import FakeMicrophoneOpener  # noqa: E402
from fake_speech_detector import FakeSpeechScorerLoader  # noqa: E402
from fake_speech_worker import FakeBehaviour, FakeWorkerLauncher  # noqa: E402
from fake_whisper import FakeWhisperLoader  # noqa: E402
from sounds import reset_random  # noqa: E402
from computer_controller.api.vc import KeyStates, VcModule, VoiceCall  # noqa: E402
from computer_controller.app import create_app as create_controller_app  # noqa: E402
from computer_controller.settings import ControllerSettings as AppSettings  # noqa: E402
from computer_controller.modules.vc.config import ControllerSettings  # noqa: E402
from computer_controller.modules.vc.hotkey import KeyState  # noqa: E402
from computer_controller.modules.vc.speech_detector import SpeechDetector  # noqa: E402
from computer_controller.modules.vc.speech_in import SpeechIn  # noqa: E402
from computer_controller.modules.vc.speech_out import SpeechOut  # noqa: E402
from computer_controller.modules.vc.stt import SpeechToText  # noqa: E402

FAKE_MODEL_DIR = Path(__file__).resolve().parent / "data"
VC_BASE_URL = "http://testserver/vc"


def create_app(
    settings: ControllerSettings,
    speech_out: SpeechOut,
    speech_in: SpeechIn,
    key_state: KeyState | None = None,
    talk_key_state: KeyState | None = None,
    esc_key_state: KeyState | None = None,
) -> FastAPI:
    key_states = KeyStates(key_state=key_state, talk_key_state=talk_key_state, esc_key_state=esc_key_state)
    module = VcModule(
        build_settings=lambda app_settings: settings,
        read_keys=lambda vc_settings: key_states,
        create_call=lambda vc_settings, states: VoiceCall(vc_settings, speech_out, speech_in, states),
    )
    log_dir = Path(tempfile.mkdtemp(prefix="vc-test-logs-"))
    app_settings = AppSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=log_dir)
    app = create_controller_app(app_settings, [module])
    app.state.speech_out = speech_out
    app.state.speech_in = speech_in
    return app


def build_settings(**overrides) -> ControllerSettings:
    values = {
        "host": "127.0.0.1",
        "port": 8890,
        "stop_confirm_timeout_s": 2.0,
        "say_timeout_base_s": 5.0,
        "say_timeout_per_word_s": 0.0,
        "worker_restart_delay_s": 0.0,
        "worker_restart_max_delay_s": 0.0,
        "worker_stable_after_s": 60.0,
        "silence_s": 3.0,
        "max_turn_s": 120.0,
        "device": "NPU",
        "model_dir": FAKE_MODEL_DIR,
        "steady_noise_s": 10.0,
        "steady_noise_ratio": 1.5,
        "barge_level": 2400.0,
        "barge_window": 10,
        "barge_min_loud": 5,
        "speech_detector_on": True,
        "speech_detector_dir": FAKE_MODEL_DIR,
        "barge_speech_score": 0.5,
        "echo_tail_s": 0.8,
        "idle_s": 120.0,
        "voice_key": "capslock",
        "ptt_key": "lshift",
        "say_wait_for_turn_s": 10.0,
        "stock_phrase_max_speech_s": 1.0,
        "voice_volume": None,
        "voice_rate": None,
    }
    values.update(overrides)
    defaults = ControllerSettings.from_env()
    return dataclasses.replace(defaults, **values)


@pytest.fixture(autouse=True)
def reset_sound_random() -> None:
    reset_random()


@pytest.fixture
def settings(request: pytest.FixtureRequest) -> ControllerSettings:
    overrides = getattr(request, "param", None) or {}
    return build_settings(**overrides)


@pytest.fixture
def launcher(request: pytest.FixtureRequest) -> FakeWorkerLauncher:
    behaviour = getattr(request, "param", None) or FakeBehaviour()
    return FakeWorkerLauncher(behaviour=behaviour)


@pytest.fixture
def microphone(request: pytest.FixtureRequest) -> FakeMicrophoneOpener:
    return getattr(request, "param", None) or FakeMicrophoneOpener()


@pytest.fixture
def whisper(request: pytest.FixtureRequest) -> FakeWhisperLoader:
    return FakeWhisperLoader(getattr(request, "param", None))


@pytest.fixture
def speech_scorer(request: pytest.FixtureRequest) -> FakeSpeechScorerLoader:
    return FakeSpeechScorerLoader(getattr(request, "param", None))


@pytest.fixture
def key(request: pytest.FixtureRequest) -> KeyState | None:
    return getattr(request, "param", None)


@pytest.fixture
def talk_key(request: pytest.FixtureRequest) -> KeyState | None:
    return getattr(request, "param", None)


@pytest.fixture
def esc_key(request: pytest.FixtureRequest) -> KeyState | None:
    return getattr(request, "param", None)


@pytest.fixture
def client(
    settings: ControllerSettings,
    launcher: FakeWorkerLauncher,
    microphone: FakeMicrophoneOpener,
    whisper: FakeWhisperLoader,
    speech_scorer: FakeSpeechScorerLoader,
    key: KeyState | None,
    talk_key: KeyState | None,
    esc_key: KeyState | None,
) -> Iterator[TestClient]:
    speech = SpeechOut(settings, launch=launcher)
    stt = SpeechToText(settings, load=whisper)
    speech_detector = SpeechDetector(settings, load=speech_scorer)
    speech_in = SpeechIn(settings, voice=speech, stt=stt, open_microphone=microphone, speech_detector=speech_detector)
    app = create_app(settings, speech_out=speech, speech_in=speech_in, key_state=key, talk_key_state=talk_key, esc_key_state=esc_key)
    with TestClient(app, base_url=VC_BASE_URL, raise_server_exceptions=False) as test_client:
        yield test_client


@pytest.fixture
def started(client: TestClient) -> dict:
    response = client.post("/start")
    return response.json()
