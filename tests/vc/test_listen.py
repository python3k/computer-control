from __future__ import annotations

import json
import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from sounds import LOOPING_TURN_JSON, at_level, joined, quiet, speech
from wait import wait_until

ONE_TURN = joined(quiet(0.51), speech(0.99), quiet(3.3))
QUIET_THEN_ONE_TURN = joined(quiet(1.5), speech(0.99), quiet(3.3))
REQUEST_ARRIVAL_S = 0.3
TWO_TURNS = joined(quiet(0.51), speech(0.99), quiet(3.3), speech(0.99), quiet(3.3))
LOOP_TEXT = json.loads(LOOPING_TURN_JSON.read_text(encoding="utf-8"))["text"]


def wait_for_whisper(client: TestClient) -> None:
    wait_until(lambda: client.get("/status").json()["speech_to_text"]["state"] == "ready")


def listen(client: TestClient, timeout_s: float = 5.0) -> dict[str, Any]:
    response = client.post("/listen", json={"timeout_s": timeout_s})
    return response.json()


def listen_in_background(client: TestClient, timeout_s: float) -> tuple[threading.Thread, dict[str, Any]]:
    reply: dict[str, Any] = {}

    def call_listen() -> None:
        reply.update(listen(client, timeout_s))

    thread = threading.Thread(target=call_listen, daemon=True)
    thread.start()
    return thread, reply


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_listen_returns_the_turn_once_three_seconds_of_quiet_end_it(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["ok"] is True
    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT
    assert body["unclear"] is False
    assert body["ended"] == "silence"
    assert 4.0 < body["audio_s"] < 6.0
    assert body["transcribe_s"] >= 0.0


def test_listen_times_out_when_nobody_speaks_and_the_microphone_stays_open(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)

    first = listen(client, timeout_s=0.3)
    second = listen(client, timeout_s=0.3)
    status = client.get("/status").json()

    assert first == {"ok": True, "outcome": "timeout"}
    assert second["outcome"] == "timeout"
    assert len(microphone.opened) == 1
    assert not microphone.current.closed.is_set()
    assert status["listening"] is True
    assert status["microphone"]["open"] is True


def test_the_microphone_is_closed_until_the_voice_is_started_and_opens_when_it_is(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    before = client.get("/status").json()

    client.post("/start")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is True)

    assert before["listening"] is False
    assert before["microphone"]["open"] is False
    assert microphone.attempts == 1
    assert client.get("/status").json()["listening"] is True


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(QUIET_THEN_ONE_TURN, hold_at_s=1.2)], indirect=True)
def test_words_spoken_between_two_listen_calls_are_not_lost(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    first = listen(client, timeout_s=0.3)
    microphone.current.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    second = listen(client, timeout_s=5.0)

    assert first["outcome"] == "timeout"
    assert second["outcome"] == "turn"
    assert second["text"] == HEARD_TEXT
    assert len(microphone.opened) == 1
    assert not microphone.current.closed.is_set()


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_load=True)], indirect=True)
def test_a_turn_heard_while_whisper_loads_is_transcribed_once_it_is_ready(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_until(lambda: bool(microphone.opened) and client.get("/status").json()["microphone"]["turn_in_progress"] is False and client.get("/status").json()["microphone"]["speech_threshold"] is not None)
    time.sleep(REQUEST_ARRIVAL_S)

    whisper.release.set()
    wait_for_whisper(client)
    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT


def test_status_shows_listening_while_a_listen_call_waits(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    thread, reply = listen_in_background(client, timeout_s=1.0)
    wait_until(lambda: client.get("/status").json()["microphone"]["speech_threshold"] is not None)

    status = client.get("/status").json()
    thread.join(5)

    assert status["listening"] is True
    assert status["microphone"]["open"] is True
    assert status["microphone"]["speech_threshold"] == 150
    assert reply["outcome"] == "timeout"


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=1.2)], indirect=True)
def test_a_turn_that_ends_after_listen_timed_out_is_kept_for_the_next_listen(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    first = listen(client, timeout_s=0.3)
    turn_running = client.get("/status").json()["microphone"]["turn_in_progress"]
    microphone.current.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    second = listen(client, timeout_s=5.0)

    assert first["outcome"] == "timeout"
    assert turn_running is True
    assert second["outcome"] == "turn"
    assert second["text"] == HEARD_TEXT
    assert len(microphone.opened) == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(TWO_TURNS)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(texts=("first turn", "second turn"), hold_transcribing=True)], indirect=True)
def test_unread_turns_queue_in_order_and_none_overwrites_another(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)

    waited = listen(client, timeout_s=0.5)
    whisper.release.set()
    wait_until(lambda: whisper.pipeline.finished == 2)
    first = listen(client)
    second = listen(client)

    assert waited["outcome"] == "timeout"
    assert [first["text"], second["text"]] == ["first turn", "second turn"]


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(texts=(LOOP_TEXT,))], indirect=True)
def test_a_looping_transcript_comes_back_unclear_with_its_text_kept(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["unclear"] is True
    assert body["text"] == LOOP_TEXT


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(texts=(LOOP_TEXT,))], indirect=True)
def test_a_looping_transcript_says_why_it_is_unclear(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["unclear_reason"] == "repetition"


THIN_TURN = joined(quiet(0.51), speech(0.6), quiet(3.3))


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(THIN_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(texts=("Thank you for your time.",))], indirect=True)
def test_a_stock_phrase_heard_in_a_thin_turn_comes_back_unclear_as_a_stock_phrase_with_its_text_kept(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["text"] == "Thank you for your time."
    assert body["unclear"] is True
    assert body["unclear_reason"] == "stock_phrase"


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_a_clear_turn_has_no_unclear_reason(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["unclear"] is False
    assert "unclear_reason" not in body


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(transcribe_error="decoder crashed")], indirect=True)
def test_a_whisper_failure_on_one_turn_answers_transcription_failed(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["ok"] is False
    assert body["error"]["code"] == "TRANSCRIPTION_FAILED"
    assert "decoder crashed" in body["error"]["message"]
    assert "say it again" in body["error"]["message"]


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(unavailable=True)], indirect=True)
def test_a_failure_nobody_waited_for_is_answered_by_the_next_listen_and_the_one_after_tries_again(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: microphone.attempts == 1)
    time.sleep(REQUEST_ARRIVAL_S)

    first = listen(client, timeout_s=5.0)
    attempts_after_first = microphone.attempts
    second = listen(client, timeout_s=5.0)
    status = client.get("/status").json()

    assert first["ok"] is False
    assert first["error"]["code"] == "MIC_NOT_AVAILABLE"
    assert "another app holds the microphone" in first["error"]["message"]
    assert attempts_after_first == 1
    assert second["error"]["code"] == "MIC_NOT_AVAILABLE"
    assert microphone.attempts == 2
    assert status["listening"] is False
    assert "another app" in status["microphone"]["last_error"]


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=1.2, fail_at_s=1.2)], indirect=True)
def test_a_microphone_failing_mid_turn_answers_mic_not_available_and_closes_it(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    thread, reply = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    microphone.current.release.set()
    thread.join(5)

    assert reply["error"]["code"] == "MIC_NOT_AVAILABLE"
    assert microphone.opened[0].closed.wait(2)


@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_load=True)], indirect=True)
def test_listen_while_whisper_is_loading_answers_engine_not_ready(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    body = listen(client, timeout_s=5.0)
    state = client.get("/status").json()["speech_to_text"]["state"]
    whisper.release.set()

    assert body["error"]["code"] == "ENGINE_NOT_READY"
    assert "loading" in body["error"]["message"]
    assert state == "loading"


@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(load_error="NPU compile failed")], indirect=True)
def test_listen_after_whisper_failed_to_load_answers_engine_not_ready_with_the_reason(client: TestClient, started: dict) -> None:
    wait_until(lambda: client.get("/status").json()["speech_to_text"]["state"] == "error")

    body = listen(client, timeout_s=5.0)

    assert body["error"]["code"] == "ENGINE_NOT_READY"
    assert "NPU compile failed" in body["error"]["message"]


@pytest.mark.parametrize("timeout_s", [0, -1, 601])
def test_listen_rejects_a_timeout_out_of_range(client: TestClient, started: dict, timeout_s: float) -> None:
    response = client.post("/listen", json={"timeout_s": timeout_s})

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(joined(quiet(0.51), at_level(12.0, 500)))], indirect=True)
def test_steady_noise_is_dropped_not_returned_as_a_turn_and_counted_in_status(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: client.get("/status").json()["microphone"]["noise_steps"] == 1)

    body = listen(client, timeout_s=0.5)
    status = client.get("/status").json()["microphone"]

    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []
    assert status["noise_steps"] == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, fail_at_s=1.2)], indirect=True)
def test_a_microphone_failure_while_nobody_listens_is_answered_by_the_next_listen(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: client.get("/status").json()["microphone"]["last_error"] is not None)
    time.sleep(REQUEST_ARRIVAL_S)

    body = listen(client, timeout_s=1.0)

    assert body["error"]["code"] == "MIC_NOT_AVAILABLE"
    assert microphone.attempts == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(TWO_TURNS)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_the_microphone_keeps_being_read_while_whisper_works_on_a_turn(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: whisper.pipeline.started.is_set())
    read_before = microphone.current.pieces_read

    time.sleep(REQUEST_ARRIVAL_S)
    read_after = microphone.current.pieces_read
    whisper.release.set()

    assert read_after - read_before > 50


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, failing_opens=1, hold_first_open=True)], indirect=True)
def test_a_failed_open_that_began_before_a_listen_does_not_fail_that_listen(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    assert microphone.first_open_entered.wait(5)
    thread, reply = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    microphone.release_first_open.set()
    thread.join(10)

    assert reply["outcome"] == "turn"
    assert reply["text"] == HEARD_TEXT
    assert microphone.attempts == 2


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(joined(quiet(0.51), speech(3.0), quiet(0.5), at_level(20.0, 500)))], indirect=True)
def test_speech_followed_by_steady_noise_is_returned_and_only_the_noise_is_dropped(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client, timeout_s=5.0)

    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT
    assert body["ended"] == "noise"
    assert body["audio_s"] >= 3.0
    assert client.get("/status").json()["microphone"]["noise_steps"] == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(failing_opens=1)], indirect=True)
def test_a_queued_failure_is_dropped_once_a_later_attempt_opens_the_microphone(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: microphone.attempts == 1)
    time.sleep(REQUEST_ARRIVAL_S)

    client.post("/toggle", json={"on": False})
    client.post("/toggle", json={"on": True})
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is True)
    time.sleep(REQUEST_ARRIVAL_S)
    body = listen(client, timeout_s=0.5)

    assert body == {"ok": True, "outcome": "timeout"}
    assert microphone.attempts == 2
