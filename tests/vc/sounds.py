from __future__ import annotations

import os
import wave
from pathlib import Path

import numpy as np

from computer_controller.modules.vc.mic import SAMPLE_RATE

DATA_DIR = Path(__file__).resolve().parent / "data"
SENTENCE_WAV = DATA_DIR / "quick-brown-fox.wav"
LOOPING_TURN_JSON = DATA_DIR / "turn-001.json"

BACKGROUND_LEVEL = 20.0
SPEECH_LEVEL = 3000.0
RUMBLE_SMOOTHING_SAMPLES = 400
SOUND_SEED = int(os.getenv("VC_TEST_SOUND_SEED", "7"))

_random = np.random.default_rng(SOUND_SEED)


def reset_random() -> None:
    global _random
    _random = np.random.default_rng(SOUND_SEED)


def at_level(seconds: float, level: float, random: np.random.Generator | None = None) -> np.ndarray:
    generator = _random if random is None else random
    samples = round(seconds * SAMPLE_RATE)
    noise = generator.standard_normal(samples)
    return np.clip(noise * level, -32768, 32767).astype(np.int16)


def rumble(seconds: float, level: float, random: np.random.Generator | None = None) -> np.ndarray:
    generator = _random if random is None else random
    samples = round(seconds * SAMPLE_RATE)
    walk = np.cumsum(generator.standard_normal(samples))
    low = walk - np.convolve(walk, np.ones(RUMBLE_SMOOTHING_SAMPLES) / RUMBLE_SMOOTHING_SAMPLES, mode="same")
    scaled = low / np.sqrt(np.mean(low**2)) * level
    return np.clip(scaled, -32768, 32767).astype(np.int16)


def quiet(seconds: float, random: np.random.Generator | None = None) -> np.ndarray:
    return at_level(seconds, BACKGROUND_LEVEL, random)


def speech(seconds: float, random: np.random.Generator | None = None) -> np.ndarray:
    return at_level(seconds, SPEECH_LEVEL, random)


def joined(*parts: np.ndarray) -> np.ndarray:
    return np.concatenate(parts)


def read_wav(path: Path) -> np.ndarray:
    with wave.open(str(path), "rb") as recording:
        frames = recording.readframes(recording.getnframes())
    return np.frombuffer(frames, dtype=np.int16)
