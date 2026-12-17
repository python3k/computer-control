from __future__ import annotations

import pytest

from conftest import build_settings
from computer_controller.modules.vc.speech_out import PowerShellWorkerProcess, SpeechOut, SpeechResult

pytestmark = pytest.mark.speech_worker

REAL_WORKER_START_BOUND_S = 30.0


def start_silent_speech(voice_volume: int | None = None, voice_rate: int | None = None) -> SpeechOut:
    settings = build_settings(say_timeout_base_s=REAL_WORKER_START_BOUND_S)
    speech = SpeechOut(settings, launch=lambda: PowerShellWorkerProcess(silent=True, voice_volume=voice_volume, voice_rate=voice_rate))
    speech.start()
    return speech


def speak_once(text: str, voice_rate: int) -> SpeechResult:
    speech = start_silent_speech(voice_volume=50, voice_rate=voice_rate)
    try:
        return speech.speak(text)
    finally:
        speech.shutdown()


@pytest.fixture
def silent_speech() -> SpeechOut:
    speech = start_silent_speech()
    yield speech
    speech.shutdown()


def test_real_worker_reports_every_word_and_finishes(silent_speech: SpeechOut) -> None:
    result = silent_speech.speak('Say "quoted" words, and café.')

    assert result.outcome == "finished"
    assert result.spoken_until_word == "café"
    assert silent_speech.worker_alive
    assert silent_speech.speaking is False


def test_real_worker_speaks_faster_at_a_higher_voice_rate() -> None:
    text = "one two three four five"

    slow = speak_once(text, voice_rate=-10)
    fast = speak_once(text, voice_rate=10)

    assert slow.outcome == "finished"
    assert fast.outcome == "finished"
    assert fast.spoken_until_word == "five"
    assert fast.spoken_s * 3 < slow.spoken_s
