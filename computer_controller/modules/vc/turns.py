from __future__ import annotations

import logging
from collections import deque
from dataclasses import dataclass
from enum import Enum
from typing import Literal

import numpy as np

from .config import ControllerSettings
from .hotkey import TAP_S
from .mic import PIECE_SAMPLES, SAMPLE_RATE, frame_levels, loudness

logger = logging.getLogger(__name__)

BACKGROUND_S = 0.5
PRE_ROLL_S = 1.5
SPEECH_FACTOR = 3.0
MIN_SPEECH_LEVEL = 150.0
LOUD_PIECES_TO_START = 3
# Provisional: how fast the background estimate follows the room has no source yet; tune in the live check.
BACKGROUND_FALL_S = 2.0
BACKGROUND_RISE_S = 30.0
REMEASURE_AFTER_CAP_S = 2.0
STEADY_LOW_PERCENTILE = 10
STEADY_HIGH_PERCENTILE = 90
NOT_STEADY_FACTOR = 2.0
BARGE_BACKGROUND_FACTOR = 4.0
ECHO_PEAK_WINDOW_S = 0.5

PUSH_TO_TALK_THRESHOLD = 0.0
# Provisional, kept as it was by the user (V26_CAPS_LOCK_LATCH_AND_LEFT_SHIFT_PUSH_TO_TALK): a push-to-talk hold
# shorter than a tap plus two pieces (about 0.46 s) makes no turn, so a Shift press for a typed capital is not taken
# as talking. Longer Shift holds (Shift+arrows, a capitalised word) do make a turn.
TAP_MARGIN_PIECES = 2

TurnEnd = Literal["silence", "safety_cap", "noise", "key_released", "key"]


@dataclass(slots=True, frozen=True)
class TurnSettings:
    silence_s: float
    max_turn_s: float
    steady_noise_s: float
    steady_noise_ratio: float
    barge_level: float
    barge_window: int
    barge_min_loud: int
    barge_speech_score: float

    @classmethod
    def from_settings(cls, settings: ControllerSettings) -> "TurnSettings":
        return cls(
            silence_s=settings.silence_s,
            max_turn_s=settings.max_turn_s,
            steady_noise_s=settings.steady_noise_s,
            steady_noise_ratio=settings.steady_noise_ratio,
            barge_level=settings.barge_level,
            barge_window=settings.barge_window,
            barge_min_loud=settings.barge_min_loud,
            barge_speech_score=settings.barge_speech_score,
        )


class TurnState(Enum):
    IDLE = "idle"
    SPEECH = "speech"
    TRAILING = "trailing"


@dataclass(slots=True, frozen=True)
class FinishedTurn:
    audio: np.ndarray
    ended: TurnEnd
    speech_threshold: float
    barged_in: bool = False
    push_to_talk: bool = False

    @property
    def audio_s(self) -> float:
        return self.audio.size / SAMPLE_RATE


class TurnDetector:
    """Finds one user turn at a time in a stream of audio pieces.

    The first half second sets the background level; after that, quiet pieces outside a turn move it slowly,
    down faster than up, and nothing inside a turn moves it. A turn starts after a few loud pieces in a row and
    begins with the buffered pre-roll; it ends after `silence_s` of continuous quiet, or at `max_turn_s`.

    Steady noise is told from speech by its small spread: when the last `steady_noise_s` of a turn vary by at
    most `steady_noise_ratio`, that level becomes the background and the turn ends as `noise`: its audio is what
    came before the steady stretch if any of that was clearly louder than the noise (speech), else empty, for
    the caller to drop. A turn cut off at `max_turn_s` sets the background from its last seconds only when
    those are steady too.

    While VC speaks, and in the echo tail after it stops (both told by the caller), the barge-in level replaces
    the speech threshold: a barge-in fires when at least `barge_min_loud` of the last `barge_window` pieces are
    above it and, when the caller passes a speech score, also score at least `barge_speech_score`, so loud noise
    that is not speech never stops the voice; with no score, loudness alone decides. Only pieces above the
    barge-in level count as speech in a running turn, so VC's own voice through the speakers
    neither starts nor prolongs a turn. A barge-in starts a turn, or marks the running one, which is then never
    dropped as noise; `take_barge_in` hands the caller the loudest level heard during the answer, once, so it
    stops the voice. Pieces heard while VC speaks or in the tail never measure or move the background; before the
    background is measured the barge-in level and the speech threshold use their floors.
    """

    def __init__(self, settings: TurnSettings) -> None:
        self._silence_samples = round(settings.silence_s * SAMPLE_RATE)
        self._max_turn_samples = round(settings.max_turn_s * SAMPLE_RATE)
        self._steady_noise_samples = round(settings.steady_noise_s * SAMPLE_RATE)
        self._steady_noise_ratio = settings.steady_noise_ratio
        self._barge_level_floor = settings.barge_level
        self._barge_min_loud = settings.barge_min_loud
        self._barge_speech_score = settings.barge_speech_score
        self._barge_window: deque[bool] = deque(maxlen=settings.barge_window)
        self._remeasure_samples = round(REMEASURE_AFTER_CAP_S * SAMPLE_RATE)
        self._echo_window_samples = round(ECHO_PEAK_WINDOW_S * SAMPLE_RATE)
        self._voice_active = False
        self._voice_stopped_by_user = False
        self._turn_levels: deque[tuple[float, int]] = deque()
        self._turn_levels_size = 0
        self._background_samples = round(BACKGROUND_S * SAMPLE_RATE)
        self._pre_roll_samples = round(PRE_ROLL_S * SAMPLE_RATE)
        self._background_levels: list[float] = []
        self._heard_samples = 0
        self._pre_roll: deque[np.ndarray] = deque()
        self._pre_roll_size = 0
        self._captured: list[np.ndarray] = []
        self._captured_size = 0
        self._loud_run = 0
        self._quiet_samples = 0
        self._turn_barged_in = False
        self._barge_in_loudest: float | None = None
        self._speaking = False
        self._answer_loudest = 0.0
        self._answer_samples = 0
        self._answer_peaks: list[float] = []
        self._peak_samples = 0
        self._min_push_to_talk_samples = round(TAP_S * SAMPLE_RATE) + TAP_MARGIN_PIECES * PIECE_SAMPLES
        self._push_to_talk_turn = False
        self._key_released_since_cap = True
        self.state = TurnState.IDLE
        self.background_level: float | None = None
        self.speech_threshold: float | None = None
        self.last_answer_loudest_level: float | None = None

    @property
    def turn_in_progress(self) -> bool:
        return self.state is not TurnState.IDLE

    @property
    def barge_level(self) -> float:
        if self.background_level is None:
            return self._barge_level_floor
        return max(self._barge_level_floor, self.background_level * BARGE_BACKGROUND_FACTOR)

    @property
    def _threshold_in_use(self) -> float:
        return MIN_SPEECH_LEVEL if self.speech_threshold is None else self.speech_threshold

    def feed(
        self,
        piece: np.ndarray,
        speaking: bool = False,
        in_echo_tail: bool = False,
        new_answer: bool = False,
        talk_key_down: bool | None = None,
        speech_score: float | None = None,
    ) -> FinishedTurn | None:
        level = loudness(piece)
        self._follow_speaking(speaking, level, piece.size, new_answer)
        voice_active = self._follow_voice_activity(speaking or in_echo_tail)
        if self._push_to_talk_turn or (talk_key_down is not None and self.state is TurnState.IDLE):
            return self._follow_push_to_talk(piece, level, speaking, voice_active, bool(talk_key_down), speech_score)
        if self.state is not TurnState.IDLE:
            if not voice_active:
                return self._follow_turn(piece, level, level > self._threshold_in_use)
            self._watch_for_barge_in_during_turn(level, speech_score)
            return self._follow_turn(piece, level, level > self.barge_level)
        if voice_active:
            self._wait_for_barge_in(piece, level, speech_score)
            return None
        if self.speech_threshold is None:
            self._measure_background(piece, level)
            return None
        loud = level > self.speech_threshold
        if not loud:
            self._follow_background(piece, level)
        self._wait_for_speech(piece, loud)
        return None

    def end_turn_now(self) -> FinishedTurn | None:
        if self.state is TurnState.IDLE:
            return None
        if self._push_to_talk_turn:
            return self._release_push_to_talk("key")
        return self._finish("key")

    def take_barge_in(self) -> float | None:
        loudest = self._barge_in_loudest
        self._barge_in_loudest = None
        return loudest

    def _follow_speaking(self, speaking: bool, level: float, size: int, new_answer: bool = False) -> None:
        answer_ended = self._speaking and (not speaking or new_answer)
        answer_began = speaking and (not self._speaking or new_answer)
        if answer_ended:
            self.last_answer_loudest_level = self._answer_loudest
            answer_s = self._answer_samples / SAMPLE_RATE
            peaks = [round(peak) for peak in self._answer_peaks]
            logger.info("While VC spoke for %.1f s the microphone peaked at %.0f; peaks per %.1f s: %s", answer_s, self._answer_loudest, ECHO_PEAK_WINDOW_S, peaks)
        if answer_began:
            self._answer_loudest = 0.0
            self._answer_samples = 0
            self._answer_peaks = []
            self._voice_stopped_by_user = False
            self._barge_window.clear()
        self._speaking = speaking
        if not speaking:
            return
        self._answer_loudest = max(self._answer_loudest, level)
        self._answer_samples += size
        if not self._answer_peaks or self._peak_samples >= self._echo_window_samples:
            self._answer_peaks.append(level)
            self._peak_samples = 0
        else:
            self._answer_peaks[-1] = max(self._answer_peaks[-1], level)
        self._peak_samples += size

    def _follow_voice_activity(self, voice_active: bool) -> bool:
        if voice_active != self._voice_active:
            self._loud_run = 0
            self._barge_window.clear()
            self._voice_stopped_by_user = False
        self._voice_active = voice_active
        return voice_active

    def _barge_in_heard(self, level: float, speech_score: float | None) -> bool:
        sounds_like_speech = speech_score is None or speech_score >= self._barge_speech_score
        self._barge_window.append(level > self.barge_level and sounds_like_speech)
        return sum(self._barge_window) >= self._barge_min_loud

    def _watch_for_barge_in_during_turn(self, level: float, speech_score: float | None) -> None:
        if self._voice_stopped_by_user or not self._barge_in_heard(level, speech_score):
            return
        self._voice_stopped_by_user = True
        self._turn_barged_in = True
        self._barge_in_loudest = self._answer_loudest
        self._barge_window.clear()

    def _follow_push_to_talk(self, piece: np.ndarray, level: float, speaking: bool, voice_active: bool, key_down: bool, speech_score: float | None) -> FinishedTurn | None:
        if self._push_to_talk_turn:
            if not key_down:
                return self._release_push_to_talk()
            if voice_active:
                self._watch_for_barge_in_during_turn(level, speech_score)
            return self._hold_push_to_talk(piece)
        if not key_down:
            self._key_released_since_cap = True
            self._wait_for_key(piece, level, voice_active, speech_score)
            return None
        if not self._key_released_since_cap:
            self._wait_for_key(piece, level, voice_active, speech_score)
            return None
        self._start_push_to_talk(speaking, voice_active)
        return self._hold_push_to_talk(piece)

    def _wait_for_key(self, piece: np.ndarray, level: float, voice_active: bool, speech_score: float | None) -> None:
        if voice_active:
            if self._voice_stopped_by_user or not self._barge_in_heard(level, speech_score):
                return
            self._voice_stopped_by_user = True
            self._barge_in_loudest = self._answer_loudest
            self._barge_window.clear()
            return
        if self.speech_threshold is None:
            self._measure_background(piece, level)
            return
        if level <= self.speech_threshold:
            self._follow_background(piece, level)

    def _start_push_to_talk(self, speaking: bool, voice_active: bool) -> None:
        self.state = TurnState.SPEECH
        self._push_to_talk_turn = True
        self._captured = []
        self._captured_size = 0
        self._pre_roll.clear()
        self._pre_roll_size = 0
        self._loud_run = 0
        if speaking or (voice_active and self._voice_stopped_by_user):
            self._turn_barged_in = True
        if speaking and not self._voice_stopped_by_user:
            self._voice_stopped_by_user = True
            self._barge_in_loudest = self._answer_loudest
            self._barge_window.clear()

    def _hold_push_to_talk(self, piece: np.ndarray) -> FinishedTurn | None:
        self._captured.append(piece)
        self._captured_size += piece.size
        if self._captured_size < self._max_turn_samples:
            return None
        self._key_released_since_cap = False
        return self._finish_push_to_talk("safety_cap")

    def _release_push_to_talk(self, ended: TurnEnd = "key_released") -> FinishedTurn | None:
        if self._captured_size >= self._min_push_to_talk_samples:
            return self._finish_push_to_talk(ended)
        held_s = self._captured_size / SAMPLE_RATE
        self._finish_push_to_talk(ended)
        logger.info("The push-to-talk key was held for %.2f s, a tap rather than speech; nothing kept", held_s)
        return None

    def _finish_push_to_talk(self, ended: TurnEnd) -> FinishedTurn:
        self._push_to_talk_turn = False
        turn = self._finish(ended)
        return FinishedTurn(audio=turn.audio, ended=ended, speech_threshold=PUSH_TO_TALK_THRESHOLD, barged_in=turn.barged_in, push_to_talk=True)

    def _measure_background(self, piece: np.ndarray, level: float) -> None:
        self._keep_in_pre_roll(piece)
        self._background_levels.append(level)
        self._heard_samples += piece.size
        if self._heard_samples >= self._background_samples:
            self.background_level = float(np.median(self._background_levels))
            self.speech_threshold = max(self.background_level * SPEECH_FACTOR, MIN_SPEECH_LEVEL)

    def _follow_background(self, piece: np.ndarray, level: float) -> None:
        follow_s = BACKGROUND_FALL_S if level < self.background_level else BACKGROUND_RISE_S
        piece_s = piece.size / SAMPLE_RATE
        self.background_level += (level - self.background_level) * min(1.0, piece_s / follow_s)
        self.speech_threshold = max(self.background_level * SPEECH_FACTOR, MIN_SPEECH_LEVEL)

    def _set_background(self, level: float) -> None:
        self.background_level = level
        self.speech_threshold = max(self.background_level * SPEECH_FACTOR, MIN_SPEECH_LEVEL)

    def _wait_for_speech(self, piece: np.ndarray, loud: bool) -> None:
        self._keep_in_pre_roll(piece)
        self._loud_run = self._loud_run + 1 if loud else 0
        if self._loud_run < LOUD_PIECES_TO_START:
            return
        self._start_turn()

    def _wait_for_barge_in(self, piece: np.ndarray, level: float, speech_score: float | None) -> None:
        self._keep_in_pre_roll(piece)
        if self._voice_stopped_by_user or not self._barge_in_heard(level, speech_score):
            return
        self._start_turn()
        self._voice_stopped_by_user = True
        self._turn_barged_in = True
        self._barge_in_loudest = self._answer_loudest

    def _start_turn(self) -> None:
        self.state = TurnState.SPEECH
        self._captured = list(self._pre_roll)
        self._captured_size = self._pre_roll_size
        self._pre_roll.clear()
        self._pre_roll_size = 0
        self._loud_run = 0
        self._barge_window.clear()

    def _follow_turn(self, piece: np.ndarray, level: float, loud: bool) -> FinishedTurn | None:
        self._captured.append(piece)
        self._captured_size += piece.size
        self._remember_turn_level(level, piece.size)
        if loud:
            self.state = TurnState.SPEECH
            self._quiet_samples = 0
        else:
            self.state = TurnState.TRAILING
            self._quiet_samples += piece.size
        if self._quiet_samples >= self._silence_samples:
            return self._finish("silence")
        if self._turn_levels_size >= self._steady_noise_samples and self._is_steady(self._window_levels()):
            return self._end_in_noise()
        if self._captured_size >= self._max_turn_samples:
            return self._end_at_cap()
        return None

    def _end_in_noise(self) -> FinishedTurn:
        window_levels = self._window_levels()
        noise_level = float(np.median(window_levels))
        window_loudest = float(np.percentile(window_levels, STEADY_HIGH_PERCENTILE))
        window_samples = self._turn_levels_size
        turn = self._finish("noise")
        self._set_background(noise_level)
        before_window = turn.audio[:turn.audio.size - window_samples]
        holds_speech = bool(np.any(frame_levels(before_window) > window_loudest * NOT_STEADY_FACTOR))
        if not holds_speech and not turn.barged_in:
            before_window = before_window[:0]
        return FinishedTurn(audio=before_window, ended="noise", speech_threshold=self.speech_threshold, barged_in=turn.barged_in)

    def _end_at_cap(self) -> FinishedTurn:
        last_levels = np.array(self._last_turn_levels(self._remeasure_samples))
        turn = self._finish("safety_cap")
        if self._is_steady(last_levels):
            self._set_background(float(np.median(last_levels)))
        return turn

    def _window_levels(self) -> np.ndarray:
        return np.array([level for level, _ in self._turn_levels])

    def _is_steady(self, levels: np.ndarray) -> bool:
        low = float(np.percentile(levels, STEADY_LOW_PERCENTILE))
        high = float(np.percentile(levels, STEADY_HIGH_PERCENTILE))
        loudest = float(np.max(levels))
        return high <= low * self._steady_noise_ratio and loudest <= high * NOT_STEADY_FACTOR

    def _remember_turn_level(self, level: float, size: int) -> None:
        self._turn_levels.append((level, size))
        self._turn_levels_size += size
        while self._turn_levels_size - self._turn_levels[0][1] >= self._steady_noise_samples:
            _, dropped_size = self._turn_levels.popleft()
            self._turn_levels_size -= dropped_size

    def _last_turn_levels(self, samples: int) -> list[float]:
        levels = []
        size = 0
        for level, piece_size in reversed(self._turn_levels):
            levels.append(level)
            size += piece_size
            if size >= samples:
                break
        return levels

    def _finish(self, ended: TurnEnd) -> FinishedTurn:
        audio = np.concatenate(self._captured)
        threshold = self._threshold_in_use
        barged_in = self._turn_barged_in
        self._turn_barged_in = False
        self._captured = []
        self._captured_size = 0
        self._quiet_samples = 0
        self._turn_levels.clear()
        self._turn_levels_size = 0
        self.state = TurnState.IDLE
        return FinishedTurn(audio=audio, ended=ended, speech_threshold=threshold, barged_in=barged_in)

    def _keep_in_pre_roll(self, piece: np.ndarray) -> None:
        self._pre_roll.append(piece)
        self._pre_roll_size += piece.size
        while self._pre_roll_size - self._pre_roll[0].size >= self._pre_roll_samples:
            dropped = self._pre_roll.popleft()
            self._pre_roll_size -= dropped.size
