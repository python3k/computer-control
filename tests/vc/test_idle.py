from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import FakeWhisperBehaviour, FakeWhisperLoader
from speech_calls import SENTENCE, say_in_background
from test_barge_in import PAUSED_AT_A_WORD
from test_listen import ONE_TURN, listen, wait_for_whisper
from wait import wait_until

SHORT_IDLE = {"idle_s": 0.5}
LONGER_THAN_IDLE_S = 1.5
MID_TURN_S = 1.2


def start_when_ready(client: TestClient) -> None:
    wait_for_whisper(client)
    client.post("/start")


def voice_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
def test_with_no_activity_the_voice_switches_off_by_itself_and_the_microphone_closes(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    start_when_ready(client)
    wait_until(lambda: bool(microphone.opened))

    wait_until(lambda: voice_on(client) is False)
    body = listen(client)
    said = client.post("/say", json={"text": "Hello"}).json()
    status = client.get("/status").json()

    assert microphone.current.closed.wait(2)
    assert status["listening"] is False
    assert status["state"] == "off"
    assert body == {"ok": True, "outcome": "muted"}
    assert said["error"]["code"] == "VOICE_OFF"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_the_idle_end_keeps_the_unread_turns_as_a_toggle_off_does(client: TestClient, whisper: FakeWhisperLoader) -> None:
    start_when_ready(client)
    wait_until(lambda: whisper.pipeline is not None and whisper.pipeline.finished == 1)

    wait_until(lambda: voice_on(client) is False)
    heard = listen(client)

    assert heard["outcome"] == "turn"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
def test_a_waiting_listen_keeps_the_voice_on(client: TestClient) -> None:
    start_when_ready(client)

    body = listen(client, timeout_s=LONGER_THAN_IDLE_S)

    assert body == {"ok": True, "outcome": "timeout"}
    assert voice_on(client) is True


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_speech_playing_keeps_the_voice_on(client: TestClient, launcher: FakeWorkerLauncher) -> None:
    start_when_ready(client)
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())

    time.sleep(LONGER_THAN_IDLE_S)
    still_on = voice_on(client)
    launcher.current.release()
    thread.join(5)

    assert still_on is True
    assert reply["outcome"] == "finished"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=MID_TURN_S)], indirect=True)
def test_a_turn_being_heard_keeps_the_voice_on(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    start_when_ready(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    time.sleep(LONGER_THAN_IDLE_S)
    status = client.get("/status").json()
    microphone.current.release.set()

    assert status["toggle_on"] is True
    assert status["state"] == "hearing"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_turn_being_transcribed_keeps_the_voice_on(client: TestClient, whisper: FakeWhisperLoader) -> None:
    start_when_ready(client)
    wait_until(lambda: whisper.pipeline is not None and whisper.pipeline.started.is_set())

    time.sleep(LONGER_THAN_IDLE_S)
    status = client.get("/status").json()
    whisper.release.set()

    assert status["toggle_on"] is True
    assert status["state"] == "transcribing"


def test_status_shows_seconds_idle_while_the_voice_is_on_and_none_while_it_is_off(client: TestClient) -> None:
    before = client.get("/status").json()
    client.post("/start")

    while_on = client.get("/status").json()

    assert before["idle_s"] is None
    assert 0.0 <= while_on["idle_s"] < 1.0
