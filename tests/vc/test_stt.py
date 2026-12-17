from __future__ import annotations

import json
from pathlib import Path

import numpy as np
import pytest

from conftest import build_settings
from fake_whisper import FakeWhisperBehaviour, FakeWhisperLoader
from sounds import LOOPING_TURN_JSON, at_level, joined, quiet, speech
from computer_controller.modules.vc.errors import ControllerError
from computer_controller.modules.vc.mic import PIECE_SAMPLES, SAMPLE_RATE
from computer_controller.modules.vc.stt import SpeechToText, looks_repeated, speech_pieces, split_at_pauses
from wait import wait_until

SPEECH_THRESHOLD = 150.0
GAPS_S = ((24.0, 24.5), (47.0, 47.5), (66.0, 66.5))


def long_turn_with_gaps() -> np.ndarray:
    parts = []
    position_s = 0.0
    for gap_start_s, gap_end_s in GAPS_S:
        parts.append(speech(gap_start_s - position_s))
        parts.append(quiet(gap_end_s - gap_start_s))
        position_s = gap_end_s
    parts.append(speech(70.0 - position_s))
    return joined(*parts)


def started_speech_to_text(loader: FakeWhisperLoader, model_dir: Path | None = None) -> SpeechToText:
    overrides = {} if model_dir is None else {"model_dir": model_dir}
    stt = SpeechToText(build_settings(**overrides), load=loader)
    stt.start()
    return stt


def test_a_70_second_turn_is_cut_inside_its_quiet_gaps_into_pieces_of_at_most_28_seconds() -> None:
    audio = long_turn_with_gaps()

    pieces = split_at_pauses(audio)

    assert sum(piece.size for piece in pieces) == audio.size
    assert all(piece.size <= 28 * SAMPLE_RATE for piece in pieces)
    cut_points_s = np.cumsum([piece.size for piece in pieces])[:-1] / SAMPLE_RATE
    assert len(cut_points_s) >= 2
    for cut_s in cut_points_s:
        assert any(start_s <= cut_s <= end_s for start_s, end_s in GAPS_S), f"cut at {cut_s:.2f} s is not in a quiet gap"


def test_a_turn_of_28_seconds_or_less_is_not_cut() -> None:
    audio = speech(28.0)

    pieces = split_at_pauses(audio)

    assert len(pieces) == 1


def test_a_long_turn_without_any_pause_is_still_cut_into_pieces_of_at_most_28_seconds() -> None:
    audio = speech(61.0)

    pieces = split_at_pauses(audio)

    assert sum(piece.size for piece in pieces) == audio.size
    assert all(piece.size <= 28 * SAMPLE_RATE for piece in pieces)


def test_the_recorded_whisper_loop_is_marked_repeated() -> None:
    recorded = json.loads(LOOPING_TURN_JSON.read_text(encoding="utf-8"))

    assert looks_repeated(recorded["text"])


@pytest.mark.parametrize(
    "text",
    [
        "Can you open the settings page and check the second tab?",
        "I think the delete button is too close to the save button, which is a problem.",
        "Yes, that is right.",
        "",
    ],
)
def test_normal_sentences_are_not_marked_repeated(text: str) -> None:
    assert not looks_repeated(text)


@pytest.mark.parametrize("text", ["Thank you, thank you.", "yes please yes please", "go on go on go"])
def test_a_phrase_filling_a_transcript_of_fewer_than_six_words_is_not_marked_repeated(text: str) -> None:
    assert not looks_repeated(text)


def test_one_phrase_making_up_more_than_half_of_the_words_is_marked_repeated() -> None:
    text = "go to the end, then go to the end and go to the end now"

    assert looks_repeated(text)


def test_transcribe_joins_the_pieces_and_keeps_looping_text_marked_unclear() -> None:
    loop_text = json.loads(LOOPING_TURN_JSON.read_text(encoding="utf-8"))["text"]
    loader = FakeWhisperLoader(FakeWhisperBehaviour(texts=("first part", loop_text, "last part")))
    stt = started_speech_to_text(loader)
    wait_until(lambda: stt.state == "ready")

    transcript = stt.transcribe(long_turn_with_gaps(), SPEECH_THRESHOLD)

    assert transcript.text == f"first part {loop_text} last part"
    assert transcript.unclear is True
    assert len(loader.pipeline.calls) == 3


def transcribe_heard_as(text: str, audio: np.ndarray, speech_threshold: float = SPEECH_THRESHOLD, push_to_talk: bool = False):
    loader = FakeWhisperLoader(FakeWhisperBehaviour(texts=(text,)))
    stt = started_speech_to_text(loader)
    wait_until(lambda: stt.state == "ready")
    return stt.transcribe(audio, speech_threshold, push_to_talk)


THIN_TURN = joined(quiet(0.5), speech(0.6), quiet(3.0))
FULL_TURN = joined(quiet(0.5), speech(1.5), quiet(3.0))


@pytest.mark.parametrize(
    "text",
    ["Thank you for your time.", "Thank you.", "THANK YOU!", "you", "Thanks for watching!", "Thank you for watching."],
)
def test_a_stock_phrase_from_a_turn_with_under_a_second_of_speech_is_unclear_with_its_text_kept(text: str) -> None:
    transcript = transcribe_heard_as(text, THIN_TURN)

    assert transcript.text == text
    assert transcript.unclear is True
    assert transcript.unclear_reason == "stock_phrase"


@pytest.mark.parametrize("text", ["Okay.", "Sorry.", "I'm sorry.", "Bye.", "Bye-bye!"])
def test_a_short_real_answer_from_a_thin_turn_passes_as_heard(text: str) -> None:
    transcript = transcribe_heard_as(text, THIN_TURN)

    assert transcript.unclear is False
    assert transcript.unclear_reason is None


def test_a_stock_phrase_in_a_short_push_to_talk_turn_passes_as_heard() -> None:
    held_quietly = quiet(0.6)

    transcript = transcribe_heard_as("Thank you.", held_quietly, speech_threshold=0.0, push_to_talk=True)

    assert transcript.unclear is False
    assert transcript.unclear_reason is None


def test_a_stock_phrase_from_a_turn_with_a_second_or_more_of_speech_passes_as_heard() -> None:
    transcript = transcribe_heard_as("Thank you.", FULL_TURN)

    assert transcript.unclear is False
    assert transcript.unclear_reason is None


@pytest.mark.parametrize("text", ["Thank you, that works.", "Yes.", "Sorry, I meant the other one."])
def test_other_text_from_a_thin_turn_passes_as_heard(text: str) -> None:
    transcript = transcribe_heard_as(text, THIN_TURN)

    assert transcript.unclear is False
    assert transcript.unclear_reason is None


def test_the_speech_counted_is_the_pieces_above_the_turns_speech_threshold() -> None:
    short_word_then_murmur = joined(quiet(0.5), speech(0.3), at_level(1.5, 200), quiet(3.0))

    under_a_high_threshold = transcribe_heard_as("Thank you.", short_word_then_murmur, speech_threshold=400.0)
    under_a_low_threshold = transcribe_heard_as("Thank you.", short_word_then_murmur, speech_threshold=150.0)

    assert under_a_high_threshold.unclear_reason == "stock_phrase"
    assert under_a_low_threshold.unclear_reason is None


def test_a_looping_transcript_is_unclear_by_repetition() -> None:
    loop_text = json.loads(LOOPING_TURN_JSON.read_text(encoding="utf-8"))["text"]

    transcript = transcribe_heard_as(loop_text, FULL_TURN)

    assert transcript.unclear_reason == "repetition"


def test_transcribe_sends_samples_scaled_to_minus_one_to_one() -> None:
    loader = FakeWhisperLoader()
    stt = started_speech_to_text(loader)
    wait_until(lambda: stt.state == "ready")
    one_frame = np.tile(np.array([16384, -32768, 0], dtype=np.int16), PIECE_SAMPLES // 3)

    stt.transcribe(one_frame, SPEECH_THRESHOLD)

    assert len(loader.pipeline.calls) == 1
    assert loader.pipeline.calls[0][:3] == [0.5, -1.0, 0.0]
    assert len(loader.pipeline.calls[0]) == PIECE_SAMPLES


def test_trailing_quiet_beyond_half_a_second_is_trimmed_so_no_piece_is_only_silence() -> None:
    audio = joined(speech(26.0), quiet(3.0))

    pieces = speech_pieces(audio, SPEECH_THRESHOLD)

    assert len(pieces) == 1
    assert abs(pieces[0].size / SAMPLE_RATE - 26.5) < 0.05


def test_a_piece_without_any_speech_is_not_sent_to_whisper() -> None:
    silence = np.zeros(round(0.3 * SAMPLE_RATE), dtype=np.int16)
    audio = joined(speech(5.0), quiet(19.0), silence, quiet(23.7), silence, quiet(16.7), speech(5.0))

    pieces = speech_pieces(audio, SPEECH_THRESHOLD)

    assert len(split_at_pauses(audio)) == 3
    assert len(pieces) == 2
    assert all(np.sqrt(np.mean(piece.astype(np.float32) ** 2)) > SPEECH_THRESHOLD for piece in pieces)


def test_a_turn_with_no_speech_at_all_sends_nothing_to_whisper() -> None:
    loader = FakeWhisperLoader()
    stt = started_speech_to_text(loader)
    wait_until(lambda: stt.state == "ready")

    transcript = stt.transcribe(quiet(4.0), SPEECH_THRESHOLD)

    assert transcript.text == ""
    assert loader.pipeline.calls == []


def test_whisper_is_loaded_once_from_the_model_folder_on_the_configured_device() -> None:
    loader = FakeWhisperLoader()
    stt = started_speech_to_text(loader)

    wait_until(lambda: stt.state == "ready")

    assert loader.loads == [(build_settings().model_dir, "NPU")]
    assert stt.status()["state"] == "ready"


def test_while_loading_the_engine_is_not_ready() -> None:
    loader = FakeWhisperLoader(FakeWhisperBehaviour(hold_load=True))
    stt = started_speech_to_text(loader)

    with pytest.raises(ControllerError) as raised:
        stt.require_ready()

    loader.release.set()
    assert raised.value.code == "ENGINE_NOT_READY"
    assert "loading" in raised.value.message


def test_a_missing_model_folder_is_reported_as_an_error(tmp_path: Path) -> None:
    missing = tmp_path / "no-model"
    stt = started_speech_to_text(FakeWhisperLoader(), model_dir=missing)

    wait_until(lambda: stt.state == "error")

    assert str(missing) in stt.status()["error"]
    with pytest.raises(ControllerError) as raised:
        stt.require_ready()
    assert raised.value.code == "ENGINE_NOT_READY"


def test_a_pipeline_that_fails_to_load_is_reported_as_an_error() -> None:
    stt = started_speech_to_text(FakeWhisperLoader(FakeWhisperBehaviour(load_error="NPU compile failed")))

    wait_until(lambda: stt.state == "error")

    assert stt.status()["error"] == "NPU compile failed"
