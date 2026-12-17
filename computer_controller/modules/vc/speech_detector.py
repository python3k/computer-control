from __future__ import annotations

import logging
import threading
import time
from pathlib import Path
from typing import Any, Callable, Literal, Protocol

import numpy as np

from .config import ControllerSettings
from .mic import SAMPLE_RATE

logger = logging.getLogger(__name__)

ENGINE = "silero-vad-openvino"
MODEL_FILE = "silero_vad.onnx"
DEVICE = "CPU"
CHUNK_SAMPLES = 512
CONTEXT_SAMPLES = 64
STATE_SHAPE = (2, 1, 128)

SpeechDetectorState = Literal["off", "loading", "ready", "error"]


class SpeechScorer(Protocol):
    def score(self, chunk: np.ndarray) -> float: ...

    def reset(self) -> None: ...


class SileroVad:
    """Silero VAD through OpenVINO on the CPU: how likely each 512-sample chunk of 16 kHz audio is speech, from 0 to 1.

    The model remembers what it heard before (its state, and the last 64 samples put in front of each chunk), so the
    chunks must come in order from one stream; `reset` forgets them.
    """

    def __init__(self, model_dir: Path) -> None:
        import openvino

        core = openvino.Core()
        compiled = core.compile_model(str(model_dir / MODEL_FILE), DEVICE)
        self._request = compiled.create_infer_request()
        self._probability_output = compiled.output(0)
        self._state_output = compiled.output(1)
        self._sample_rate = np.array(SAMPLE_RATE, dtype=np.int64)
        self._state = np.zeros(STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)

    def score(self, chunk: np.ndarray) -> float:
        with_context = np.concatenate([self._context, chunk])[np.newaxis, :]
        result = self._request.infer({"input": with_context, "state": self._state, "sr": self._sample_rate})
        self._state = result[self._state_output]
        self._context = chunk[-CONTEXT_SAMPLES:]
        return float(result[self._probability_output][0, 0])

    def reset(self) -> None:
        self._state = np.zeros(STATE_SHAPE, dtype=np.float32)
        self._context = np.zeros(CONTEXT_SAMPLES, dtype=np.float32)


class SpeechDetector:
    """Loads the speech detector once, in the background, and scores the microphone's 30 ms pieces.

    The model takes chunks of 512 samples, so pieces are gathered until a chunk is full; a piece's score is that of
    the latest full chunk. While the detector is off, still loading, or failed, `score` answers `None` and the caller
    goes by loudness alone. A detector that fails while scoring is reported like one that failed to load.

    Only one thread may call `score` and `reset`: the model's memory follows one stream of audio.
    """

    def __init__(
        self,
        settings: ControllerSettings,
        load: Callable[[Path], SpeechScorer] = SileroVad,
        clock: Callable[[], float] = time.perf_counter,
    ) -> None:
        self._settings = settings
        self._load = load
        self._clock = clock
        self._scorer: SpeechScorer | None = None
        self._state: SpeechDetectorState = "loading" if settings.speech_detector_on else "off"
        self._error: str | None = None
        self._load_s: float | None = None
        self._loader: threading.Thread | None = None
        self._pending = np.zeros(0, dtype=np.float32)
        self._last_score: float | None = None

    def start(self) -> None:
        if not self._settings.speech_detector_on:
            logger.info("The speech detector is switched off (VC_SPEECH_DETECTOR); barge-in goes by loudness alone")
            return
        self._loader = threading.Thread(target=self._load_scorer, name="speech-detector-loader", daemon=True)
        self._loader.start()

    @property
    def state(self) -> SpeechDetectorState:
        return self._state

    def status(self) -> dict[str, Any]:
        return {
            "engine": ENGINE,
            "model": self._settings.speech_detector_dir.name,
            "device": DEVICE,
            "state": self._state,
            "error": self._error,
            "load_s": self._load_s,
        }

    def reset(self) -> None:
        self._pending = np.zeros(0, dtype=np.float32)
        self._last_score = None
        scorer = self._scorer
        if scorer is not None and self._state == "ready":
            scorer.reset()

    def score(self, piece: np.ndarray) -> float | None:
        scorer = self._scorer
        if scorer is None or self._state != "ready":
            return None
        samples = piece.astype(np.float32) / 32768.0
        self._pending = np.concatenate([self._pending, samples])
        try:
            while self._pending.size >= CHUNK_SAMPLES:
                chunk = self._pending[:CHUNK_SAMPLES]
                self._pending = self._pending[CHUNK_SAMPLES:]
                self._last_score = scorer.score(chunk)
        except Exception as exc:
            logger.exception("The speech detector failed while scoring; barge-in goes by loudness alone from now on")
            self._error = str(exc) or type(exc).__name__
            self._state = "error"
            return None
        return self._last_score

    def _load_scorer(self) -> None:
        model_dir = self._settings.speech_detector_dir
        began = self._clock()
        try:
            if not model_dir.is_dir():
                raise FileNotFoundError(f"model folder not found: {model_dir}")
            self._scorer = self._load(model_dir)
        except Exception as exc:
            logger.exception("The speech detector could not be loaded from %s; barge-in goes by loudness alone", model_dir)
            self._error = str(exc) or type(exc).__name__
            self._state = "error"
            return
        self._load_s = round(self._clock() - began, 2)
        self._state = "ready"
        logger.info("The speech detector loaded from %s on %s in %.2f s", model_dir, DEVICE, self._load_s)
