from __future__ import annotations

import re
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import FAKE_MODEL_DIR
from computer_controller.api.vc import REPO_DIR as APP_REPO_DIR
from computer_controller.api.vc import build_vc_settings
from computer_controller.modules.vc.config import DEFAULT_MODEL_DIR, DEFAULT_SPEECH_DETECTOR_DIR, ControllerSettings
from computer_controller.settings import ControllerSettings as AppSettings
from wait import wait_until


def test_health_reports_service_name(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"status": "ok", "service": "voice-control"}


def test_status_before_any_start_reports_the_voice_off_and_a_live_worker(client: TestClient) -> None:
    wait_until(lambda: client.get("/status").json()["speech_to_text"]["state"] == "ready")
    wait_until(lambda: client.get("/status").json()["speech_detector"]["state"] == "ready")

    response = client.get("/status")

    body = response.json()
    assert body["speech_to_text"]["load_s"] is not None
    body["speech_to_text"]["load_s"] = None
    assert body["speech_detector"]["load_s"] is not None
    body["speech_detector"]["load_s"] = None
    assert body == {
        "ok": True,
        "service": "voice-control",
        "toggle_on": False,
        "enabled_by_caller": False,
        "off_reason": "start_up",
        "state": "off",
        "mode": "continuous",
        "idle_s": None,
        "voice_key": None,
        "ptt_key": None,
        "speaking": False,
        "voice_worker": {"alive": True, "restarts": 0, "last_exit_at": None, "failing": False},
        "listening": False,
        "microphone": {"open": False, "turn_in_progress": False, "background_level": None, "speech_threshold": None, "last_error": None, "noise_steps": 0, "barge_level": None, "last_answer_loudest_level": None},
        "speech_to_text": {"engine": "whisper-openvino", "model": FAKE_MODEL_DIR.name, "device": "NPU", "state": "ready", "error": None, "load_s": None},
        "speech_detector": {"engine": "silero-vad-openvino", "model": FAKE_MODEL_DIR.name, "device": "CPU", "state": "ready", "error": None, "load_s": None},
    }


def test_status_reports_the_mode_the_state_and_seconds_idle_at_top_level(client: TestClient) -> None:
    client.post("/start")

    status = client.get("/status").json()

    assert {"toggle_on": status["toggle_on"], "mode": status["mode"], "state": status["state"]} == {"toggle_on": True, "mode": "continuous", "state": "idle"}
    assert 0.0 <= status["idle_s"] < 1.0
    assert "session" not in status


def test_settings_defaults_come_from_plan(monkeypatch: pytest.MonkeyPatch) -> None:
    names = (
        "VC_HOST",
        "VC_PORT",
        "VC_STOP_CONFIRM_TIMEOUT_S",
        "VC_SAY_TIMEOUT_BASE_S",
        "VC_SAY_TIMEOUT_PER_WORD_S",
        "VC_WORKER_RESTART_DELAY_S",
        "VC_WORKER_RESTART_MAX_DELAY_S",
        "VC_WORKER_STABLE_AFTER_S",
        "VC_SILENCE_S",
        "VC_MAX_TURN_S",
        "VC_DEVICE",
        "VC_MODEL_DIR",
        "VC_STEADY_NOISE_S",
        "VC_STEADY_NOISE_RATIO",
        "VC_BARGE_LEVEL",
        "VC_BARGE_WINDOW",
        "VC_BARGE_MIN_LOUD",
        "VC_SPEECH_DETECTOR",
        "VC_SPEECH_DETECTOR_DIR",
        "VC_BARGE_SPEECH_SCORE",
        "VC_ECHO_TAIL_S",
        "VC_IDLE_S",
        "VC_VOICE_KEY",
        "VC_PTT_KEY",
        "VC_SAY_WAIT_FOR_TURN_S",
        "VC_STOCK_PHRASE_MAX_SPEECH_S",
        "VC_VOICE_VOLUME",
        "VC_VOICE_RATE",
    )
    for name in names:
        monkeypatch.delenv(name, raising=False)

    settings = ControllerSettings.from_env()

    assert settings == ControllerSettings(
        host="127.0.0.1",
        port=8885,
        stop_confirm_timeout_s=2.0,
        say_timeout_base_s=10.0,
        say_timeout_per_word_s=2.0,
        worker_restart_delay_s=1.0,
        worker_restart_max_delay_s=30.0,
        worker_stable_after_s=60.0,
        silence_s=3.0,
        max_turn_s=120.0,
        device="NPU",
        model_dir=DEFAULT_MODEL_DIR,
        steady_noise_s=10.0,
        steady_noise_ratio=1.5,
        barge_level=2400.0,
        barge_window=10,
        barge_min_loud=5,
        speech_detector_on=True,
        speech_detector_dir=DEFAULT_SPEECH_DETECTOR_DIR,
        barge_speech_score=0.5,
        echo_tail_s=0.8,
        idle_s=300.0,
        voice_key="capslock",
        ptt_key="lshift",
        say_wait_for_turn_s=10.0,
        stock_phrase_max_speech_s=1.0,
        voice_volume=None,
        voice_rate=None,
    )


@pytest.mark.parametrize(("volume", "rate"), [("0", "-10"), ("100", "10"), (" 50 ", "+3")])
def test_voice_volume_and_rate_are_read_within_their_ranges(monkeypatch: pytest.MonkeyPatch, volume: str, rate: str) -> None:
    monkeypatch.setenv("VC_VOICE_VOLUME", volume)
    monkeypatch.setenv("VC_VOICE_RATE", rate)

    settings = ControllerSettings.from_env()

    assert settings.voice_volume == int(volume)
    assert settings.voice_rate == int(rate)


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("VC_VOICE_VOLUME", "-1", "VC_VOICE_VOLUME must be from 0 to 100, got -1"),
        ("VC_VOICE_VOLUME", "101", "VC_VOICE_VOLUME must be from 0 to 100, got 101"),
        ("VC_VOICE_VOLUME", "50.5", "VC_VOICE_VOLUME must be a whole number, got '50.5'"),
        ("VC_VOICE_VOLUME", "loud", "VC_VOICE_VOLUME must be a whole number, got 'loud'"),
        ("VC_VOICE_RATE", "-11", "VC_VOICE_RATE must be from -10 to 10, got -11"),
        ("VC_VOICE_RATE", "11", "VC_VOICE_RATE must be from -10 to 10, got 11"),
        ("VC_VOICE_RATE", "fast", "VC_VOICE_RATE must be a whole number, got 'fast'"),
    ],
)
def test_a_voice_volume_or_rate_out_of_range_or_not_a_number_stops_vc_from_starting(
    monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str
) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=re.escape(message)):
        ControllerSettings.from_env()


@pytest.mark.parametrize("idle_s", ["0", "-5", "nan"])
def test_an_idle_setting_of_zero_or_less_stops_vc_from_starting(monkeypatch: pytest.MonkeyPatch, idle_s: str) -> None:
    monkeypatch.setenv("VC_IDLE_S", idle_s)

    with pytest.raises(ValueError, match="VC_IDLE_S must be more than 0"):
        ControllerSettings.from_env()


def test_the_old_session_idle_setting_is_no_longer_read(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VC_IDLE_S", raising=False)
    monkeypatch.setenv("VC_SESSION_IDLE_S", "7")

    settings = ControllerSettings.from_env()

    assert settings.idle_s == 300.0


@pytest.mark.parametrize(("value", "switched_on"), [("on", True), (" OFF ", False)])
def test_the_speech_detector_setting_reads_on_or_off(monkeypatch: pytest.MonkeyPatch, value: str, switched_on: bool) -> None:
    monkeypatch.setenv("VC_SPEECH_DETECTOR", value)

    settings = ControllerSettings.from_env()

    assert settings.speech_detector_on is switched_on


@pytest.mark.parametrize(
    ("name", "value", "message"),
    [
        ("VC_SPEECH_DETECTOR", "maybe", "VC_SPEECH_DETECTOR must be on or off, got 'maybe'"),
        ("VC_BARGE_SPEECH_SCORE", "1.5", "VC_BARGE_SPEECH_SCORE must be from 0 to 1, got 1.5"),
        ("VC_BARGE_SPEECH_SCORE", "-0.1", "VC_BARGE_SPEECH_SCORE must be from 0 to 1, got -0.1"),
    ],
)
def test_a_speech_detector_setting_out_of_range_stops_vc_from_starting(monkeypatch: pytest.MonkeyPatch, name: str, value: str, message: str) -> None:
    monkeypatch.setenv(name, value)

    with pytest.raises(ValueError, match=re.escape(message)):
        ControllerSettings.from_env()


def test_default_model_folder_is_the_repos_models_vc_folder(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VC_MODEL_DIR", raising=False)
    monkeypatch.delenv("VC_SPEECH_DETECTOR_DIR", raising=False)

    settings = build_vc_settings(build_app_settings())

    assert settings.model_dir == APP_REPO_DIR / "models" / "vc" / "speech-to-text" / "tiny"
    assert settings.speech_detector_dir == APP_REPO_DIR / "models" / "vc" / "speech-detector"
    assert (APP_REPO_DIR / "pyproject.toml").is_file()


def test_a_model_folder_set_by_vc_setting_is_kept(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VC_MODEL_DIR", str(tmp_path / "whisper"))
    monkeypatch.setenv("VC_SPEECH_DETECTOR_DIR", str(tmp_path / "vad"))

    settings = build_vc_settings(build_app_settings())

    assert (settings.model_dir, settings.speech_detector_dir) == (tmp_path / "whisper", tmp_path / "vad")


def test_host_and_port_come_from_computer_controller(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VC_HOST", "localhost")
    monkeypatch.setenv("VC_PORT", "8885")

    settings = build_vc_settings(build_app_settings())

    assert (settings.host, settings.port) == ("127.0.0.1", 8890)


def test_the_configured_end_of_turn_pause_reaches_vcs_settings() -> None:
    app_settings = build_app_settings(end_of_turn_pause_s=1.0)

    settings = build_vc_settings(app_settings)

    assert settings.silence_s == 1.0


def test_without_a_configured_pause_vc_keeps_its_own_default(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.delenv("VC_SILENCE_S", raising=False)
    caplog.set_level("INFO", logger="computer_controller.api.vc")

    settings = build_vc_settings(build_app_settings())

    assert settings.silence_s == 3.0
    assert "No 'voice.end_of_turn_pause_s' is configured" in caplog.text


def test_the_configured_speech_to_text_model_names_the_folder_vc_loads(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.delenv("VC_MODEL_DIR", raising=False)
    caplog.set_level("INFO", logger="computer_controller.api.vc")

    settings = build_vc_settings(build_app_settings(speech_to_text_model="base"))

    model_dir = APP_REPO_DIR / "models" / "vc" / "speech-to-text" / "base"
    assert settings.model_dir == model_dir
    assert str(model_dir) in caplog.text


def test_a_configured_speech_to_text_model_with_no_folder_logs_the_folder_looked_for(monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture) -> None:
    monkeypatch.delenv("VC_MODEL_DIR", raising=False)
    caplog.set_level("INFO", logger="computer_controller.api.vc")

    settings = build_vc_settings(build_app_settings(speech_to_text_model="no-such-model"))

    model_dir = APP_REPO_DIR / "models" / "vc" / "speech-to-text" / "no-such-model"
    assert settings.model_dir == model_dir
    assert f"No speech-to-text model folder {model_dir}" in caplog.text


def test_the_configured_model_wins_over_a_model_folder_set_by_vc_setting(monkeypatch: pytest.MonkeyPatch, tmp_path: Path) -> None:
    monkeypatch.setenv("VC_MODEL_DIR", str(tmp_path / "whisper"))

    settings = build_vc_settings(build_app_settings(speech_to_text_model="base"))

    assert settings.model_dir == APP_REPO_DIR / "models" / "vc" / "speech-to-text" / "base"


def test_the_configured_auto_mute_time_wins_over_vc_idle_setting(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VC_IDLE_S", "300")

    settings = build_vc_settings(build_app_settings(auto_mute_after_s=90.0))

    assert settings.idle_s == 90.0


def test_without_a_configured_auto_mute_time_vc_auto_mutes_after_one_hour(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VC_IDLE_S", "300")

    settings = build_vc_settings(build_app_settings())

    assert settings.idle_s == 3600.0


def build_app_settings(end_of_turn_pause_s: float | None = None, speech_to_text_model: str | None = None, auto_mute_after_s: float = 3600.0) -> AppSettings:
    return AppSettings(
        host="127.0.0.1",
        port=8890,
        auth_mode="disabled",
        bearer_token=None,
        log_dir=Path("logs"),
        end_of_turn_pause_s=end_of_turn_pause_s,
        speech_to_text_model=speech_to_text_model,
        auto_mute_after_s=auto_mute_after_s,
    )


def test_device_setting_is_upper_cased(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("VC_DEVICE", " cpu ")

    settings = ControllerSettings.from_env()

    assert settings.device == "CPU"
