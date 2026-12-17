from __future__ import annotations

from dataclasses import replace

import numpy as np

from conftest import build_settings
from fake_microphone import FakeMicrophoneOpener
from sounds import at_level, joined, quiet, speech
from test_turn_detector import TURN_SETTINGS, feed_all
from computer_controller.modules.vc.mic import PIECE_SAMPLES, SAMPLE_RATE
from computer_controller.modules.vc.speech_in import AudioLoop
from computer_controller.modules.vc.turns import FinishedTurn, TurnDetector, TurnSettings

TALK_OVER_LEVEL = 5000.0


def pieces(seconds: float) -> int:
    return round(seconds * SAMPLE_RATE / PIECE_SAMPLES)


def feed_held(detector: TurnDetector, audio: np.ndarray, key_down: bool, speaking: bool = False, new_answer: bool = False) -> list[FinishedTurn]:
    turns = []
    for start in range(0, audio.size, PIECE_SAMPLES):
        piece = audio[start:start + PIECE_SAMPLES]
        turn = detector.feed(piece, speaking, False, new_answer and start == 0, key_down)
        if turn is not None:
            turns.append(turn)
    return turns


def hold_for(detector: TurnDetector, held_pieces: int) -> list[FinishedTurn]:
    held = feed_held(detector, quiet(held_pieces * PIECE_SAMPLES / SAMPLE_RATE), key_down=True)
    released = feed_held(detector, quiet(PIECE_SAMPLES / SAMPLE_RATE), key_down=False)
    return held + released


def test_a_hold_the_key_thread_may_still_call_a_tap_makes_no_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_held(detector, quiet(0.6), key_down=False)

    turns = hold_for(detector, pieces(0.42))

    assert turns == []


def test_a_hold_clearly_longer_than_a_tap_is_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_held(detector, quiet(0.6), key_down=False)

    turns = hold_for(detector, pieces(0.48))

    assert [turn.ended for turn in turns] == ["key_released"]


def test_talking_over_a_new_answer_still_stops_vc_while_the_key_stays_held_past_the_safety_cap() -> None:
    detector = TurnDetector(replace(TURN_SETTINGS, max_turn_s=1.0))
    feed_held(detector, quiet(0.6), key_down=False)

    capped = feed_held(detector, quiet(1.2), key_down=True)
    before_answer = detector.take_barge_in()
    feed_held(detector, at_level(0.3, TALK_OVER_LEVEL), key_down=True, speaking=True, new_answer=True)
    talked_over = detector.take_barge_in()

    assert [turn.ended for turn in capped] == ["safety_cap"]
    assert before_answer is None
    assert talked_over is not None


def test_a_mute_that_sent_its_turn_is_reported_once_and_does_not_end_the_next_turn() -> None:
    settings = build_settings()
    reported: list[int] = []
    handed_on: list[FinishedTurn] = []
    audio_loop = AudioLoop(settings, FakeMicrophoneOpener(), lambda turn, _: handed_on.append(turn), lambda *_: None, lambda *_: None, None, reported.append)
    detector = TurnDetector(TurnSettings.from_settings(settings))

    audio_loop.close_after_sending_the_turn()
    audio_loop._report_sent_and_closed()
    audio_loop._report_sent_and_closed()
    feed_all(detector, joined(quiet(0.6), speech(0.3)))
    audio_loop._send_turn_being_heard(detector)

    assert reported == [0]
    assert handed_on == []
    assert detector.turn_in_progress


def test_ending_a_push_to_talk_turn_held_long_enough_sends_it_as_ended_by_the_key() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_held(detector, quiet(0.6), key_down=False)
    feed_held(detector, quiet(pieces(0.6) * PIECE_SAMPLES / SAMPLE_RATE), key_down=True)

    turn = detector.end_turn_now()

    assert turn is not None
    assert (turn.ended, turn.push_to_talk) == ("key", True)
    assert not detector.turn_in_progress


def test_ending_a_push_to_talk_turn_shorter_than_a_tap_makes_no_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_held(detector, quiet(0.6), key_down=False)
    feed_held(detector, quiet(pieces(0.3) * PIECE_SAMPLES / SAMPLE_RATE), key_down=True)

    turn = detector.end_turn_now()

    assert turn is None
    assert not detector.turn_in_progress
