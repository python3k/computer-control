from __future__ import annotations

from dataclasses import replace

import numpy as np
import pytest

from sounds import SENTENCE_WAV, at_level, joined, quiet, read_wav, speech
from computer_controller.modules.vc.mic import PIECE_SAMPLES, SAMPLE_RATE, frame_levels, loudness
from computer_controller.modules.vc.turns import MIN_SPEECH_LEVEL, FinishedTurn, TurnDetector, TurnSettings

STEADY_NOISE_S = 10.0
TURN_SETTINGS = TurnSettings(silence_s=3.0, max_turn_s=120.0, steady_noise_s=STEADY_NOISE_S, steady_noise_ratio=1.5, barge_level=2400.0, barge_window=10, barge_min_loud=5, barge_speech_score=0.5)
PIECE_S = PIECE_SAMPLES / SAMPLE_RATE


def detector_capped_at(max_turn_s: float) -> TurnDetector:
    settings = replace(TURN_SETTINGS, max_turn_s=max_turn_s)
    return TurnDetector(settings)


def feed_all(detector: TurnDetector, audio: np.ndarray, speaking: bool = False, in_echo_tail: bool = False) -> list[FinishedTurn]:
    turns = []
    for start in range(0, audio.size, PIECE_SAMPLES):
        piece = audio[start:start + PIECE_SAMPLES]
        turn = detector.feed(piece, speaking, in_echo_tail)
        if turn is not None:
            turns.append(turn)
    return turns


def test_speech_threshold_is_three_times_background_but_at_least_150() -> None:
    quiet_room = TurnDetector(TURN_SETTINGS)
    noisy_room = TurnDetector(TURN_SETTINGS)
    noisy_audio = at_level(17 * PIECE_S, 100)

    feed_all(quiet_room, at_level(0.5, 20))
    feed_all(noisy_room, noisy_audio)
    noisy_background = float(np.median(frame_levels(noisy_audio)))

    assert quiet_room.speech_threshold == 150.0
    assert noisy_room.speech_threshold == pytest.approx(3 * noisy_background, rel=1e-4)
    assert 250 < noisy_room.speech_threshold < 350


def test_the_background_falls_during_quiet_so_softer_speech_starts_a_turn_later() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, at_level(0.51, 100))
    measured_threshold = detector.speech_threshold

    feed_all(detector, joined(at_level(6.0, 20), at_level(0.3, 250)))

    assert measured_threshold > 250
    assert detector.speech_threshold < 200
    assert detector.turn_in_progress


def test_the_background_rises_only_slowly_during_quiet() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, at_level(0.51, 20))

    feed_all(detector, at_level(2.0, 140))

    assert detector.background_level < 40
    assert detector.speech_threshold == 150.0


def test_speech_inside_a_turn_never_raises_the_background() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, at_level(0.51, 20))
    measured_background = detector.background_level

    feed_all(detector, joined(speech(5.0), at_level(2.5, 100), speech(1.0)))

    assert detector.turn_in_progress
    assert detector.background_level == measured_background


def test_turn_starts_after_three_loud_pieces_not_two() -> None:
    two_pieces = TurnDetector(TURN_SETTINGS)
    three_pieces = TurnDetector(TURN_SETTINGS)

    feed_all(two_pieces, joined(quiet(0.5), speech(2 * PIECE_S), quiet(0.3)))
    feed_all(three_pieces, joined(quiet(0.5), speech(3 * PIECE_S)))

    assert not two_pieces.turn_in_progress
    assert three_pieces.turn_in_progress


def test_loud_background_during_measuring_does_not_start_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    feed_all(detector, speech(0.5))

    assert not detector.turn_in_progress


def test_three_seconds_of_quiet_end_the_turn_and_keep_the_pre_roll() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    speech_starts_at = round(2.52 * SAMPLE_RATE)
    stream = joined(quiet(2.52), speech(0.99), quiet(3.3))

    turns = feed_all(detector, stream)

    assert len(turns) == 1
    assert turns[0].ended == "silence"
    audio = turns[0].audio
    detected_at = speech_starts_at + 3 * PIECE_SAMPLES
    turn_starts_at = detected_at - round(1.5 * SAMPLE_RATE)
    assert np.array_equal(audio, stream[turn_starts_at:turn_starts_at + audio.size])
    assert abs(turns[0].audio_s - (1.5 - 3 * PIECE_S + 0.99 + 3.0)) < 1.5 * PIECE_S
    assert not detector.turn_in_progress


def test_short_pauses_do_not_end_the_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    turns = feed_all(detector, joined(quiet(0.5), speech(1.0), quiet(2.5), speech(1.0), quiet(2.5)))

    assert turns == []
    assert detector.turn_in_progress


def test_a_turn_longer_than_the_cap_ends_at_the_cap() -> None:
    detector = detector_capped_at(5.0)

    turns = feed_all(detector, joined(quiet(0.5), speech(8.0)))

    assert len(turns) == 1
    assert turns[0].ended == "safety_cap"
    assert abs(turns[0].audio_s - 5.0) < 2 * PIECE_S


def test_the_next_turn_starts_fresh_after_one_ended() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    turns = feed_all(detector, joined(quiet(0.5), speech(1.0), quiet(3.1), speech(0.5), quiet(3.1)))

    assert [turn.ended for turn in turns] == ["silence", "silence"]
    assert turns[1].audio_s < 4.0


def test_a_spoken_sentence_from_the_windows_voice_is_one_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    sentence = read_wav(SENTENCE_WAV)

    turns = feed_all(detector, joined(quiet(1.0), sentence, quiet(3.5)))

    assert len(turns) == 1
    assert turns[0].ended == "silence"
    assert turns[0].audio_s > sentence.size / SAMPLE_RATE


def varied_speech(seconds: float) -> np.ndarray:
    syllable_s = 0.15
    random = np.random.default_rng(11)
    syllables = [at_level(syllable_s, float(level)) for level in np.exp(random.uniform(np.log(300), np.log(6000), round(seconds / syllable_s)))]
    return joined(*syllables)


def test_steady_noise_above_the_threshold_is_learned_as_the_new_background_and_never_becomes_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    turns = feed_all(detector, joined(quiet(0.51), at_level(300.0, 500)))

    assert [turn.ended for turn in turns] == ["noise"]
    assert turns[0].audio.size == 0
    assert 450 < detector.background_level < 550
    assert not detector.turn_in_progress


@pytest.mark.parametrize(
    ("before_speech", "speech_s"),
    [
        (quiet(0.0), 3.0),
        (at_level(3.0, 500), 2.0),
        (at_level(5.0, 500), 0.8),
    ],
    ids=["speech_then_quiet_then_noise", "speech_inside_noise", "a_short_yes_inside_noise"],
)
def test_speech_in_a_turn_that_ends_in_steady_noise_is_kept_and_only_the_noise_is_dropped(before_speech: np.ndarray, speech_s: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    gap = quiet(0.5) if before_speech.size == 0 else at_level(0.0, 500)

    turns = feed_all(detector, joined(quiet(0.51), before_speech, speech(speech_s), gap, at_level(20.0, 500)))

    assert [turn.ended for turn in turns] == ["noise"]
    kept = turns[0]
    assert kept.audio_s >= speech_s
    assert kept.audio_s < speech_s + 5.0 + 1.5 + STEADY_NOISE_S
    assert loudness(kept.audio) > 500
    assert max(frame_levels(kept.audio)) > 2500
    assert kept.speech_threshold > 1000
    assert 450 < detector.background_level < 550


def test_long_speech_past_the_safety_cap_does_not_become_the_background() -> None:
    detector = detector_capped_at(20.0)

    turns = feed_all(detector, joined(quiet(0.51), varied_speech(32.0), quiet(3.3)))

    assert [turn.ended for turn in turns] == ["safety_cap", "silence"]
    assert detector.speech_threshold == 150.0
    assert turns[1].audio_s > 12.0


def test_the_windows_voice_speaking_for_a_minute_is_never_dropped_as_noise() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    sentence = read_wav(SENTENCE_WAV)
    a_minute_of_sentences = joined(*[joined(sentence, quiet(0.3)) for _ in range(16)])

    turns = feed_all(detector, joined(quiet(0.51), a_minute_of_sentences, quiet(3.3)))

    assert [turn.ended for turn in turns] == ["silence"]


def test_a_long_varied_turn_is_never_dropped_as_noise() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    turns = feed_all(detector, joined(quiet(0.51), varied_speech(60.0), quiet(3.3)))

    assert [turn.ended for turn in turns] == ["silence"]
    assert turns[0].audio_s > 60.0


def test_a_turn_ended_by_the_safety_cap_sets_the_background_from_its_last_two_seconds() -> None:
    detector = detector_capped_at(5.0)

    turns = feed_all(detector, joined(quiet(0.51), at_level(5.5, 1000)))

    assert [turn.ended for turn in turns] == ["safety_cap"]
    assert 900 < detector.background_level < 1100
    assert detector.speech_threshold > 2700


def test_vc_hearing_the_onset_burst_of_its_own_voice_never_starts_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    while_speaking = feed_all(detector, joined(at_level(0.5, 700), at_level(5.0, 6)), speaking=True)
    after_speaking = feed_all(detector, quiet(3.3))

    assert while_speaking == []
    assert after_speaking == []
    assert not detector.turn_in_progress
    assert detector.take_barge_in() is None
    assert 650 < detector.last_answer_loudest_level < 900


def test_while_vc_speaks_sound_above_the_speech_threshold_but_below_the_barge_level_never_starts_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    turns = feed_all(detector, at_level(3.0, 2000), speaking=True)

    assert detector.speech_threshold == 150.0
    assert turns == []
    assert not detector.turn_in_progress


def pieces_at(levels: list[float]) -> np.ndarray:
    pieces = [at_level(PIECE_S, level) for level in levels]
    return joined(*pieces)


@pytest.mark.parametrize(
    ("levels", "barges_in"),
    [
        ([4000] * 4, False),
        ([4000, 20] * 5, True),
        ([4000, 20, 20] * 6, False),
    ],
    ids=["four_loud_pieces", "five_loud_of_ten_with_dips", "loud_pieces_spread_wider_than_the_window"],
)
def test_a_barge_in_needs_five_of_the_last_ten_pieces_above_the_bar(levels: list[float], barges_in: bool) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    feed_all(detector, joined(quiet(33 * PIECE_S), pieces_at(levels), quiet(0.3)), speaking=True)
    barge_in_loudest = detector.take_barge_in()

    assert detector.turn_in_progress is barges_in
    assert (barge_in_loudest is not None) is barges_in
    if barges_in:
        assert barge_in_loudest > TURN_SETTINGS.barge_level
        assert detector.take_barge_in() is None


def feed_all_scored(detector: TurnDetector, audio: np.ndarray, speech_score: float | None) -> None:
    for start in range(0, audio.size, PIECE_SAMPLES):
        piece = audio[start:start + PIECE_SAMPLES]
        detector.feed(piece, speaking=True, speech_score=speech_score)


@pytest.mark.parametrize(
    ("level", "speech_score", "barges_in"),
    [
        (4000, 0.1, False),
        (4000, 0.49, False),
        (4000, 0.5, True),
        (4000, 0.9, True),
        (2000, 0.9, False),
        (4000, None, True),
    ],
    ids=["loud_noise", "loud_just_under_the_speech_score", "loud_at_the_speech_score", "loud_speech", "speech_below_the_bar", "no_score_goes_by_loudness"],
)
def test_a_barge_in_needs_pieces_both_above_the_bar_and_scored_as_speech(level: float, speech_score: float | None, barges_in: bool) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    feed_all_scored(detector, joined(quiet(0.3), at_level(1.0, level)), speech_score)

    assert (detector.take_barge_in() is not None) is barges_in
    assert detector.turn_in_progress is barges_in


def test_loud_noise_scored_as_noise_does_not_stop_vc_while_a_turn_is_already_running() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, speech(0.5))

    feed_all_scored(detector, at_level(1.0, 4000), 0.1)

    assert detector.turn_in_progress
    assert detector.take_barge_in() is None


def scaled_to_peak(audio: np.ndarray, peak_level: float) -> np.ndarray:
    factor = peak_level / float(np.max(frame_levels(audio)))
    scaled = np.clip(audio.astype(np.float32) * factor, -32768, 32767)
    return scaled.astype(np.int16)


def test_a_real_uneven_voice_at_the_users_measured_level_barges_in() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    sentence = read_wav(SENTENCE_WAV)
    users_voice = scaled_to_peak(sentence, 5200)
    feed_all(detector, quiet(0.51))

    feed_all(detector, joined(quiet(0.3), users_voice), speaking=True)

    assert detector.take_barge_in() is not None
    assert detector.turn_in_progress


USERS_INTERRUPTING_PEAK = 5200
VC_ECHO_ONSET_S = 0.5
VC_ECHO_ONSET_LEVEL = 700
VC_ECHO_LEVEL = 6


def users_voice(peak_level: float, sentences: int, pause_s: float = 0.3) -> np.ndarray:
    sentence = scaled_to_peak(read_wav(SENTENCE_WAV), peak_level)
    return joined(*[joined(sentence, quiet(pause_s)) for _ in range(sentences)])


def with_vcs_echo(users_audio: np.ndarray) -> np.ndarray:
    onset = at_level(VC_ECHO_ONSET_S, VC_ECHO_ONSET_LEVEL)
    rest = at_level(users_audio.size / SAMPLE_RATE, VC_ECHO_LEVEL)
    echo = joined(onset, rest)[:users_audio.size]
    mixed = users_audio.astype(np.int32) + echo.astype(np.int32)
    return np.clip(mixed, -32768, 32767).astype(np.int16)


def without_quiet_edges(audio: np.ndarray) -> np.ndarray:
    loud_pieces = np.flatnonzero(frame_levels(audio) > MIN_SPEECH_LEVEL)
    first = int(loud_pieces[0]) * PIECE_SAMPLES
    last = (int(loud_pieces[-1]) + 1) * PIECE_SAMPLES
    return audio[first:last]


def seconds_of(audio: np.ndarray) -> float:
    return audio.size / SAMPLE_RATE


@pytest.mark.parametrize("peak_level", [USERS_INTERRUPTING_PEAK], ids=["the_users_measured_interrupting_voice"])
def test_words_the_user_goes_on_with_while_vc_answers_a_turn_ended_by_a_thinking_pause_become_a_turn(peak_level: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    first_turns = feed_all(detector, joined(quiet(0.51), users_voice(USERS_INTERRUPTING_PEAK, 2), quiet(3.3)))
    feed_all(detector, quiet(1.0))
    going_on = users_voice(peak_level, 2)

    turns_over_vc = feed_all(detector, with_vcs_echo(going_on), speaking=True)
    turns_in_tail = feed_all(detector, quiet(0.8), in_echo_tail=True)
    turns_after = feed_all(detector, quiet(3.3))
    later_turns = turns_over_vc + turns_in_tail + turns_after

    assert [turn.ended for turn in first_turns] == ["silence"]
    assert len(later_turns) == 1
    assert later_turns[0].audio_s > seconds_of(going_on)


def vcs_answer_after_the_turn() -> np.ndarray:
    return with_vcs_echo(quiet(3.0))


@pytest.mark.parametrize("peak_level", [3500, 2000], ids=["a_normal_voice", "a_softer_voice"])
def test_words_the_user_goes_on_with_before_vc_answers_a_turn_ended_by_a_thinking_pause_become_a_turn_and_vc_speaks_after_it(peak_level: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    first_turns = feed_all(detector, joined(quiet(0.51), users_voice(USERS_INTERRUPTING_PEAK, 2), quiet(3.3)))
    feed_all(detector, quiet(1.0))
    going_on = users_voice(peak_level, 2)

    turns_going_on = feed_all(detector, joined(going_on, quiet(3.3)))
    turns_over_vc = feed_all(detector, vcs_answer_after_the_turn(), speaking=True)
    turns_in_tail = feed_all(detector, quiet(0.8), in_echo_tail=True)

    assert [turn.ended for turn in first_turns] == ["silence"]
    assert [turn.ended for turn in turns_going_on] == ["silence"]
    assert turns_going_on[0].audio_s > seconds_of(going_on)
    assert turns_over_vc + turns_in_tail == []


@pytest.mark.parametrize("peak_level", [USERS_INTERRUPTING_PEAK, 3500], ids=["the_users_measured_interrupting_voice", "a_normal_voice"])
def test_a_turn_still_running_when_vc_starts_answering_keeps_everything_the_user_goes_on_saying(peak_level: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    before_vc = users_voice(peak_level, 1)
    over_vc = users_voice(peak_level, 3)

    turns_before_vc = feed_all(detector, joined(quiet(0.51), before_vc))
    turns_over_vc = feed_all(detector, with_vcs_echo(over_vc), speaking=True)
    turns_in_tail = feed_all(detector, quiet(0.8), in_echo_tail=True)
    turns_after = feed_all(detector, quiet(3.3))
    turns = turns_before_vc + turns_over_vc + turns_in_tail + turns_after

    assert len(turns) == 1
    assert turns[0].audio_s > seconds_of(before_vc) + seconds_of(over_vc)


@pytest.mark.parametrize("peak_level", [2000], ids=["a_softer_voice"])
def test_a_turn_vc_waits_for_keeps_everything_the_user_goes_on_saying_and_vc_speaks_after_it(peak_level: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    before_vc_would_have_started = users_voice(peak_level, 1)
    going_on = users_voice(peak_level, 3)

    turns_while_vc_waits = feed_all(detector, joined(quiet(0.51), before_vc_would_have_started, going_on, quiet(3.3)))
    turns_over_vc = feed_all(detector, vcs_answer_after_the_turn(), speaking=True)
    turns_in_tail = feed_all(detector, quiet(0.8), in_echo_tail=True)

    assert [turn.ended for turn in turns_while_vc_waits] == ["silence"]
    assert turns_while_vc_waits[0].audio_s > seconds_of(before_vc_would_have_started) + seconds_of(going_on)
    assert turns_over_vc + turns_in_tail == []


@pytest.mark.parametrize("peak_level", [3500, 2000], ids=["a_normal_voice", "a_softer_voice"])
def test_a_long_turn_with_thinking_pauses_under_three_seconds_stays_one_turn(peak_level: float) -> None:
    detector = TurnDetector(TURN_SETTINGS)
    sentence = without_quiet_edges(scaled_to_peak(read_wav(SENTENCE_WAV), peak_level))
    pauses_s = [0.5, 1.5, 2.5, 2.8, 0.4, 2.7, 1.0, 2.8]
    long_turn = joined(*[joined(sentence, quiet(pause_s)) for pause_s in pauses_s])

    turns = feed_all(detector, joined(quiet(0.51), long_turn, quiet(3.3)))

    assert [turn.ended for turn in turns] == ["silence"]
    assert turns[0].audio_s > seconds_of(long_turn)


def test_a_barge_in_turn_starts_with_the_pre_roll_and_is_marked_as_barged_in() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, joined(quiet(1.0), at_level(0.5, 4000)), speaking=True)

    turns = feed_all(detector, joined(at_level(0.5, 4000), quiet(3.3)))

    assert [turn.ended for turn in turns] == ["silence"]
    assert turns[0].barged_in is True
    assert turns[0].audio_s > 1.5 + 0.2 + 3.0


def test_a_learned_loud_background_raises_the_barge_level() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, at_level(0.51, 800))

    below = feed_all(detector, at_level(1.0, 2800), speaking=True)
    turn_in_progress_below = detector.turn_in_progress
    feed_all(detector, at_level(0.5, 4500), speaking=True)

    assert 3000 < detector.barge_level < 3400
    assert below == []
    assert turn_in_progress_below is False
    assert detector.turn_in_progress


def test_a_barge_in_turn_that_turns_into_steady_noise_is_still_delivered() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, at_level(0.6, 3000), speaking=True)

    turns = feed_all(detector, at_level(12.0, 3000))

    assert [turn.ended for turn in turns] == ["noise"]
    assert turns[0].barged_in is True
    assert turns[0].audio.size > 0
    assert 2500 < detector.background_level < 3500


def test_a_user_still_talking_when_vc_starts_can_stop_vc_by_talking_over_it() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, joined(quiet(0.51), speech(1.0)))

    feed_all(detector, joined(quiet(0.5), at_level(0.5, 5000)), speaking=True)
    barge_in_loudest = detector.take_barge_in()
    turns = feed_all(detector, quiet(3.3))

    assert barge_in_loudest is not None
    assert [turn.barged_in for turn in turns] == [True]


def test_a_short_user_turn_before_vc_speaks_ends_by_the_quiet_rule_and_does_not_swallow_vcs_echo() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, joined(quiet(0.51), speech(1.0), quiet(0.5)))
    eight_sentences = joined(*[joined(at_level(0.5, 700), at_level(1.5, 6)) for _ in range(8)])

    turns = feed_all(detector, eight_sentences, speaking=True)

    assert [turn.ended for turn in turns] == ["silence"]
    assert turns[0].audio_s < 1.5 + 1.0 + 3.1
    assert turns[0].barged_in is False
    assert detector.take_barge_in() is None
    assert not detector.turn_in_progress


def test_loud_pieces_just_before_vc_speaks_do_not_count_once_it_has_stopped() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    feed_all(detector, pieces_at([1000, 1000]))
    feed_all(detector, quiet(PIECE_S), speaking=True)
    feed_all(detector, pieces_at([1000]))

    assert not detector.turn_in_progress


def test_loud_pieces_at_the_end_of_one_answer_do_not_count_towards_a_barge_in_on_the_next() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))

    feed_all(detector, pieces_at([4000] * 4), speaking=True)
    feed_all(detector, quiet(1.0))
    feed_all(detector, pieces_at([4000]), speaking=True)

    assert detector.take_barge_in() is None
    assert not detector.turn_in_progress


def test_a_microphone_opened_while_vc_speaks_measures_the_background_only_once_vc_is_silent() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    feed_all(detector, at_level(0.5, 700), speaking=True)
    during_speaking = (detector.background_level, detector.speech_threshold, detector.barge_level)
    turns = feed_all(detector, quiet(1.2))

    assert during_speaking == (None, None, 2400.0)
    assert turns == []
    assert 15 < detector.background_level < 30
    assert detector.speech_threshold == 150.0


def test_a_voice_over_vc_before_the_background_is_measured_still_barges_in() -> None:
    detector = TurnDetector(TURN_SETTINGS)

    feed_all(detector, joined(at_level(0.3, 700), at_level(0.5, 4000)), speaking=True)
    barge_in_loudest = detector.take_barge_in()
    turns = feed_all(detector, quiet(3.3))

    assert barge_in_loudest is not None
    assert [turn.ended for turn in turns] == ["silence"]
    assert turns[0].barged_in is True
    assert turns[0].speech_threshold == 150.0


def test_while_vc_speaks_the_background_does_not_follow_the_room() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, at_level(0.51, 100))

    feed_all(detector, at_level(6.0, 20), speaking=True)

    assert 90 < detector.background_level < 110


def test_an_echo_tail_right_after_vc_stops_does_not_start_a_turn_and_the_normal_rule_returns_after_it() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, quiet(1.0), speaking=True)

    tail_turns = feed_all(detector, joined(at_level(0.5, 700), quiet(0.3)), in_echo_tail=True)
    in_progress_after_tail = detector.turn_in_progress
    feed_all(detector, at_level(0.3, 1000))

    assert tail_turns == []
    assert in_progress_after_tail is False
    assert detector.turn_in_progress


def test_a_user_voice_above_the_bar_during_the_echo_tail_still_starts_a_turn() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, quiet(1.0), speaking=True)

    feed_all(detector, at_level(15 * PIECE_S, 4000), in_echo_tail=True)
    barge_in_loudest = detector.take_barge_in()
    turns = feed_all(detector, quiet(3.3))

    assert barge_in_loudest is not None
    assert [turn.barged_in for turn in turns] == [True]


def test_an_answer_that_starts_in_the_echo_tail_of_one_the_user_stopped_can_be_stopped_too() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, joined(quiet(0.3), at_level(0.5, 4000)), speaking=True)
    first_barge_in = detector.take_barge_in()
    feed_all(detector, quiet(0.3), in_echo_tail=True)

    feed_all(detector, joined(quiet(0.3), at_level(0.5, 4000)), speaking=True)
    second_barge_in = detector.take_barge_in()

    assert first_barge_in is not None
    assert second_barge_in is not None


def test_an_answer_that_starts_within_the_same_piece_as_the_one_the_user_stopped_ended_can_be_stopped_too() -> None:
    detector = TurnDetector(TURN_SETTINGS)
    feed_all(detector, quiet(0.51))
    feed_all(detector, joined(quiet(0.3), at_level(0.5, 4000)), speaking=True)
    first_barge_in = detector.take_barge_in()
    next_answer = joined(quiet(0.3), at_level(0.5, 4000))

    detector.feed(next_answer[:PIECE_SAMPLES], speaking=True, new_answer=True)
    feed_all(detector, next_answer[PIECE_SAMPLES:], speaking=True)
    second_barge_in = detector.take_barge_in()

    assert first_barge_in is not None
    assert second_barge_in is not None
