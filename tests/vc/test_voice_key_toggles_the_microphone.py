from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fake_key import FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from sounds import joined, quiet, speech
from test_listen import ONE_TURN, REQUEST_ARRIVAL_S, listen, listen_in_background, wait_for_whisper
from computer_controller.modules.vc.hotkey import TAP_S
from computer_controller.modules.vc.mic import PIECE_SAMPLES
from wait import wait_until

REAL_TIME_PIECE_S = 0.03
AT_ONCE_S = 0.3
MID_SPEECH_S = 1.5
SPEECH_STILL_GOING = joined(quiet(0.51), speech(3.0), quiet(3.3))


def real_time_microphone() -> FakeMicrophoneOpener:
    return FakeMicrophoneOpener(piece_pause_s=REAL_TIME_PIECE_S)


def start_voice(client: TestClient, mode: str) -> dict:
    return client.post("/start", json={"mode": mode}).json()


def toggle_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_in_continuous_mode_switches_the_voice_off_and_the_next_press_on(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    closed = microphone.current.closed.wait(2)
    key.tap()
    wait_until(lambda: toggle_on(client) is True)

    assert closed is True
    wait_until(lambda: len(microphone.opened) == 2)


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_with_no_turn_being_heard_switches_the_voice_at_once_on_release(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    released_at = time.monotonic()
    wait_until(lambda: toggle_on(client) is False)
    switched_after_s = time.monotonic() - released_at

    assert switched_after_s < AT_ONCE_S


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_mute_press_while_a_turn_is_being_heard_sends_the_words_so_far_as_a_turn_and_mutes(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    hearing = client.get("/status").json()["microphone"]["turn_in_progress"]
    thread, sent = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    microphone.current.release.set()
    thread.join(10)
    after_the_mute = listen(client)
    muted = client.get("/status").json()

    assert hearing is True
    assert sent["outcome"] == "turn"
    assert sent["ended"] == "key"
    assert sent["text"] == HEARD_TEXT
    assert sent["audio_s"] <= MID_SPEECH_S + 2 * PIECE_SAMPLES / 16000
    assert after_the_mute["outcome"] == "muted"
    assert microphone.current.closed.is_set()
    assert (muted["off_reason"], muted["enabled_by_caller"]) == ("key", True)
    assert len(whisper.pipeline.calls) == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_mute_press_with_no_turn_being_heard_answers_a_waiting_listen_muted(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    thread, waiting = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    key.tap()
    thread.join(10)

    assert waiting["outcome"] == "muted"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_mute_press_while_the_last_turn_is_transcribed_answers_the_waiting_listen_that_turn_and_the_next_listen_muted(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    thread, waiting = listen_in_background(client, timeout_s=5.0)
    wait_until(lambda: whisper.pipeline.started.is_set())
    time.sleep(REQUEST_ARRIVAL_S)
    hearing = client.get("/status").json()["microphone"]["turn_in_progress"]

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    whisper.release.set()
    thread.join(10)
    after_the_mute = listen(client)

    assert hearing is False
    assert waiting["outcome"] == "turn"
    assert waiting["text"] == HEARD_TEXT
    assert waiting["ended"] == "silence"
    assert after_the_mute == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_holding_caps_lock_in_continuous_mode_mutes_like_a_press(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")

    key.tap(held_s=0.8)
    wait_until(lambda: toggle_on(client) is False)

    assert client.get("/status").json()["off_reason"] == "key"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_a_double_tap_in_continuous_mode_is_two_presses(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")

    key.tap()
    first_released_at = time.monotonic()
    wait_until(lambda: toggle_on(client) is False)
    key.hold()
    second_pressed_after_s = time.monotonic() - first_released_at
    time.sleep(0.1)
    key.let_go()
    wait_until(lambda: toggle_on(client) is True)

    assert second_pressed_after_s < TAP_S




@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_status_shows_the_voice_key_and_whether_it_is_down(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")
    released = client.get("/status").json()

    key.hold()
    wait_until(lambda: client.get("/status").json()["voice_key"]["down"] is True)
    key.let_go()

    assert released["voice_key"]["name"] == "capslock"
    assert released["voice_key"]["down"] is False
    assert released["mode"] == "continuous"
    assert released["ptt_key"] is None


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_without_a_key_source_no_key_is_read_and_a_start_listens_until_silence(client: TestClient) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")

    body = listen(client)
    status = client.get("/status").json()
    thread_names = [thread.name for thread in threading.enumerate()]

    assert status["voice_key"] is None
    assert "voice-key" not in thread_names
    assert body["ended"] == "silence"
