from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from test_idle import SHORT_IDLE
from test_voice_key_toggles_the_microphone import real_time_microphone
from wait import wait_until


def status(client: TestClient) -> dict:
    return client.get("/status").json()


def tap_and_settle(key: FakeKey) -> None:
    key.tap()
    time.sleep(GESTURE_SETTLE_S)


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_before_any_start_leaves_the_voice_off_the_microphone_closed_and_puts_the_light_back(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    tap_and_settle(key)

    after_press = status(client)

    assert after_press["toggle_on"] is False
    assert after_press["enabled_by_caller"] is False
    assert after_press["off_reason"] == "start_up"
    assert after_press["microphone"]["open"] is False
    assert microphone.attempts == 0
    assert key.light_on is False
    assert key.vc_presses == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_after_a_toggle_off_leaves_the_voice_off_and_the_microphone_closed(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    client.post("/toggle", json={"on": False})
    assert microphone.current.closed.wait(2)

    tap_and_settle(key)

    after_press = status(client)
    assert after_press["toggle_on"] is False
    assert after_press["enabled_by_caller"] is False
    assert after_press["off_reason"] == "toggle"
    assert after_press["microphone"]["open"] is False
    assert len(microphone.opened) == 1
    assert key.light_on is False
    assert key.vc_presses == 3


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_after_the_idle_end_leaves_the_voice_off_and_the_microphone_closed(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: bool(microphone.opened))
    wait_until(lambda: status(client)["toggle_on"] is False)
    assert microphone.current.closed.wait(2)

    tap_and_settle(key)

    after_press = status(client)
    assert after_press["toggle_on"] is False
    assert after_press["enabled_by_caller"] is False
    assert after_press["off_reason"] == "idle"
    assert after_press["microphone"]["open"] is False
    assert len(microphone.opened) == 1
    assert key.light_on is False


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_toggle_on_after_the_idle_end_lets_the_key_mute_again(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["toggle_on"] is False)

    client.post("/toggle", json={"on": True})
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")

    assert status(client)["enabled_by_caller"] is True


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_inside_a_started_call_the_key_mutes_and_unmutes_and_the_call_stays_enabled(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])

    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is False)
    muted = status(client)
    closed = microphone.current.closed.wait(2)
    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is True)
    wait_until(lambda: len(microphone.opened) == 2)

    assert closed is True
    assert muted["off_reason"] == "key"
    assert muted["enabled_by_caller"] is True
    assert status(client)["enabled_by_caller"] is True


def test_the_call_is_enabled_by_a_start_and_a_toggle_on_and_no_longer_by_a_toggle_off(client: TestClient) -> None:
    before = status(client)["enabled_by_caller"]
    client.post("/start")
    after_start = status(client)["enabled_by_caller"]
    client.post("/toggle", json={"on": False})
    after_off = status(client)["enabled_by_caller"]
    client.post("/toggle", json={"on": True})

    assert before is False
    assert after_start is True
    assert after_off is False
    assert status(client)["enabled_by_caller"] is True
