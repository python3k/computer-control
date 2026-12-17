from __future__ import annotations

import threading
import time

from fake_microphone import FakeMicrophoneOpener
from computer_controller.modules.vc.mic import PIECE_SAMPLES, SAMPLE_RATE

GESTURE_SETTLE_S = 0.8


class FakeKey:
    """Stands in for the voice key: the test holds it down and lets it go, in real time.

    Like a lock key, each press by the user switches its light (its toggle state) as the key goes down. VC's own
    press flips the light too; with `vc_press_down_s` it also shows the key down that long, as a synthesized press
    caught by a poll would.
    """

    def __init__(self, light_on: bool = False, vc_press_down_s: float = 0.0) -> None:
        self._down = threading.Event()
        self._vc_down = threading.Event()
        self._vc_press_down_s = vc_press_down_s
        self.light_on = light_on
        self.vc_presses = 0
        self.reads = 0

    def is_down(self) -> bool:
        self.reads += 1
        return self._down.is_set() or self._vc_down.is_set()

    def is_toggled_on(self) -> bool:
        return self.light_on

    def press(self) -> None:
        self.vc_presses += 1
        self.light_on = not self.light_on
        if self._vc_press_down_s <= 0:
            return
        self._vc_down.set()
        threading.Timer(self._vc_press_down_s, self._vc_down.clear).start()

    def hold(self) -> None:
        if not self._down.is_set():
            self.light_on = not self.light_on
        self._down.set()

    def let_go(self) -> None:
        self._down.clear()

    def tap(self, held_s: float = 0.1) -> None:
        self.hold()
        time.sleep(held_s)
        self.let_go()

    def double_tap(self, held_s: float = 0.1, between_s: float = 0.15) -> None:
        self.tap(held_s)
        time.sleep(between_s)
        self.tap(held_s)


class SteppedKey:
    """A voice key a test moves by hand, with no thread: the test sets `user_down` and calls the key thread's poll
    itself. VC's own press flips the light and, with `vc_press_visible`, reads down until `vc_press_lets_go`."""

    def __init__(self, light_on: bool = False, vc_press_visible: bool = False) -> None:
        self.light_on = light_on
        self.user_down = False
        self.vc_down = False
        self.vc_press_visible = vc_press_visible
        self.vc_presses = 0

    def is_down(self) -> bool:
        return self.user_down or self.vc_down

    def is_toggled_on(self) -> bool:
        return self.light_on

    def press(self) -> None:
        self.vc_presses += 1
        self.light_on = not self.light_on
        self.vc_down = self.vc_press_visible

    def vc_press_lets_go(self) -> None:
        self.vc_down = False

    def user_presses(self) -> None:
        self.user_down = True
        self.light_on = not self.light_on

    def user_lets_go(self) -> None:
        self.user_down = False


class KeyHeldDuringAudio:
    """A voice key held while the fake microphone plays the stretch from `from_s` to `until_s` of its script.

    It is read on the audio thread right after each piece, so the hold covers exactly the pieces in that stretch,
    however fast the fake microphone plays.
    """

    def __init__(self, microphone: FakeMicrophoneOpener, from_s: float, until_s: float) -> None:
        self._microphone = microphone
        self._from_piece = round(from_s * SAMPLE_RATE / PIECE_SAMPLES)
        self._until_piece = round(until_s * SAMPLE_RATE / PIECE_SAMPLES)
        self.light_on = False

    @property
    def held_s(self) -> float:
        return (self._until_piece - self._from_piece) * PIECE_SAMPLES / SAMPLE_RATE

    def is_down(self) -> bool:
        if not self._microphone.opened:
            return False
        last_piece = self._microphone.current.pieces_read - 1
        return self._from_piece <= last_piece < self._until_piece

    def is_toggled_on(self) -> bool:
        return self.light_on

    def press(self) -> None:
        self.light_on = not self.light_on
