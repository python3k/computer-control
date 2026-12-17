from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fake_key import FakeKey
from fake_microphone import FakeMicrophoneOpener
from test_idle import SHORT_IDLE
from test_voice_key_toggles_the_microphone import real_time_microphone
from wait import wait_until


def off_reason(client: TestClient) -> str | None:
    return client.get("/status").json()["off_reason"]


def voice_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


def test_after_vc_starts_the_voice_is_off_for_start_up(client: TestClient) -> None:
    assert off_reason(client) == "start_up"


def test_a_start_clears_the_off_reason(client: TestClient) -> None:
    client.post("/start")

    assert off_reason(client) is None


def test_a_toggle_on_before_any_start_clears_start_up(client: TestClient) -> None:
    client.post("/toggle", json={"on": True})

    assert off_reason(client) is None


def test_a_toggle_off_is_reported_as_toggle_and_a_toggle_on_clears_it(client: TestClient, started: dict) -> None:
    client.post("/toggle", json={"on": False})
    after_off = off_reason(client)
    client.post("/toggle", json={"on": True})

    assert after_off == "toggle"
    assert off_reason(client) is None


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
def test_the_idle_end_is_reported_as_idle(client: TestClient, started: dict) -> None:
    wait_until(lambda: voice_on(client) is False)

    assert off_reason(client) == "idle"


@pytest.mark.parametrize("settings", [SHORT_IDLE], indirect=True)
def test_a_users_own_off_after_the_idle_end_is_reported_as_toggle_not_idle(client: TestClient, started: dict) -> None:
    wait_until(lambda: voice_on(client) is False)

    client.post("/toggle", json={"on": False})

    assert off_reason(client) == "toggle"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_the_voice_key_switching_it_off_is_reported_as_key_and_switching_it_on_clears_it(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    wait_until(lambda: voice_on(client) is False)
    after_off = off_reason(client)
    key.tap()
    wait_until(lambda: voice_on(client) is True)

    assert after_off == "key"
    assert off_reason(client) is None
