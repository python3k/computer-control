from __future__ import annotations

import threading
import time

import numpy as np

from sounds import BACKGROUND_LEVEL, SOUND_SEED, at_level
from computer_controller.modules.vc.errors import ControllerError
from computer_controller.modules.vc.mic import PIECE_SAMPLES

QUIET_PIECE_PAUSE_S = 0.002
HELD_OPEN_LIMIT_S = 10.0
HELD_MESSAGE = "The microphone could not be opened: another app holds the microphone (waveInOpen MMRESULT 4)."


class FakeMicrophone:
    """Plays a script of samples as 30 ms pieces, as fast as it is read, then background noise for ever, one piece
    every `piece_pause_s` (pass 0.03 to play it in real time, for a key the test presses in real time).

    With `hold_at_s` it stops after that much of the script until `release` is set, as a user pausing mid-turn
    would if time stood still. The background noise comes from its own generator, so reading it on the audio
    thread never changes the sound a test builds.
    """

    def __init__(self, script: np.ndarray, hold_at_s: float | None = None, fail_at_s: float | None = None, seed: int = SOUND_SEED, piece_pause_s: float = QUIET_PIECE_PAUSE_S) -> None:
        self._script = script
        self._random = np.random.default_rng(seed)
        self._piece_pause_s = piece_pause_s
        self._position = 0
        self._hold_at = None if hold_at_s is None else round(hold_at_s * 16000)
        self._fail_at = None if fail_at_s is None else round(fail_at_s * 16000)
        self.held = threading.Event()
        self.release = threading.Event()
        self.closed = threading.Event()
        self.pieces_read = 0

    def read_piece(self) -> np.ndarray:
        if self._hold_at is not None and self._position >= self._hold_at and not self.release.is_set():
            self.held.set()
            self.release.wait(10)
        if self._fail_at is not None and self._position >= self._fail_at:
            raise ControllerError("MIC_NOT_AVAILABLE", "The microphone stopped delivering audio for 2 s.")
        self.pieces_read += 1
        if self._position < self._script.size:
            piece = self._script[self._position:self._position + PIECE_SAMPLES]
            self._position += PIECE_SAMPLES
            return piece
        time.sleep(self._piece_pause_s)
        return at_level(PIECE_SAMPLES / 16000, BACKGROUND_LEVEL, self._random)

    def close(self) -> None:
        self.closed.set()


class FakeMicrophoneOpener:
    """Stands in for opening the Windows microphone: each open plays the next script, then only background.

    `failing_opens` attempts fail as if another app held the microphone (all of them with `unavailable`). With
    `hold_first_open` the first attempt waits for `release_first_open` before it answers.
    """

    def __init__(
        self,
        *scripts: np.ndarray,
        unavailable: bool = False,
        failing_opens: int = 0,
        hold_first_open: bool = False,
        hold_at_s: float | None = None,
        fail_at_s: float | None = None,
        piece_pause_s: float = QUIET_PIECE_PAUSE_S,
    ) -> None:
        self._scripts = list(scripts)
        self._unavailable = unavailable
        self._failing_opens = failing_opens
        self._hold_first_open = hold_first_open
        self._hold_at_s = hold_at_s
        self._fail_at_s = fail_at_s
        self._piece_pause_s = piece_pause_s
        self.attempts = 0
        self.opened: list[FakeMicrophone] = []
        self.first_open_entered = threading.Event()
        self.release_first_open = threading.Event()

    def __call__(self) -> FakeMicrophone:
        self.attempts += 1
        if self.attempts == 1 and self._hold_first_open:
            self.first_open_entered.set()
            self.release_first_open.wait(HELD_OPEN_LIMIT_S)
        if self._unavailable or self.attempts <= self._failing_opens:
            raise ControllerError("MIC_NOT_AVAILABLE", HELD_MESSAGE)
        script = self._scripts.pop(0) if self._scripts else np.zeros(0, dtype=np.int16)
        microphone = FakeMicrophone(script, hold_at_s=self._hold_at_s, fail_at_s=self._fail_at_s, seed=SOUND_SEED + self.attempts, piece_pause_s=self._piece_pause_s)
        self._hold_at_s = None
        self._fail_at_s = None
        self.opened.append(microphone)
        return microphone

    @property
    def current(self) -> FakeMicrophone:
        return self.opened[-1]
