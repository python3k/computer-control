from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_whisper import FakeWhisperLoader
from test_idle import SHORT_IDLE
from test_listen import listen, wait_for_whisper
from test_voice_key_toggles_the_microphone import MID_SPEECH_S, SPEECH_STILL_GOING, real_time_microphone
from wait import wait_until

VISIBLE_VC_PRESS = {"vc_press_down_s": 0.03}


def status(client: TestClient) -> dict:
    return client.get("/status").json()


@pytest.mark.parametrize("key", [FakeKey(light_on=True, **VISIBLE_VC_PRESS)], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_vc_starting_with_the_light_on_keeps_the_voice_off_and_switches_the_light_off(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    wait_until(lambda: key.light_on is False)
    time.sleep(GESTURE_SETTLE_S)

    started = status(client)

    assert started["toggle_on"] is False
    assert started["enabled_by_caller"] is False
    assert started["off_reason"] == "start_up"
    assert started["microphone"]["open"] is False
    assert microphone.attempts == 0
    assert key.vc_presses == 1


@pytest.mark.parametrize("key", [FakeKey(light_on=False)], indirect=True)
def test_vc_starting_with_the_light_off_keeps_the_voice_off_and_the_light_as_it_is(client: TestClient, key: FakeKey) -> None:
    started = status(client)

    assert started["toggle_on"] is False
    assert started["off_reason"] == "start_up"
    assert key.light_on is False
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey(**VISIBLE_VC_PRESS)], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_switching_the_voice_through_the_api_sets_the_light_to_match_and_vc_s_own_press_switches_nothing_back(client: TestClient, key: FakeKey) -> None:
    client.post("/toggle", json={"on": True})
    light_after_on = key.light_on
    time.sleep(GESTURE_SETTLE_S)
    on_after_settling = status(client)["toggle_on"]
    client.post("/toggle", json={"on": False})
    light_after_off = key.light_on
    time.sleep(GESTURE_SETTLE_S)

    assert light_after_on is True
    assert on_after_settling is True
    assert light_after_off is False
    assert status(client)["toggle_on"] is False
    assert key.vc_presses == 2


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_a_start_switches_the_light_on_and_a_second_start_presses_nothing(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    client.post("/start", json={"mode": "continuous"})

    assert key.light_on is True
    assert key.vc_presses == 1


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_auto_mute_switches_the_light_off(client: TestClient, key: FakeKey) -> None:
    client.post("/start")

    wait_until(lambda: status(client)["toggle_on"] is False)

    assert status(client)["off_reason"] == "key"
    assert key.light_on is False


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_that_switches_the_voice_leaves_the_light_as_the_user_set_it(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])

    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is False)
    time.sleep(GESTURE_SETTLE_S)

    assert key.light_on is False
    assert key.vc_presses == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_mute_press_that_sends_a_turn_being_heard_leaves_the_light_off_as_the_user_set_it(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is False)
    microphone.current.release.set()
    time.sleep(GESTURE_SETTLE_S)
    sent = listen(client)

    assert sent["ended"] == "key"
    assert key.light_on is False
    assert key.vc_presses == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_holding_the_key_in_continuous_mode_mutes_and_leaves_the_light_off_as_the_user_set_it(client: TestClient, key: FakeKey) -> None:
    client.post("/start")

    key.tap(held_s=0.8)
    wait_until(lambda: status(client)["toggle_on"] is False)
    time.sleep(GESTURE_SETTLE_S)

    assert key.light_on is False
    assert key.vc_presses == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_status_shows_whether_the_voice_key_s_light_is_on(client: TestClient, key: FakeKey) -> None:
    before = status(client)["voice_key"]["light"]
    client.post("/start")

    assert before is False
    assert status(client)["voice_key"]["light"] is True
