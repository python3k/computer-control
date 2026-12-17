from __future__ import annotations

import ctypes
import logging
import threading
import time
from dataclasses import dataclass
from typing import Callable, Literal, Protocol

logger = logging.getLogger(__name__)

POLL_S = 0.015
TAP_S = 0.4
OWN_PRESS_LIMIT_S = 0.05
_KEY_DOWN_BIT = 0x8000
_TOGGLED_ON_BIT = 0x0001
_KEYEVENTF_KEYUP = 0x0002
_MAPVK_VK_TO_VSC = 0

Gesture = Literal["tap", "double_tap", "hold"]

_KEY_CODES = {
    "scrolllock": 0x91,
    "pause": 0x13,
    "rightalt": 0xA5,
    "capslock": 0x14,
    "insert": 0x2D,
    "apps": 0x5D,
    "lshift": 0xA0,
    "rshift": 0xA1,
    **{f"f{number}": 0x6F + number for number in range(1, 25)},
}
_CTRL_CODES = {0x11, 0xA2, 0xA3}
_KEYS_VC_USES = {0x14: "Caps Lock (VC's voice key)", 0xA0: "Left Shift (VC's push-to-talk key)"}
CAMERA_KEY_SETTING = "CC_CAMERA_KEY"


class KeyState(Protocol):
    def is_down(self) -> bool: ...

    def is_toggled_on(self) -> bool: ...

    def press(self) -> None: ...


@dataclass(slots=True, frozen=True)
class KeyName:
    name: str
    code: int


def resolve_camera_key(setting: str) -> KeyName:
    normalized = setting.strip().lower().replace(" ", "").replace("_", "")
    code = _KEY_CODES.get(normalized)
    if code is None:
        code = _parse_code(normalized)
    if code in _CTRL_CODES:
        raise ValueError(f"{CAMERA_KEY_SETTING} must not be Ctrl: the desktop controller presses Ctrl to announce screenshots and takeovers.")
    vc_key = _KEYS_VC_USES.get(code)
    if vc_key is not None:
        raise ValueError(f"{CAMERA_KEY_SETTING} must not be {vc_key}.")
    name = normalized if normalized in _KEY_CODES else f"0x{code:02x}"
    return KeyName(name=name, code=code)


def _parse_code(text: str) -> int:
    try:
        code = int(text, 0)
    except ValueError:
        known = ", ".join(sorted(_KEY_CODES))
        raise ValueError(f"{CAMERA_KEY_SETTING} {text!r} is neither a known key ({known}) nor a virtual-key code such as 0x91.") from None
    if not 0 < code < 0xFF:
        raise ValueError(f"{CAMERA_KEY_SETTING} {text!r} is outside the virtual-key range 0x01 to 0xFE.")
    return code


class WindowsKeyState:
    """Reads whether one key is held right now and whether its light is on, whichever window has the focus; `press`
    sends one press and release of it, which flips a lock key's light."""

    def __init__(self, code: int) -> None:
        self._code = code
        user32 = ctypes.windll.user32
        self._get_async_key_state = user32.GetAsyncKeyState
        self._get_async_key_state.restype = ctypes.c_short
        self._get_key_state = user32.GetKeyState
        self._get_key_state.restype = ctypes.c_short
        self._keybd_event = user32.keybd_event
        self._scan_code = user32.MapVirtualKeyW(code, _MAPVK_VK_TO_VSC)

    def is_down(self) -> bool:
        state = self._get_async_key_state(self._code)
        return bool(state & _KEY_DOWN_BIT)

    def is_toggled_on(self) -> bool:
        state = self._get_key_state(self._code)
        return bool(state & _TOGGLED_ON_BIT)

    def press(self) -> None:
        self._keybd_event(self._code, self._scan_code, 0, 0)
        self._keybd_event(self._code, self._scan_code, _KEYEVENTF_KEYUP, 0)


class KeyGestures:
    """Turns the key's state, sampled over time, into taps, double-taps and holds, each reported on its release."""

    def __init__(self) -> None:
        self._down = False
        self._down_at = 0.0
        self._last_tap_at: float | None = None
        self._second_press = False

    def follow(self, down: bool, now: float) -> Gesture | None:
        if down == self._down:
            return None
        self._down = down
        if down:
            last_tap_at = self._last_tap_at
            self._second_press = last_tap_at is not None and now - last_tap_at <= TAP_S
            self._down_at = now
            return None
        return self._released(now)

    def _released(self, now: float) -> Gesture | None:
        short = now - self._down_at <= TAP_S
        second_press = self._second_press
        self._second_press = False
        if not short:
            self._last_tap_at = None
            return "hold"
        if second_press:
            self._last_tap_at = None
            return "double_tap"
        self._last_tap_at = now
        return "tap"


class CameraKey:
    """Polls the camera key every `POLL_S` on its own thread and hands each gesture to `on_gesture`.

    `show_on_light` presses the key itself when its light differs from the wanted state, but never while the key reads
    down: the release of a user's press is a gesture, and its handler sets the light. CC's own press is a down and up
    this thread sees within `OWN_PRESS_LIMIT_S` after it is sent: it makes no gesture. A key still down when that time
    is over is the user's. Each time CC's own press ends, CC sets the light again to the one last asked for.
    """

    def __init__(
        self,
        key: KeyName,
        state: KeyState,
        on_gesture: Callable[[Gesture], None],
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.key = key
        self._state = state
        self._on_gesture = on_gesture
        self._clock = clock
        self._gestures = KeyGestures()
        self._stopping = threading.Event()
        self._thread: threading.Thread | None = None
        self._light_lock = threading.Lock()
        self._own_press_until: float | None = None
        self._own_press_down_at: float | None = None
        self._light_wanted: bool | None = None
        self.down = False

    def show_on_light(self, on: bool) -> None:
        with self._light_lock:
            self._match_light(on)

    def _match_light(self, on: bool) -> None:
        self._light_wanted = on
        if self._state.is_toggled_on() == on:
            return
        if self._state.is_down():
            logger.info("Camera key held; its light is set when it is let go")
            return
        self._own_press_down_at = None
        self._own_press_until = self._clock() + OWN_PRESS_LIMIT_S
        self._state.press()
        logger.info("Camera key light switched %s to match camera mode", "on" if on else "off")

    def start(self) -> None:
        self._thread = threading.Thread(target=self._run, name="camera-key", daemon=True)
        self._thread.start()

    def shutdown(self) -> None:
        self._stopping.set()
        thread = self._thread
        if thread is not None:
            thread.join(2)

    def status(self) -> dict[str, object]:
        return {"name": self.key.name, "down": self.down, "light": self._state.is_toggled_on()}

    def _run(self) -> None:
        while not self._stopping.wait(POLL_S):
            try:
                self.poll_once()
            except Exception:
                logger.exception("Reading the camera key failed")

    def poll_once(self) -> None:
        with self._light_lock:
            now = self._clock()
            down = self._state.is_down()
            down_at = now
            if self._own_press_until is not None:
                down, down_at = self._follow_own_press(down, now)
        self.down = down
        gesture = self._gestures.follow(down, down_at)
        if gesture is not None:
            logger.info("Camera key: %s", gesture)
            self._on_gesture(gesture)

    def _follow_own_press(self, down: bool, now: float) -> tuple[bool, float]:
        own_press_until = self._own_press_until
        if own_press_until is None:
            return down, now
        if down and self._own_press_down_at is None:
            self._own_press_down_at = now
        down_at = self._own_press_down_at
        if down_at is not None and not down:
            self._end_own_press()
            return False, now
        if now <= own_press_until:
            return False, now
        if down_at is None:
            self._end_own_press(match_light_again=False)
            return down, now
        self._own_press_until = None
        self._own_press_down_at = None
        logger.info("Camera key held past CC's own press; taken as the user's press")
        return True, down_at

    def _end_own_press(self, match_light_again: bool = True) -> None:
        self._own_press_until = None
        self._own_press_down_at = None
        light_wanted = self._light_wanted
        if match_light_again and light_wanted is not None:
            self._match_light(light_wanted)
