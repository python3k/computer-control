from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from conftest import build_settings
from fake_speech_detector import FakeSpeechScorerBehaviour, FakeSpeechScorerLoader
from sounds import SENTENCE_WAV, at_level, joined, quiet, read_wav, rumble
from test_turn_detector import TURN_SETTINGS, feed_all, scaled_to_peak
from computer_controller.api.vc import MODULE_SPEECH_DETECTOR_DIR as DEFAULT_SPEECH_DETECTOR_DIR
from computer_controller.modules.vc.mic import PIECE_SAMPLES, SAMPLE_RATE
from computer_controller.modules.vc.speech_detector import CHUNK_SAMPLES, MODEL_FILE, SpeechDetector
from computer_controller.modules.vc.turns import TurnDetector
from wait import wait_until

PIECE_S = PIECE_SAMPLES / SAMPLE_RATE
USERS_INTERRUPTING_PEAK = 5200
LOUD_NOISE_LEVEL = 4000


def started_speech_detector(loader: FakeSpeechScorerLoader, **overrides) -> SpeechDetector:
    detector = SpeechDetector(build_settings(**overrides), load=loader)
    detector.start()
    wait_until(lambda: detector.state != "loading")
    return detector


def score_all(detector: SpeechDetector, audio: np.ndarray) -> list[float | None]:
    return [detector.score(audio[start:start + PIECE_SAMPLES]) for start in range(0, audio.size, PIECE_SAMPLES)]


def test_pieces_are_gathered_into_the_models_chunks_and_each_piece_gets_the_latest_score() -> None:
    loader = FakeSpeechScorerLoader(FakeSpeechScorerBehaviour(score=0.7))
    detector = started_speech_detector(loader)

    scores = score_all(detector, quiet(16 * PIECE_S))

    assert loader.scorer.chunk_sizes == [CHUNK_SAMPLES] * 15
    assert scores == [None] + [0.7] * 15


def test_a_new_microphone_open_makes_the_model_forget_what_it_heard() -> None:
    loader = FakeSpeechScorerLoader()
    detector = started_speech_detector(loader)
    score_all(detector, quiet(PIECE_S))

    detector.reset()
    first_score = detector.score(quiet(PIECE_S))

    assert loader.scorer.resets == 1
    assert first_score is None
    assert loader.scorer.chunk_sizes == []


def test_status_reports_the_ready_detector_like_the_whisper_engine() -> None:
    detector = started_speech_detector(FakeSpeechScorerLoader())

    status = detector.status()

    assert status["load_s"] is not None
    assert {**status, "load_s": None} == {"engine": "silero-vad-openvino", "model": "data", "device": "CPU", "state": "ready", "error": None, "load_s": None}


def test_switched_off_the_detector_never_loads_and_scores_nothing() -> None:
    loader = FakeSpeechScorerLoader()
    detector = SpeechDetector(build_settings(speech_detector_on=False), load=loader)
    detector.start()

    score = detector.score(quiet(PIECE_S))

    assert detector.state == "off"
    assert loader.loads == []
    assert score is None
    assert detector.status()["state"] == "off"


def test_a_detector_that_fails_to_load_reports_the_error_and_scores_nothing() -> None:
    detector = started_speech_detector(FakeSpeechScorerLoader(FakeSpeechScorerBehaviour(load_error="model is corrupt")))

    score = detector.score(quiet(PIECE_S))

    assert detector.status()["state"] == "error"
    assert detector.status()["error"] == "model is corrupt"
    assert score is None


def test_a_missing_model_folder_is_reported_without_trying_to_load(tmp_path: Path) -> None:
    loader = FakeSpeechScorerLoader()
    missing = tmp_path / "no-such-model"

    detector = started_speech_detector(loader, speech_detector_dir=missing)

    assert detector.state == "error"
    assert detector.status()["error"] == f"model folder not found: {missing}"
    assert loader.loads == []


def test_a_detector_that_fails_while_scoring_falls_back_to_no_score_and_reports_it() -> None:
    detector = started_speech_detector(FakeSpeechScorerLoader(FakeSpeechScorerBehaviour(score_error="inference failed")))

    scores = score_all(detector, quiet(3 * PIECE_S))

    assert scores == [None, None, None]
    assert detector.status()["state"] == "error"
    assert detector.status()["error"] == "inference failed"


real_model = pytest.mark.skipif(not (DEFAULT_SPEECH_DETECTOR_DIR / MODEL_FILE).is_file(), reason=f"no speech detector model in {DEFAULT_SPEECH_DETECTOR_DIR}")


def real_speech_detector() -> SpeechDetector:
    detector = SpeechDetector(build_settings(speech_detector_dir=DEFAULT_SPEECH_DETECTOR_DIR))
    detector.start()
    wait_until(lambda: detector.state != "loading", limit_s=30.0)
    assert detector.state == "ready", detector.status()["error"]
    return detector


def barges_in_with_the_real_detector(audio: np.ndarray) -> bool:
    speech_detector = real_speech_detector()
    turn_detector = TurnDetector(TURN_SETTINGS)
    feed_all(turn_detector, quiet(0.51))
    for start in range(0, audio.size, PIECE_SAMPLES):
        piece = audio[start:start + PIECE_SAMPLES]
        turn_detector.feed(piece, speaking=True, speech_score=speech_detector.score(piece))
    return turn_detector.take_barge_in() is not None


@pytest.mark.speech_detector
@real_model
def test_the_real_detector_stops_vc_for_a_voice_talking_over_it() -> None:
    users_voice = scaled_to_peak(read_wav(SENTENCE_WAV), USERS_INTERRUPTING_PEAK)

    assert barges_in_with_the_real_detector(joined(quiet(0.3), users_voice))


@pytest.mark.speech_detector
@real_model
def test_the_real_detector_stops_vc_for_a_voice_over_road_rumble() -> None:
    users_voice = scaled_to_peak(read_wav(SENTENCE_WAV), USERS_INTERRUPTING_PEAK)
    voice_over_rumble = np.clip(users_voice.astype(np.int32) + rumble(users_voice.size / SAMPLE_RATE, 800), -32768, 32767).astype(np.int16)

    assert barges_in_with_the_real_detector(joined(rumble(0.3, 800), voice_over_rumble))


@pytest.mark.speech_detector
@real_model
@pytest.mark.parametrize("noise", ["hiss", "rumble"])
def test_the_real_detector_lets_loud_noise_that_is_not_speech_pass_without_stopping_vc(noise: str) -> None:
    loud_noise = at_level(3.0, LOUD_NOISE_LEVEL) if noise == "hiss" else rumble(3.0, LOUD_NOISE_LEVEL)

    assert not barges_in_with_the_real_detector(loud_noise)
