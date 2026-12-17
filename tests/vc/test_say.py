from __future__ import annotations

import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fake_speech_worker import WORD_AUDIO_MS, FakeBehaviour
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background

SENTENCE_WORD_COUNT = len(SENTENCE.split())


def test_say_finishes_with_last_word_and_its_audio_position(client: TestClient, started: dict) -> None:
    response = client.post("/say", json={"text": SENTENCE})

    body = response.json()
    assert body["ok"] is True
    assert body["outcome"] == "finished"
    assert body["spoken_until_word"] == "button"
    assert body["spoken_s"] == SENTENCE_WORD_COUNT * WORD_AUDIO_MS / 1000


def test_say_sends_text_as_one_line(client: TestClient, started: dict, launcher) -> None:
    client.post("/say", json={"text": "  first line\nsecond\r\nthird  "})

    assert launcher.current.commands == ["speak u1 first line second third"]


def wait_for_command_count(launcher, count: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if len(launcher.current.commands) >= count:
            return True
        time.sleep(0.005)
    return False


@pytest.mark.parametrize("settings", [{"say_timeout_base_s": 0.3, "say_timeout_per_word_s": 0.15}], indirect=True)
@pytest.mark.parametrize("launcher", [FakeBehaviour(queued=True, word_delay_s=0.1)], indirect=True)
def test_say_queued_behind_a_long_say_waits_its_turn_and_both_finish(client: TestClient, started: dict, launcher) -> None:
    long_thread, long_reply = say_in_background(client, SENTENCE)
    assert wait_for_command_count(launcher, 1)
    short_thread, short_reply = say_in_background(client, "Hi there")

    long_thread.join(10)
    short_thread.join(10)

    assert long_reply["outcome"] == "finished"
    assert short_reply["outcome"] == "finished"
    assert short_reply["spoken_until_word"] == "there"
    assert len(launcher.launched) == 1


@pytest.mark.parametrize("settings", [{"say_timeout_base_s": 0.2, "say_timeout_per_word_s": 0.2}], indirect=True)
@pytest.mark.parametrize("launcher", [FakeBehaviour(word_delay_s=0.1)], indirect=True)
def test_say_time_limit_grows_with_the_number_of_words(client: TestClient, started: dict, launcher) -> None:
    reply = client.post("/say", json={"text": SENTENCE}).json()

    assert reply["outcome"] == "finished"
    assert reply["spoken_until_word"] == "button"
    assert len(launcher.launched) == 1


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
def test_stop_speaking_interrupts_say_at_the_word_reached(client: TestClient, started: dict, launcher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)
    assert client.get("/status").json()["speaking"] is True

    stop = client.post("/stop-speaking").json()
    thread.join(5)

    assert stop == {"ok": True, "stopped": True, "speaking": False}
    assert reply["outcome"] == "interrupted"
    assert reply["spoken_until_word"] == "tip"
    assert reply["spoken_s"] == PAUSE_AFTER_WORDS * WORD_AUDIO_MS / 1000
    assert launcher.current.commands[-1] == "stop"


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=0)], indirect=True)
def test_say_stopped_before_first_word_reports_zero_seconds(client: TestClient, started: dict, launcher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    client.post("/stop-speaking")
    thread.join(5)

    assert reply["outcome"] == "interrupted"
    assert reply["spoken_until_word"] is None
    assert reply["spoken_s"] == 0.0


def test_stop_speaking_when_silent_reports_nothing_stopped(client: TestClient, started: dict, launcher) -> None:
    stop = client.post("/stop-speaking").json()

    assert stop == {"ok": True, "stopped": False, "speaking": False}
    assert launcher.current.commands == []


@pytest.mark.parametrize(
    "body",
    [
        {},
        {"text": ""},
        {"text": "   "},
        {"text": 42},
        {"text": "Hello", "voice": "Zira"},
    ],
)
def test_say_rejects_invalid_input(client: TestClient, started: dict, launcher, body: dict[str, Any]) -> None:
    response = client.post("/say", json=body)

    assert response.status_code == 422
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "INVALID_REQUEST"
    assert launcher.current.commands == []
