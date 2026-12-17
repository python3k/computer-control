from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from test_voice_key_toggles_the_microphone import real_time_microphone
from wait import wait_until

ONE_SECOND_IDLE = {"idle_s": 1.0}
LONGER_THAN_IDLE_S = 2.5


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
def test_a_call_muted_by_the_key_never_ends_on_its_own(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    mute_with_the_key(client, key)

    time.sleep(LONGER_THAN_IDLE_S)

    muted = status(client)
    assert muted["toggle_on"] is False
    assert muted["enabled_by_caller"] is True
    assert muted["off_reason"] == "key"
    assert spoken_lines(launcher) == []


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_an_idle_open_call_mutes_like_the_key_and_the_key_unmutes_it(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])

    wait_until(lambda: status(client)["toggle_on"] is False)
    closed = microphone.current.closed.wait(2)
    auto_muted = status(client)
    light_when_muted = key.light_on
    time.sleep(GESTURE_SETTLE_S)
    key.tap()
    wait_until(lambda: len(microphone.opened) == 2)

    assert auto_muted["off_reason"] == "key"
    assert auto_muted["enabled_by_caller"] is True
    assert auto_muted["microphone"]["open"] is False
    assert closed is True
    assert light_when_muted is False
    assert spoken_lines(launcher) == []
    assert status(client)["enabled_by_caller"] is True


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
def test_vc_may_still_speak_in_an_auto_muted_call(client: TestClient) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["toggle_on"] is False)

    said = client.post("/say", json={"text": "Hello"}).json()

    assert said["ok"] is True
