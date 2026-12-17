from __future__ import annotations

import logging
import re
import threading
import time
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

import numpy as np

from .config import ControllerSettings
from .errors import ControllerError
from .mic import PIECE_SAMPLES, SAMPLE_RATE, frame_levels

logger = logging.getLogger(__name__)

ENGINE = "whisper-openvino"
LANGUAGE = "<|en|>"
TASK = "transcribe"
LONGEST_PIECE_S = 28.0
SHORTEST_CUT_AT_S = 20.0
CUT_WINDOW_S = 0.3
TRAILING_QUIET_KEPT_S = 0.5
BACK_TO_BACK_REPEATS = 4
SHORTEST_PHRASE_WORDS = 2
LONGEST_PHRASE_WORDS = 6
FEWEST_WORDS_FOR_THE_HALF_RULE = 6
# Provisional (ADR-0008): the stock phrases Whisper was seen to make up, or is known to, from noise or near-silence; no source lists them.
STOCK_PHRASES = frozenset({
    "thank you",
    "thank you for your time",
    "thank you for watching",
    "thanks for watching",
    "you",
})

SpeechToTextState = Literal["loading", "ready", "error"]
UnclearReason = Literal["repetition", "stock_phrase"]

_WORD = re.compile(r"[a-z0-9']+")


class Pipeline(Protocol):
    def generate(self, samples: list[float]) -> str: ...


class WhisperPipeline:
    """openvino-genai's Whisper pipeline, set to transcribe English."""

    def __init__(self, model_dir: Path, device: str) -> None:
        import openvino_genai

        self._pipeline = openvino_genai.WhisperPipeline(str(model_dir), device)
        self._config = self._pipeline.get_generation_config()
        self._config.language = LANGUAGE
        self._config.task = TASK

    def generate(self, samples: list[float]) -> str:
        result = self._pipeline.generate(samples, self._config)
        return str(result).strip()


@dataclass(slots=True, frozen=True)
class Transcript:
    text: str
    unclear_reason: UnclearReason | None
    transcribe_s: float

    @property
    def unclear(self) -> bool:
        return self.unclear_reason is not None


def speech_pieces(audio: np.ndarray, speech_threshold: float) -> list[np.ndarray]:
    trimmed = _trim_trailing_quiet(audio, speech_threshold)
    pieces = split_at_pauses(trimmed)
    return [piece for piece in pieces if _has_speech(piece, speech_threshold)]


def _trim_trailing_quiet(audio: np.ndarray, speech_threshold: float) -> np.ndarray:
    loud_frames = np.flatnonzero(frame_levels(audio) > speech_threshold)
    if loud_frames.size == 0:
        return audio[:0]
    kept_quiet = round(TRAILING_QUIET_KEPT_S * SAMPLE_RATE)
    end = (int(loud_frames[-1]) + 1) * PIECE_SAMPLES + kept_quiet
    return audio[:end]


def _has_speech(piece: np.ndarray, speech_threshold: float) -> bool:
    return bool(np.any(frame_levels(piece) > speech_threshold))


def split_at_pauses(audio: np.ndarray) -> list[np.ndarray]:
    longest = round(LONGEST_PIECE_S * SAMPLE_RATE)
    if audio.size <= longest:
        return [audio]
    levels_per_frame = frame_levels(audio)
    window_frames = max(1, round(CUT_WINDOW_S * SAMPLE_RATE / PIECE_SAMPLES))
    window_levels = np.convolve(levels_per_frame, np.ones(window_frames) / window_frames, mode="valid")
    earliest_frames = round(SHORTEST_CUT_AT_S * SAMPLE_RATE / PIECE_SAMPLES)
    latest_frames = longest // PIECE_SAMPLES - window_frames
    pieces = []
    start_frame = 0
    while (audio.size - start_frame * PIECE_SAMPLES) > longest:
        first = start_frame + earliest_frames
        last = min(start_frame + latest_frames, window_levels.size - 1)
        quietest = first + int(np.argmin(window_levels[first:last + 1]))
        cut_frame = quietest + window_frames // 2
        pieces.append(audio[start_frame * PIECE_SAMPLES:cut_frame * PIECE_SAMPLES])
        start_frame = cut_frame
    pieces.append(audio[start_frame * PIECE_SAMPLES:])
    return pieces


def is_stock_phrase(text: str) -> bool:
    words = _WORD.findall(text.lower())
    return " ".join(words) in STOCK_PHRASES


def speech_s(audio: np.ndarray, speech_threshold: float) -> float:
    loud_pieces = int(np.count_nonzero(frame_levels(audio) > speech_threshold))
    return loud_pieces * PIECE_SAMPLES / SAMPLE_RATE


def looks_repeated(text: str) -> bool:
    words = _WORD.findall(text.lower())
    for phrase_words in range(SHORTEST_PHRASE_WORDS, LONGEST_PHRASE_WORDS + 1):
        if _repeats_back_to_back(words, phrase_words) or _fills_more_than_half(words, phrase_words):
            return True
    return False


def _repeats_back_to_back(words: list[str], phrase_words: int) -> bool:
    span = phrase_words * BACK_TO_BACK_REPEATS
    for start in range(len(words) - span + 1):
        phrase = words[start:start + phrase_words]
        repeats = (words[start + k * phrase_words:start + (k + 1) * phrase_words] for k in range(1, BACK_TO_BACK_REPEATS))
        if all(repeat == phrase for repeat in repeats):
            return True
    return False


def _fills_more_than_half(words: list[str], phrase_words: int) -> bool:
    if len(words) < FEWEST_WORDS_FOR_THE_HALF_RULE:
        return False
    counts: dict[tuple[str, ...], int] = {}
    next_free: dict[tuple[str, ...], int] = {}
    for start in range(len(words) - phrase_words + 1):
        phrase = tuple(words[start:start + phrase_words])
        if start < next_free.get(phrase, 0):
            continue
        counts[phrase] = counts.get(phrase, 0) + 1
        next_free[phrase] = start + phrase_words
    return any(count >= 2 and count * phrase_words * 2 > len(words) for count in counts.values())


class SpeechToText:
    """Loads Whisper once, in the background, and transcribes finished turns on the caller's thread.

    Only one thread may call `transcribe`: the pipeline does not take concurrent calls.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        load: Callable[[Path, str], Pipeline] = WhisperPipeline,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._settings = settings
        self._load = load
        self._clock = clock
        self._pipeline: Pipeline | None = None
        self._state: SpeechToTextState = "loading"
        self._error: str | None = None
        self._load_s: float | None = None
        self._loader: threading.Thread | None = None
        self._loaded = threading.Event()

    def start(self) -> None:
        self._loader = threading.Thread(target=self._load_pipeline, name="whisper-loader", daemon=True)
        self._loader.start()

    def wait_until_loaded(self) -> None:
        self._loaded.wait()

    @property
    def state(self) -> SpeechToTextState:
        return self._state

    def status(self) -> dict[str, Any]:
        return {
            "engine": ENGINE,
            "model": self._settings.model_dir.name,
            "device": self._settings.device,
            "state": self._state,
            "error": self._error,
            "load_s": self._load_s,
        }

    def require_ready(self) -> None:
        if self._state == "loading":
            raise ControllerError("ENGINE_NOT_READY", f"Whisper is still loading on {self._settings.device}; retry in a moment.")
        if self._state == "error":
            raise ControllerError("ENGINE_NOT_READY", f"Whisper could not be loaded: {self._error}")

    def transcribe(self, audio: np.ndarray, speech_threshold: float, push_to_talk: bool = False) -> Transcript:
        pipeline = self._pipeline
        if pipeline is None:
            self.require_ready()
        began = self._clock()
        texts = []
        for piece in speech_pieces(audio, speech_threshold):
            samples = (piece.astype(np.float32) / 32768.0).tolist()
            text = pipeline.generate(samples)
            if text:
                texts.append(text)
        joined = " ".join(texts)
        took_s = round(self._clock() - began, 2)
        unclear_reason = self._unclear_reason(joined, audio, speech_threshold, push_to_talk)
        return Transcript(text=joined, unclear_reason=unclear_reason, transcribe_s=took_s)

    def _unclear_reason(self, text: str, audio: np.ndarray, speech_threshold: float, push_to_talk: bool) -> UnclearReason | None:
        if looks_repeated(text):
            return "repetition"
        if push_to_talk:
            return None
        if is_stock_phrase(text) and speech_s(audio, speech_threshold) < self._settings.stock_phrase_max_speech_s:
            return "stock_phrase"
        return None

    def _load_pipeline(self) -> None:
        try:
            self._load_once()
        finally:
            self._loaded.set()

    def _load_once(self) -> None:
        model_dir = self._settings.model_dir
        device = self._settings.device
        began = self._clock()
        try:
            if not model_dir.is_dir():
                raise FileNotFoundError(f"model folder not found: {model_dir}")
            self._pipeline = self._load(model_dir, device)
        except Exception as exc:
            logger.exception("Whisper could not be loaded from %s on %s", model_dir, device)
            self._error = str(exc) or type(exc).__name__
            self._state = "error"
            return
        self._load_s = round(self._clock() - began, 2)
        self._state = "ready"
        logger.info("Whisper loaded from %s on %s in %.2f s", model_dir, device, self._load_s)
