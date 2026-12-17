from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import HEARD_TEXT
from sounds import joined, quiet, speech
from speech_calls import say_in_background
from test_listen import listen, wait_for_whisper
from test_push_to_talk import TALKING_HOLD_S, real_time_microphone
from wait import wait_until

MID_SPEECH_S = 1.5
SPEECH_STILL_GOING = joined(quiet(0.51), speech(3.0), quiet(3.3))
SAY_WOULD_HAVE_SPOKEN_S = 0.3
SHORT_WAIT = {"say_wait_for_turn_s": 0.5}


def spoken_commands(launcher: FakeWorkerLauncher) -> list[str]:
    return [command for command in launcher.current.commands if command.startswith("speak")]


def turn_in_progress(client: TestClient) -> bool:
    return client.get("/status").json()["microphone"]["turn_in_progress"]


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_say_while_a_turn_is_being_heard_speaks_only_once_the_turn_has_ended(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    thread, reply = say_in_background(client, "Here is my answer")
    time.sleep(SAY_WOULD_HAVE_SPOKEN_S)
    sent_while_heard = spoken_commands(launcher)
    microphone.current.release.set()
    thread.join(5)
    heard = listen(client)

    assert sent_while_heard == []
    assert reply["outcome"] == "finished"
    assert reply["waited_s"] >= SAY_WOULD_HAVE_SPOKEN_S
    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT
    assert heard["ended"] == "silence"
    assert "interrupted" not in heard


@pytest.mark.parametrize("settings", [SHORT_WAIT], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_say_waits_no_longer_than_its_limit_then_speaks_while_the_turn_still_runs(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    reply = client.post("/say", json={"text": "Here is my answer"}).json()
    still_hearing = turn_in_progress(client)
    microphone.current.release.set()

    assert reply["outcome"] == "finished"
    assert SHORT_WAIT["say_wait_for_turn_s"] <= reply["waited_s"] < SHORT_WAIT["say_wait_for_turn_s"] + 0.5
    assert still_hearing is True
    assert len(spoken_commands(launcher)) == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_say_waiting_for_a_turn_when_the_voice_is_switched_off_answers_interrupted_and_is_never_sent(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    thread, reply = say_in_background(client, "Here is my answer")
    time.sleep(SAY_WOULD_HAVE_SPOKEN_S)

    client.post("/toggle", json={"on": False})
    microphone.current.release.set()
    thread.join(5)

    assert reply["outcome"] == "interrupted"
    assert reply["spoken_until_word"] is None
    assert "loudest_level" not in reply
    assert spoken_commands(launcher) == []


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_say_waiting_for_a_turn_when_a_start_comes_still_speaks_after_the_start_once_the_turn_ends(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    thread, reply = say_in_background(client, "Here is my answer")
    time.sleep(SAY_WOULD_HAVE_SPOKEN_S)

    client.post("/start")
    sent_after_the_start = spoken_commands(launcher)
    microphone.current.release.set()
    thread.join(5)

    assert sent_after_the_start == []
    assert reply["outcome"] == "finished"
    assert "waited_s" in reply
    assert len(spoken_commands(launcher)) == 1


def test_a_say_with_no_turn_being_heard_speaks_at_once_and_answers_without_waited_s(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    reply = client.post("/say", json={"text": "Hello there"}).json()

    assert reply["outcome"] == "finished"
    assert "waited_s" not in reply


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_say_while_the_push_to_talk_key_is_held_speaks_only_once_it_is_let_go(client: TestClient, talk_key: FakeKey, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    talk_key.hold()
    wait_until(lambda: turn_in_progress(client))

    thread, reply = say_in_background(client, "Here is my answer")
    time.sleep(TALKING_HOLD_S)
    sent_while_held = spoken_commands(launcher)
    talk_key.let_go()
    thread.join(5)
    heard = listen(client)

    assert sent_while_held == []
    assert reply["outcome"] == "finished"
    assert reply["waited_s"] >= TALKING_HOLD_S
    assert heard["ended"] == "key_released"
    assert "interrupted" not in heard
