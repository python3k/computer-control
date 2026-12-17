from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_whisper import FakeWhisperLoader
from test_idle import SHORT_IDLE
from test_listen import listen, wait_for_whisper
from test_push_to_talk import MID_SPEECH_S, SPEECH_STILL_GOING, real_time_microphone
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
def test_the_idle_end_switches_the_light_off(client: TestClient, key: FakeKey) -> None:
    client.post("/start")

    wait_until(lambda: status(client)["toggle_on"] is False)

    assert status(client)["off_reason"] == "idle"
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
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_in_push_to_talk_mode_leaves_the_voice_on_and_the_light_as_the_user_set_it(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])

    key.tap()
    time.sleep(GESTURE_SETTLE_S)

    assert status(client)["toggle_on"] is True
    assert key.light_on is True
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey(light_on=True)], indirect=True)
def test_a_push_to_talk_start_finding_the_light_on_switches_it_off_with_one_press(client: TestClient, key: FakeKey) -> None:
    wait_until(lambda: key.light_on is False)
    presses_at_vc_start = key.vc_presses
    key.light_on = True

    client.post("/start", json={"mode": "ptt"})
    time.sleep(GESTURE_SETTLE_S)

    assert presses_at_vc_start == 1
    assert key.light_on is False
    assert key.vc_presses == 2
    assert status(client)["toggle_on"] is True


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_a_push_to_talk_start_finding_the_light_off_presses_nothing_and_a_second_start_presses_nothing(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "ptt"})
    light_after_first_start = key.light_on
    client.post("/start", json={"mode": "ptt"})
    time.sleep(GESTURE_SETTLE_S)

    assert light_after_first_start is False
    assert key.light_on is False
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_second_push_to_talk_start_switches_off_a_light_the_user_switched_on_in_the_call_with_one_press(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])
    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    light_after_user_press = key.light_on
    presses_after_user_press = key.vc_presses

    client.post("/start", json={"mode": "ptt"})
    time.sleep(GESTURE_SETTLE_S)

    assert light_after_user_press is True
    assert presses_after_user_press == 0
    assert key.light_on is False
    assert key.vc_presses == 1
    assert status(client)["toggle_on"] is True


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_switching_from_continuous_to_push_to_talk_switches_the_light_off_and_back_switches_it_on(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "continuous"})
    light_in_continuous = key.light_on
    client.post("/start", json={"mode": "ptt"})
    light_in_push_to_talk = key.light_on
    presses_into_push_to_talk = key.vc_presses
    client.post("/start", json={"mode": "continuous"})
    time.sleep(GESTURE_SETTLE_S)

    assert light_in_continuous is True
    assert light_in_push_to_talk is False
    assert presses_into_push_to_talk == 2
    assert key.light_on is True
    assert key.vc_presses == 3


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_toggling_the_voice_off_and_on_in_push_to_talk_mode_never_presses_the_key(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])
    key.light_on = True

    client.post("/toggle", json={"on": False})
    light_after_off = key.light_on
    client.post("/toggle", json={"on": True})
    time.sleep(GESTURE_SETTLE_S)

    assert light_after_off is True
    assert key.light_on is True
    assert key.vc_presses == 0
    assert status(client)["toggle_on"] is True
    assert status(client)["mode"] == "ptt"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_idle_end_of_a_push_to_talk_call_leaves_the_light_alone(client: TestClient, key: FakeKey) -> None:
    client.post("/start", json={"mode": "ptt"})
    key.light_on = True

    wait_until(lambda: status(client)["toggle_on"] is False)
    time.sleep(GESTURE_SETTLE_S)

    assert status(client)["off_reason"] == "idle"
    assert key.light_on is True
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_after_a_push_to_talk_call_is_switched_off_a_press_stays_as_the_user_made_it_until_a_continuous_start(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])
    client.post("/toggle", json={"on": False})
    assert microphone.current.closed.wait(2)

    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    after_press = status(client)
    light_after_press = key.light_on
    presses_after_press = key.vc_presses
    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    light_after_second_press = key.light_on
    microphones_opened_before_the_continuous_start = len(microphone.opened)
    client.post("/start", json={"mode": "continuous"})
    time.sleep(GESTURE_SETTLE_S)

    assert after_press["toggle_on"] is False
    assert after_press["off_reason"] == "toggle"
    assert after_press["microphone"]["open"] is False
    assert microphones_opened_before_the_continuous_start == 1
    assert light_after_press is True
    assert presses_after_press == 0
    assert light_after_second_press is False
    assert key.light_on is True
    assert key.vc_presses == 1


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_after_the_idle_end_of_a_push_to_talk_call_a_press_stays_as_the_user_made_it_until_a_continuous_start(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: bool(microphone.opened))
    wait_until(lambda: status(client)["toggle_on"] is False)
    assert microphone.current.closed.wait(2)

    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    after_press = status(client)
    light_after_press = key.light_on
    presses_after_press = key.vc_presses
    microphones_opened_before_the_continuous_start = len(microphone.opened)
    client.post("/start", json={"mode": "continuous"})
    light_after_continuous_start = key.light_on

    assert after_press["toggle_on"] is False
    assert after_press["enabled_by_caller"] is False
    assert after_press["off_reason"] == "idle"
    assert after_press["microphone"]["open"] is False
    assert microphones_opened_before_the_continuous_start == 1
    assert light_after_press is True
    assert presses_after_press == 0
    assert light_after_continuous_start is True
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_push_to_talk_hold_on_shift_leaves_the_voice_key_s_light_alone(client: TestClient, key: FakeKey, talk_key: FakeKey) -> None:
    wait_for_whisper(client)
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])
    key.light_on = True

    talk_key.tap(held_s=0.6)
    heard = listen(client)
    time.sleep(GESTURE_SETTLE_S)

    assert heard["ended"] == "key_released"
    assert key.light_on is True
    assert key.vc_presses == 0
    assert status(client)["toggle_on"] is True


@pytest.mark.parametrize("key", [FakeKey(light_on=True, **VISIBLE_VC_PRESS)], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_vc_s_own_press_at_a_push_to_talk_start_records_nothing_and_switches_nothing(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: key.light_on is False and not key.is_down())
    time.sleep(GESTURE_SETTLE_S)
    key.light_on = True
    client.post("/start", json={"mode": "ptt"})
    wait_until(lambda: status(client)["microphone"]["open"])
    wait_until(lambda: not key.is_down())

    body = listen(client, timeout_s=1.0)
    after = status(client)

    assert key.vc_presses == 2
    assert key.light_on is False
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []
    assert after["toggle_on"] is True
    assert after["off_reason"] is None


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_status_shows_whether_the_voice_key_s_light_is_on(client: TestClient, key: FakeKey) -> None:
    before = status(client)["voice_key"]["light"]
    client.post("/start")

    assert before is False
    assert status(client)["voice_key"]["light"] is True
