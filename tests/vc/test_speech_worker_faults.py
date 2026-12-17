from __future__ import annotations

import logging
import sys
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from conftest import build_settings
from fake_speech_worker import FakeBehaviour
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background
from computer_controller.modules.vc.speech_out import PipedWorkerProcess, SpeechOut

NOISY_WORKER = Path(__file__).resolve().parent / "noisy_worker.py"

NEVER_ENDS = FakeBehaviour(never_ends=True)
NOISE_BEFORE_EVENTS = FakeBehaviour(
    noise_lines=(
        "42",
        "[1, 2]",
        '"just a string"',
        "not json at all",
        '{"event": "started", "id": ["an id that cannot be looked up"]}',
    )
)


@pytest.mark.parametrize("settings", [{"say_timeout_base_s": 0.3, "say_timeout_per_word_s": 0.0}], indirect=True)
@pytest.mark.parametrize("launcher", [NEVER_ENDS], indirect=True)
def test_say_that_never_ends_is_cut_off_and_worker_restarted(client: TestClient, started: dict, launcher) -> None:
    reply = client.post("/say", json={"text": SENTENCE}).json()

    assert reply["ok"] is False
    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert launcher.launched[0].is_alive() is False
    assert launcher.wait_for_launch_count(2)
    assert client.get("/status").json()["speaking"] is False


def test_say_that_finishes_as_its_time_limit_runs_out_is_reported_finished(
    client: TestClient, started: dict, launcher, monkeypatch: pytest.MonkeyPatch
) -> None:
    original_wait = SpeechOut._wait_for_end

    def finish_then_report_timeout(self: SpeechOut, utterance, start_bound_s: float) -> bool:
        original_wait(self, utterance, start_bound_s)
        utterance.ended.wait(5)
        return False

    monkeypatch.setattr(SpeechOut, "_wait_for_end", finish_then_report_timeout)

    reply = client.post("/say", json={"text": "Just in time"}).json()

    assert reply["outcome"] == "finished"
    assert reply["spoken_until_word"] == "time"
    assert launcher.current.is_alive() is True
    assert len(launcher.launched) == 1


@pytest.mark.parametrize("settings", [{"stop_confirm_timeout_s": 0.2}], indirect=True)
@pytest.mark.parametrize("launcher", [NEVER_ENDS], indirect=True)
def test_stop_that_the_voice_never_confirms_kills_the_worker(client: TestClient, started: dict, launcher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    stop = client.post("/stop-speaking").json()
    thread.join(5)

    assert stop == {"ok": True, "stopped": True, "speaking": False}
    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert launcher.launched[0].is_alive() is False
    assert launcher.wait_for_launch_count(2)


def speech_out_records(caplog: pytest.LogCaptureFixture) -> list[logging.LogRecord]:
    records = caplog.get_records("setup") + caplog.get_records("call")
    return [record for record in records if record.name == "computer_controller.modules.vc.speech_out"]


def reader_errors(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in speech_out_records(caplog) if record.levelno >= logging.ERROR]


def skipped_lines(caplog: pytest.LogCaptureFixture) -> list[str]:
    return [record.getMessage() for record in speech_out_records(caplog) if record.levelno == logging.WARNING]


@pytest.mark.parametrize("launcher", [NOISE_BEFORE_EVENTS], indirect=True)
def test_lines_that_are_not_events_are_skipped(client: TestClient, started: dict, caplog: pytest.LogCaptureFixture) -> None:
    reply = client.post("/say", json={"text": "Still speaking"}).json()

    assert reply["outcome"] == "finished"
    assert reply["spoken_until_word"] == "speaking"
    assert any("'42'" in message and "not an event object" in message for message in skipped_lines(caplog))
    assert reader_errors(caplog) == ["Speech worker event could not be handled"]


def test_real_pipe_with_bad_bytes_and_non_object_json_still_speaks(caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING, logger="computer_controller.modules.vc.speech_out")
    settings = build_settings()
    speech = SpeechOut(settings, launch=lambda: PipedWorkerProcess([sys.executable, "-I", str(NOISY_WORKER)]))
    speech.start()

    result = speech.speak("Through the noise")
    alive = speech.worker_alive
    speech.shutdown()

    assert result.outcome == "finished"
    assert result.spoken_until_word == "noise"
    assert alive is True
    assert reader_errors(caplog) == []
    assert any("�" in message for message in skipped_lines(caplog))


@pytest.mark.parametrize("launcher", [FakeBehaviour(send_fails_on=frozenset({"speak"}))], indirect=True)
def test_speak_that_cannot_be_sent_reports_engine_not_ready(client: TestClient, started: dict) -> None:
    reply = client.post("/say", json={"text": "Hello"}).json()

    assert reply["ok"] is False
    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert client.get("/status").json()["speaking"] is False


@pytest.mark.parametrize(
    "launcher",
    [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS, send_fails_on=frozenset({"stop"}))],
    indirect=True,
)
def test_stop_that_cannot_be_sent_kills_the_worker(client: TestClient, started: dict, launcher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    stop = client.post("/stop-speaking").json()
    thread.join(5)

    assert stop["ok"] is False
    assert stop["error"]["code"] == "ENGINE_NOT_READY"
    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert launcher.launched[0].is_alive() is False
    assert client.get("/status").json()["speaking"] is False
