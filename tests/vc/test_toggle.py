from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperLoader
from sounds import quiet
from speech_calls import SENTENCE, say_in_background
from test_barge_in import PAUSED_AT_A_WORD
from test_listen import ONE_TURN, REQUEST_ARRIVAL_S, listen, listen_in_background, wait_for_whisper
from wait import wait_until

MID_TURN_S = 1.2
EARLY_HOLD_S = 0.3


def switch_voice(client: TestClient, on: bool) -> dict:
    return client.post("/toggle", json={"on": on}).json()


def microphone_open(client: TestClient) -> bool:
    return client.get("/status").json()["microphone"]["open"]


def test_the_voice_is_off_when_vc_starts(client: TestClient) -> None:
    assert client.get("/status").json()["toggle_on"] is False


def test_switching_the_voice_off_answers_the_new_state_and_keeps_the_mode(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start", json={"mode": "continuous"})
    wait_until(lambda: microphone_open(client))

    body = switch_voice(client, False)
    status = client.get("/status").json()

    assert body == {"ok": True, "toggle_on": False, "listening": False}
    assert status["toggle_on"] is False
    assert status["state"] == "off"
    assert status["mode"] == "continuous"
    assert microphone.current.closed.wait(2)


def test_switching_the_voice_off_answers_a_waiting_listen_muted(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)
    thread, reply = listen_in_background(client, timeout_s=5.0)
    wait_until(lambda: client.get("/status").json()["state"] == "listening")

    switch_voice(client, False)
    thread.join(5)

    assert reply == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_switching_the_voice_off_stops_the_voice_at_once(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())

    switch_voice(client, False)
    thread.join(5)

    assert reply["outcome"] == "interrupted"
    assert "stop" in launcher.current.commands
    assert client.get("/status").json()["speaking"] is False


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=MID_TURN_S)], indirect=True)
def test_switching_the_voice_off_mid_turn_drops_the_turn_untranscribed(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    turn_running = client.get("/status").json()["microphone"]["turn_in_progress"]

    switch_voice(client, False)
    microphone.current.release.set()
    assert microphone.opened[0].closed.wait(2)
    switch_voice(client, True)
    body = listen(client, timeout_s=1.0)

    assert turn_running is True
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []


def test_switching_the_voice_on_opens_the_microphone_again(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_until(lambda: microphone_open(client))
    switch_voice(client, False)
    assert microphone.opened[0].closed.wait(2)

    body = switch_voice(client, True)
    wait_until(lambda: len(microphone.opened) == 2 and microphone_open(client))

    assert body == {"ok": True, "toggle_on": True, "listening": True}
    assert not microphone.current.closed.is_set()


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(quiet(1.0), hold_at_s=EARLY_HOLD_S)], indirect=True)
def test_off_and_on_before_the_microphone_is_read_again_still_close_and_reopen_it(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    switch_voice(client, False)
    switch_voice(client, True)
    microphone.opened[0].release.set()
    wait_until(lambda: len(microphone.opened) == 2)

    assert microphone.opened[0].closed.is_set()


def test_switching_the_voice_on_before_any_start_opens_the_microphone_in_continuous_mode(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    body = switch_voice(client, True)
    wait_until(lambda: microphone_open(client))
    status = client.get("/status").json()

    assert body == {"ok": True, "toggle_on": True, "listening": True}
    assert status["mode"] == "continuous"
    assert microphone.attempts == 1


def test_switching_the_voice_on_again_keeps_the_mode_of_the_last_start(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start", json={"mode": "continuous"})
    switch_voice(client, False)

    switch_voice(client, True)
    status = client.get("/status").json()

    assert status["toggle_on"] is True
    assert status["mode"] == "continuous"


def test_say_while_the_voice_is_off_answers_voice_off_without_speaking(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    switch_voice(client, False)

    body = client.post("/say", json={"text": "Hello"}).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "VOICE_OFF"
    assert launcher.current.commands == []


def test_listen_while_the_voice_is_off_answers_muted_at_once(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    switch_voice(client, False)
    assert microphone.current.closed.wait(2)

    began = time.monotonic()
    body = listen(client, timeout_s=5.0)
    took_s = time.monotonic() - began

    assert body == {"ok": True, "outcome": "muted"}
    assert took_s < 1.0
    assert len(microphone.opened) == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_listen_while_the_voice_is_off_first_returns_turns_already_heard_then_muted(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: whisper.pipeline.finished == 1)
    time.sleep(REQUEST_ARRIVAL_S)
    switch_voice(client, False)

    heard = listen(client, timeout_s=5.0)
    after = listen(client, timeout_s=5.0)

    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT
    assert after == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(unavailable=True)], indirect=True)
def test_listen_while_the_voice_is_off_answers_muted_rather_than_a_kept_microphone_failure(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: client.get("/status").json()["microphone"]["last_error"] is not None)
    time.sleep(REQUEST_ARRIVAL_S)
    switch_voice(client, False)

    body = listen(client, timeout_s=5.0)

    assert body == {"ok": True, "outcome": "muted"}
    assert microphone.attempts == 1


def test_a_start_switches_the_voice_on_again_and_opens_the_microphone(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    switch_voice(client, False)
    assert microphone.current.closed.wait(2)

    client.post("/start")
    wait_until(lambda: microphone_open(client))

    assert client.get("/status").json()["toggle_on"] is True


@pytest.mark.parametrize("body", [{}, {"on": "yes"}, {"on": True, "extra": 1}])
def test_toggle_rejects_a_body_without_a_boolean_on(client: TestClient, body: dict) -> None:
    response = client.post("/toggle", json=body)

    assert response.status_code == 422
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


OFF_ON_ROUNDS = 5
SLOW_BLOCK_S = 0.3


def test_an_on_arriving_while_an_off_is_still_blocking_speech_leaves_the_voice_able_to_speak(client: TestClient, started: dict) -> None:
    speech = client.app.state.speech_out
    block_new_speech = speech.block_new_speech
    blocking = threading.Event()

    def block_slowly() -> None:
        blocking.set()
        time.sleep(SLOW_BLOCK_S)
        block_new_speech()

    speech.block_new_speech = block_slowly
    outcomes = []
    for _ in range(OFF_ON_ROUNDS):
        blocking.clear()
        switching_off = threading.Thread(target=switch_voice, args=(client, False), daemon=True)
        switching_off.start()
        assert blocking.wait(5)
        switched_on = switch_voice(client, True)
        switching_off.join(5)
        said = client.post("/say", json={"text": "Hello"}).json()
        outcomes.append((switched_on["toggle_on"], said["outcome"]))

    assert outcomes == [(True, "finished")] * OFF_ON_ROUNDS


def test_a_takeover_finishing_after_a_voice_off_keeps_new_speech_blocked(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    speech = client.app.state.speech_out
    stop = speech.stop
    takeover_stopping = threading.Event()
    finish_takeover = threading.Event()
    calls = []

    def stop_held_the_first_time() -> bool:
        calls.append(True)
        if len(calls) == 1:
            takeover_stopping.set()
            finish_takeover.wait(5)
        return stop()

    speech.stop = stop_held_the_first_time
    taking_over = threading.Thread(target=client.post, args=("/start",), daemon=True)
    taking_over.start()
    assert takeover_stopping.wait(5)
    switch_voice(client, False)
    finish_takeover.set()
    taking_over.join(5)
    speech.stop = stop

    result = speech.speak("Too late")

    assert result.outcome == "interrupted"
    assert not any("Too late" in command for command in launcher.current.commands)


def test_switching_the_voice_on_while_it_is_on_does_not_lift_a_takeovers_block_before_its_stop_is_done(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    speech = client.app.state.speech_out
    stop = speech.stop
    takeover_stopping = threading.Event()
    finish_takeover = threading.Event()

    def stop_held() -> bool:
        takeover_stopping.set()
        finish_takeover.wait(5)
        return stop()

    speech.stop = stop_held
    taking_over = threading.Thread(target=client.post, args=("/start",), daemon=True)
    taking_over.start()
    assert takeover_stopping.wait(5)
    switched = switch_voice(client, True)
    during_the_stop = speech.speak("Earlier caller")
    finish_takeover.set()
    taking_over.join(5)
    speech.stop = stop

    assert switched["toggle_on"] is True
    assert during_the_stop.outcome == "interrupted"
    assert not any("Earlier caller" in command for command in launcher.current.commands)
