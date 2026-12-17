from __future__ import annotations

import os

import pytest

from conftest import build_settings
from sounds import SENTENCE_WAV, joined, quiet, read_wav
from computer_controller.api.vc import DEFAULT_SPEECH_TO_TEXT_MODEL, MODULE_MODEL_DIR
from computer_controller.modules.vc.stt import SpeechToText
from wait import wait_until

DEFAULT_MODEL_DIR = MODULE_MODEL_DIR / DEFAULT_SPEECH_TO_TEXT_MODEL

pytestmark = [
    pytest.mark.whisper,
    pytest.mark.skipif(not DEFAULT_MODEL_DIR.is_dir(), reason=f"no Whisper model in {DEFAULT_MODEL_DIR}"),
]

DEVICE = os.getenv("VC_TEST_WHISPER_DEVICE", "CPU")
LOAD_LIMIT_S = 120.0
SPEECH_THRESHOLD = 150.0


def test_real_whisper_transcribes_the_windows_voice_sentence() -> None:
    stt = SpeechToText(build_settings(model_dir=DEFAULT_MODEL_DIR, device=DEVICE))
    stt.start()
    wait_until(lambda: stt.state != "loading", limit_s=LOAD_LIMIT_S)
    assert stt.state == "ready", stt.status()["error"]

    transcript = stt.transcribe(joined(quiet(0.5), read_wav(SENTENCE_WAV), quiet(1.0)), SPEECH_THRESHOLD)

    words = transcript.text.lower()
    assert "quick brown fox" in words
    assert "lazy dog" in words
    assert transcript.unclear is False
