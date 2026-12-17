from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey, SteppedKey
from computer_controller.modules.vc.hotkey import POLL_S, Gesture, VoiceKey, resolve_voice_key
from wait import wait_until


class SteppedClock:
    def __init__(self) -> None:
        self.now = 0.0

    def __call__(self) -> float:
        return self.now


def voice_key_on(key: SteppedKey, clock: SteppedClock, gestures: list[Gesture]) -> VoiceKey:
    return VoiceKey(resolve_voice_key("capslock"), key, gestures.append, clock=clock)


def poll_from_to(voice_key: VoiceKey, clock: SteppedClock, from_s: float, to_s: float) -> None:
    steps = round((to_s - from_s) / POLL_S)
    for step in range(steps + 1):
        clock.now = round(from_s + step * POLL_S, 3)
        voice_key._poll_once()


def test_vc_does_not_press_while_the_user_holds_the_key_so_one_user_press_stays_one_tap() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(light_on=True)
    voice_key = voice_key_on(key, clock, gestures)

    key.user_presses()
    poll_from_to(voice_key, clock, 0.0, 0.09)
    clock.now = 0.1
    voice_key.show_on_light(True)
    poll_from_to(voice_key, clock, 0.105, 0.24)
    key.user_lets_go()
    poll_from_to(voice_key, clock, 0.255, 0.6)

    assert gestures == ["tap"]
    assert key.vc_presses == 0


def test_a_user_tap_right_after_vc_s_own_press_is_still_a_tap() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(light_on=False)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    key.user_presses()
    poll_from_to(voice_key, clock, 0.015, 0.06)
    key.user_lets_go()
    poll_from_to(voice_key, clock, 0.075, 0.6)

    assert key.vc_presses == 1
    assert gestures == ["tap"]


def test_vc_s_own_press_seen_down_reads_up_in_status_and_the_user_s_next_press_reads_down() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(vc_press_visible=True)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    poll_from_to(voice_key, clock, 0.015, 0.015)
    read_during_vc_press = voice_key.status()["down"]
    key.vc_press_lets_go()
    poll_from_to(voice_key, clock, 0.03, 0.03)
    key.user_presses()
    poll_from_to(voice_key, clock, 0.1, 0.1)

    assert read_during_vc_press is False
    assert voice_key.status()["down"] is True
    assert gestures == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_a_start_during_a_user_s_press_leaves_the_light_to_that_press_s_release(client: TestClient, key: FakeKey) -> None:
    client.post("/start")
    time.sleep(GESTURE_SETTLE_S)
    key.hold()
    wait_until(lambda: client.get("/status").json()["voice_key"]["down"])

    client.post("/start")
    time.sleep(0.1)
    key.let_go()
    wait_until(lambda: client.get("/status").json()["off_reason"] == "key")
    time.sleep(GESTURE_SETTLE_S)

    assert client.get("/status").json()["toggle_on"] is False
    assert key.light_on is False
    assert key.vc_presses == 1


def test_a_user_s_press_held_past_vc_s_own_press_is_timed_from_when_it_was_first_seen_down() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(light_on=False)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    key.user_presses()
    poll_from_to(voice_key, clock, 0.015, 0.435)
    key.user_lets_go()
    poll_from_to(voice_key, clock, 0.45, 0.9)

    assert gestures == ["hold"]


def test_a_second_switch_during_vc_s_own_press_while_the_user_holds_leaves_the_user_s_tap_whole() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(light_on=False)

    def follow_gesture(gesture: Gesture) -> None:
        gestures.append(gesture)
        voice_key.show_on_light(True)

    voice_key = VoiceKey(resolve_voice_key("capslock"), key, follow_gesture, clock=clock)

    voice_key.show_on_light(True)
    clock.now = 0.005
    key.user_presses()
    poll_from_to(voice_key, clock, 0.015, 0.015)
    clock.now = 0.02
    voice_key.show_on_light(True)
    poll_from_to(voice_key, clock, 0.03, 0.06)
    key.user_lets_go()
    poll_from_to(voice_key, clock, 0.075, 0.6)

    assert gestures == ["tap"]
    assert key.light_on is True


def test_a_user_tap_inside_vc_s_own_press_is_taken_as_vc_s_and_the_light_is_set_back_to_the_one_asked_for() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(light_on=False)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    key.user_presses()
    poll_from_to(voice_key, clock, 0.015, 0.03)
    key.user_lets_go()
    poll_from_to(voice_key, clock, 0.045, 0.6)

    assert gestures == []
    assert key.light_on is True
    assert key.vc_presses == 2


def test_a_switch_during_vc_s_own_press_seen_down_sets_the_light_once_that_press_is_up() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = SteppedKey(vc_press_visible=True)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    clock.now = 0.005
    voice_key.show_on_light(False)
    poll_from_to(voice_key, clock, 0.015, 0.015)
    key.vc_press_lets_go()
    poll_from_to(voice_key, clock, 0.03, 0.03)
    key.vc_press_lets_go()
    poll_from_to(voice_key, clock, 0.045, 0.6)

    assert key.light_on is False
    assert gestures == []


class LateLightKey(SteppedKey):
    """Windows applies VC's own press to the light only when the test calls `light_catches_up`."""

    def __init__(self, light_on: bool = False) -> None:
        super().__init__(light_on=light_on)
        self.presses_not_yet_on_the_light = 0

    def press(self) -> None:
        self.vc_presses += 1
        self.presses_not_yet_on_the_light += 1

    def light_catches_up(self) -> None:
        if self.presses_not_yet_on_the_light % 2 == 1:
            self.light_on = not self.light_on
        self.presses_not_yet_on_the_light = 0


def test_a_light_that_changes_late_after_vc_s_own_press_is_not_pressed_again() -> None:
    clock = SteppedClock()
    gestures: list[Gesture] = []
    key = LateLightKey(light_on=False)
    voice_key = voice_key_on(key, clock, gestures)

    voice_key.show_on_light(True)
    poll_from_to(voice_key, clock, 0.015, 0.12)
    key.light_catches_up()
    poll_from_to(voice_key, clock, 0.135, 0.3)

    assert key.vc_presses == 1
    assert key.light_on is True
    assert gestures == []
