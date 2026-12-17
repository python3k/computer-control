from __future__ import annotations

import threading
import time


class FakeKey:
    """Stands in for the camera key: the test holds it down and lets it go, in real time.

    Like a lock key, each press by the user switches its light as the key goes down. CC's own press flips the light
    and is counted in `cc_presses`.
    """

    def __init__(self, light_on: bool = False) -> None:
        self._down = threading.Event()
        self.light_on = light_on
        self.cc_presses = 0

    def is_down(self) -> bool:
        return self._down.is_set()

    def is_toggled_on(self) -> bool:
        return self.light_on

    def press(self) -> None:
        self.cc_presses += 1
        self.light_on = not self.light_on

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


class SteppedKey:
    """A camera key a test moves by hand, with no thread: the test sets `user_down` and calls `poll_once` itself."""

    def __init__(self, light_on: bool = False) -> None:
        self.light_on = light_on
        self.user_down = False
        self.cc_presses = 0

    def is_down(self) -> bool:
        return self.user_down

    def is_toggled_on(self) -> bool:
        return self.light_on

    def press(self) -> None:
        self.cc_presses += 1
        self.light_on = not self.light_on

    def user_presses(self) -> None:
        self.user_down = True
        self.light_on = not self.light_on

    def user_lets_go(self) -> None:
        self.user_down = False
