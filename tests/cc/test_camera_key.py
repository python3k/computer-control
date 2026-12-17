from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from computer_controller.modules.cc.hotkey import CameraKey, resolve_camera_key
from .fake_key import FakeKey, SteppedKey
from .wait import wait_until


def test_the_default_camera_key_is_scroll_lock() -> None:
    key = resolve_camera_key("scrolllock")

    assert key.name == "scrolllock"
    assert key.code == 0x91


@pytest.mark.parametrize("setting", ["capslock", "lshift", "0x14", "0xa0", "0x11", "0xa2", "0xa3"])
def test_keys_vc_or_dc_use_are_refused(setting: str) -> None:
    with pytest.raises(ValueError):
        resolve_camera_key(setting)


def test_an_unknown_key_name_is_refused() -> None:
    with pytest.raises(ValueError):
        resolve_camera_key("spacebar")


@pytest.mark.parametrize("key", [FakeKey(light_on=True)], indirect=True)
def test_at_start_cc_switches_a_lit_key_off_to_match_camera_mode(client: TestClient, key: FakeKey) -> None:
    assert wait_until(lambda: key.light_on is False)

    status = client.get("/status").json()

    assert key.cc_presses == 1
    assert status["camera_key"]["name"] == "scrolllock"
    assert status["camera_key"]["light"] is False


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_key_does_nothing_before_camera_mode_was_started(client: TestClient, key: FakeKey) -> None:
    key.tap()

    assert wait_until(lambda: key.cc_presses == 1)
    status = client.get("/status").json()

    assert status["toggle_on"] is False
    assert status["off_reason"] == "start_up"
    assert key.light_on is False


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_key_switches_camera_mode_off_and_on_after_a_start(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    assert wait_until(lambda: key.light_on is True)

    key.tap()
    assert wait_until(lambda: client.get("/status").json()["toggle_on"] is False)
    off_status = client.get("/status").json()
    refused = client.post("/snapshot").json()
    key.tap()
    assert wait_until(lambda: client.get("/status").json()["toggle_on"] is True)

    assert off_status["off_reason"] == "key"
    assert off_status["enabled_by_caller"] is True
    assert refused["error"]["code"] == "CAMERA_MODE_OFF"
    assert key.light_on is True
    assert key.cc_presses == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_the_key_does_nothing_after_a_toggle_off(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    client.post("/toggle", json={"on": False})
    assert wait_until(lambda: key.light_on is False)
    presses_before = key.cc_presses

    key.tap()
    assert wait_until(lambda: key.cc_presses == presses_before + 1)

    assert client.get("/status").json()["toggle_on"] is False
    assert key.light_on is False


def test_cc_never_presses_the_key_while_it_reads_down() -> None:
    state = SteppedKey()
    gestures: list[str] = []
    camera_key = CameraKey(resolve_camera_key("scrolllock"), state, gestures.append)
    state.user_presses()
    camera_key.poll_once()

    camera_key.show_on_light(False)
    presses_while_down = state.cc_presses
    state.user_lets_go()
    camera_key.poll_once()

    assert presses_while_down == 0
    assert gestures == ["tap"]
