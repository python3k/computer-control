from __future__ import annotations

import ctypes
from types import SimpleNamespace
from typing import Any, Callable

import pytest

from computer_controller.modules.vc.config import ControllerSettings
from computer_controller.modules.vc.hotkey import KeyGestures, WindowsKeyState, resolve_ptt_key, resolve_voice_key

LEFT_SHIFT = 0xA0
RIGHT_SHIFT = 0xA1
KEY_DOWN_STATE = -0x8000


class FakeUser32Function:
    def __init__(self, behaviour: Callable[..., int]) -> None:
        self._behaviour = behaviour
        self.restype: Any = None

    def __call__(self, *arguments: Any) -> int:
        return self._behaviour(*arguments)


def user32_holding(held_code: int) -> SimpleNamespace:
    return SimpleNamespace(
        GetAsyncKeyState=FakeUser32Function(lambda code: KEY_DOWN_STATE if code == held_code else 0),
        GetKeyState=FakeUser32Function(lambda code: 0),
        keybd_event=FakeUser32Function(lambda *_: 0),
        MapVirtualKeyW=FakeUser32Function(lambda code, kind: 0),
    )


def follow_all(gestures: KeyGestures, samples: list[tuple[bool, float]]) -> list[str]:
    seen = []
    for down, now in samples:
        gesture = gestures.follow(down, now)
        if gesture is not None:
            seen.append(gesture)
    return seen


def test_a_short_press_is_a_tap_on_its_release_with_no_wait() -> None:
    gestures = KeyGestures()

    while_held = follow_all(gestures, [(True, 0.0), (True, 0.05)])
    on_release = follow_all(gestures, [(False, 0.1)])

    assert while_held == []
    assert on_release == ["tap"]


def test_a_second_tap_within_the_window_is_a_double_tap() -> None:
    gestures = KeyGestures()

    seen = follow_all(gestures, [(True, 0.0), (False, 0.1), (True, 0.3), (False, 0.4), (False, 1.5)])

    assert seen == ["tap", "double_tap"]


def test_a_third_quick_tap_starts_over_as_a_tap() -> None:
    gestures = KeyGestures()

    seen = follow_all(gestures, [(True, 0.0), (False, 0.1), (True, 0.2), (False, 0.3), (True, 0.4), (False, 0.5)])

    assert seen == ["tap", "double_tap", "tap"]


def test_a_second_tap_after_the_window_is_another_tap() -> None:
    gestures = KeyGestures()

    seen = follow_all(gestures, [(True, 0.0), (False, 0.1), (True, 0.7), (False, 0.8)])

    assert seen == ["tap", "tap"]


@pytest.mark.parametrize("samples, expected", [
    ([(True, 0.0), (False, 0.6), (False, 1.5)], ["hold"]),
    ([(True, 0.0), (False, 0.1), (True, 0.3), (False, 1.0), (False, 2.0)], ["tap", "hold"]),
])
def test_a_press_longer_than_a_tap_is_a_hold_reported_on_its_release(samples: list[tuple[bool, float]], expected: list[str]) -> None:
    gestures = KeyGestures()

    assert follow_all(gestures, samples) == expected


def test_the_default_voice_key_is_caps_lock(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VC_VOICE_KEY", raising=False)

    key = resolve_voice_key(ControllerSettings.from_env().voice_key)

    assert (key.name, key.code) == ("capslock", 0x14)


@pytest.mark.parametrize("setting, name, code", [
    ("Scroll Lock", "scrolllock", 0x91),
    ("Caps Lock", "capslock", 0x14),
    ("F13", "f13", 0x7C),
    ("pause", "pause", 0x13),
    ("0x91", "0x91", 0x91),
    ("145", "0x91", 0x91),
])
def test_the_voice_key_setting_takes_a_name_or_a_virtual_key_code(setting: str, name: str, code: int) -> None:
    key = resolve_voice_key(setting)

    assert (key.name, key.code) == (name, code)


@pytest.mark.parametrize("setting", ["0x11", "0xA2", "163"])
def test_ctrl_is_refused_as_the_voice_key(setting: str) -> None:
    with pytest.raises(ValueError, match="must not be Ctrl"):
        resolve_voice_key(setting)


@pytest.mark.parametrize("setting", ["lshift", "rshift", "0x10", "0xA0", "161"])
def test_shift_is_refused_as_the_voice_key(setting: str) -> None:
    with pytest.raises(ValueError, match="VC_VOICE_KEY must not be Shift"):
        resolve_voice_key(setting)


@pytest.mark.parametrize("setting, code", [("lshift", LEFT_SHIFT), ("rshift", RIGHT_SHIFT), ("0x10", 0x10)])
def test_shift_is_accepted_as_the_push_to_talk_key(setting: str, code: int) -> None:
    key = resolve_ptt_key(setting)

    assert key.code == code


@pytest.mark.parametrize("setting", ["banana", "0x100", "0"])
def test_an_unknown_voice_key_is_refused(setting: str) -> None:
    with pytest.raises(ValueError, match="VC_VOICE_KEY"):
        resolve_voice_key(setting)


def test_the_default_push_to_talk_key_is_left_shift(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.delenv("VC_PTT_KEY", raising=False)

    key = resolve_ptt_key(ControllerSettings.from_env().ptt_key)

    assert (key.name, key.code) == ("lshift", LEFT_SHIFT)


@pytest.mark.parametrize("held_code, read_down", [(LEFT_SHIFT, True), (RIGHT_SHIFT, False)])
def test_the_left_shift_reader_sees_left_shift_and_not_right_shift(monkeypatch: pytest.MonkeyPatch, held_code: int, read_down: bool) -> None:
    monkeypatch.setattr(ctypes, "windll", SimpleNamespace(user32=user32_holding(held_code)), raising=False)
    left_shift = resolve_ptt_key("lshift")

    reader = WindowsKeyState(left_shift.code)

    assert reader.is_down() is read_down


@pytest.mark.parametrize("setting", ["0x11", "0xA2", "163"])
def test_ctrl_is_refused_as_the_push_to_talk_key(setting: str) -> None:
    with pytest.raises(ValueError, match="VC_PTT_KEY must not be Ctrl"):
        resolve_ptt_key(setting)


def test_the_push_to_talk_key_must_differ_from_the_voice_key() -> None:
    voice_key = resolve_voice_key("capslock")

    with pytest.raises(ValueError, match="VC_PTT_KEY must differ from VC_VOICE_KEY"):
        resolve_ptt_key("Caps Lock", voice_key)
