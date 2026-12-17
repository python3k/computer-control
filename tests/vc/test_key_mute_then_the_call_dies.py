from __future__ import annotations

import logging
import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeBehaviour, FakeWorkerLauncher
from test_voice_key_toggles_the_microphone import real_time_microphone
from computer_controller.api.vc import CALL_ENDED_LINE, CALL_ENDED_LINE_LIMIT_S
from wait import wait_until

ONE_SECOND_IDLE = {"idle_s": 1.0}
LONGER_THAN_IDLE_S = 2.0
KNOCK_EVERY_S = 0.3
HUNG_WORKER = FakeBehaviour(never_ends=True)
WORKER_REFUSING_SPEECH = FakeBehaviour(send_fails_on=frozenset({"speak"}))
CUT_OFF_MARGIN_S = 1.0


def status(client: TestClient) -> dict:
    return client.get("/status").json()


def spoken_lines(launcher: FakeWorkerLauncher) -> list[str]:
    return [command.split(" ", 2)[2] for command in launcher.current.commands if command.startswith("speak ")]


def mute_with_the_key(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_call_muted_by_the_key_with_no_listen_or_say_ends_says_so_once_and_the_key_no_longer_unmutes(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    mute_with_the_key(client, key)

    wait_until(lambda: status(client)["enabled_by_caller"] is False)
    wait_until(lambda: CALL_ENDED_LINE in spoken_lines(launcher))
    time.sleep(GESTURE_SETTLE_S)
    key.tap()
    time.sleep(GESTURE_SETTLE_S)

    after_press = status(client)
    assert after_press["toggle_on"] is False
    assert after_press["enabled_by_caller"] is False
    assert after_press["off_reason"] == "key"
    assert key.light_on is False
    assert spoken_lines(launcher) == [CALL_ENDED_LINE]
    assert len(microphone.opened) <= 1


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("knock", ["listen", "say"])
def test_a_listen_or_say_while_muted_by_the_key_keeps_the_call(client: TestClient, key: FakeKey, launcher: FakeWorkerLauncher, knock: str) -> None:
    mute_with_the_key(client, key)

    knocking_until = time.monotonic() + LONGER_THAN_IDLE_S
    while time.monotonic() < knocking_until:
        if knock == "listen":
            client.post("/listen")
        else:
            client.post("/say", json={"text": "Hello"})
        time.sleep(KNOCK_EVERY_S)
    kept_while_knocking = status(client)["enabled_by_caller"]
    wait_until(lambda: status(client)["enabled_by_caller"] is False)

    assert kept_while_knocking is True
    assert status(client)["off_reason"] == "key"


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_reading_the_status_while_muted_by_the_key_does_not_keep_the_call(client: TestClient, key: FakeKey) -> None:
    mute_with_the_key(client, key)
    muted_at = time.monotonic()

    wait_until(lambda: status(client)["enabled_by_caller"] is False)

    assert time.monotonic() - muted_at < LONGER_THAN_IDLE_S


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
def test_the_idle_end_while_the_voice_is_on_says_nothing(client: TestClient, launcher: FakeWorkerLauncher) -> None:
    client.post("/start")

    wait_until(lambda: status(client)["toggle_on"] is False)
    time.sleep(GESTURE_SETTLE_S)

    assert status(client)["off_reason"] == "idle"
    assert spoken_lines(launcher) == []


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("launcher", [HUNG_WORKER], indirect=True)
def test_a_start_during_a_hung_closing_line_waits_until_the_line_is_cut_off_and_no_longer(client: TestClient, key: FakeKey, launcher: FakeWorkerLauncher) -> None:
    mute_with_the_key(client, key)
    wait_until(lambda: CALL_ENDED_LINE in spoken_lines(launcher))
    speech = client.app.state.speech_out

    asked_at = time.monotonic()
    answer = client.post("/start").json()
    waited_s = time.monotonic() - asked_at
    speaking_when_the_start_answered = speech.speaking

    assert answer["toggle_on"] is True
    assert speaking_when_the_start_answered is False
    assert waited_s < CALL_ENDED_LINE_LIMIT_S + CUT_OFF_MARGIN_S


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("launcher", [HUNG_WORKER], indirect=True)
def test_the_call_is_disarmed_and_the_light_off_before_the_closing_line_is_spoken(client: TestClient, key: FakeKey, launcher: FakeWorkerLauncher) -> None:
    mute_with_the_key(client, key)
    wait_until(lambda: CALL_ENDED_LINE in spoken_lines(launcher))

    while_the_line_plays = status(client)
    light_while_the_line_plays = key.light_on

    assert while_the_line_plays["enabled_by_caller"] is False
    assert while_the_line_plays["off_reason"] == "key"
    assert light_while_the_line_plays is False


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("launcher", [WORKER_REFUSING_SPEECH], indirect=True)
def test_a_worker_refusing_the_closing_line_still_ends_the_call_and_is_only_logged(client: TestClient, key: FakeKey, caplog: pytest.LogCaptureFixture) -> None:
    caplog.set_level(logging.WARNING)
    mute_with_the_key(client, key)

    wait_until(lambda: "could not be spoken" in caplog.text)

    assert status(client)["enabled_by_caller"] is False
    assert "The idle check failed" not in caplog.text
