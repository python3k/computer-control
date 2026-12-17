from __future__ import annotations

import threading
import time
from typing import Any

import pytest
from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_speech_detector import SOUNDS_LIKE_NOISE, FakeSpeechScorerBehaviour, FakeSpeechScorerLoader
from fake_speech_worker import WORD_AUDIO_MS, FakeBehaviour, FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from sounds import at_level, joined, quiet, speech
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background
from test_listen import ONE_TURN, REQUEST_ARRIVAL_S, listen, wait_for_whisper
from computer_controller.modules.vc.mic import PIECE_SAMPLES
from wait import wait_until

HOLD_AT_S = 0.6
USER_TALKS_OVER_VC = joined(quiet(0.51), quiet(0.09), speech(1.0), quiet(3.3))
ECHO_OF_VC = joined(quiet(0.51), quiet(0.09), at_level(0.5, 700), at_level(1.0, 6), quiet(0.3))
ECHO_BURST_AT_OPEN = joined(at_level(0.5, 700), at_level(0.5, 6))
WORD_REACHED = SENTENCE.split()[PAUSE_AFTER_WORDS - 1]
SPOKEN_S_AT_WORD = PAUSE_AFTER_WORDS * WORD_AUDIO_MS / 1000
PAUSED_AT_A_WORD = FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)


def play_while_vc_speaks(client: TestClient, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> tuple[threading.Thread, dict[str, Any]]:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    microphone.current.release.set()
    return thread, reply


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_talking_over_vc_stops_it_and_the_next_listen_returns_the_speech_with_how_far_vc_got(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client)

    assert reply["outcome"] == "interrupted"
    assert reply["spoken_until_word"] == WORD_REACHED
    assert reply["spoken_s"] == SPOKEN_S_AT_WORD
    assert 2400 < reply["loudest_level"] < 4000
    assert "stop" in launcher.current.commands
    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT
    assert body["interrupted"] == {"spoken_until_word": WORD_REACHED, "spoken_s": SPOKEN_S_AT_WORD, "loudest_level": reply["loudest_level"]}


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ECHO_OF_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_vc_hearing_its_own_echo_while_speaking_neither_stops_nor_becomes_a_turn(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher, whisper: FakeWhisperLoader) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    wait_until(lambda: microphone.current.pieces_read * PIECE_SAMPLES > ECHO_OF_VC.size)
    launcher.current.release()
    thread.join(5)
    wait_until(lambda: client.get("/status").json()["microphone"]["last_answer_loudest_level"] is not None)

    body = listen(client, timeout_s=0.5)
    status = client.get("/status").json()["microphone"]

    assert reply["outcome"] == "finished"
    assert "loudest_level" not in reply
    assert "stop" not in launcher.current.commands
    assert body == {"ok": True, "outcome": "timeout"}
    assert whisper.pipeline.calls == []
    assert 650 < status["last_answer_loudest_level"] < 900
    assert status["barge_level"] == 2400


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
@pytest.mark.parametrize("speech_scorer", [FakeSpeechScorerBehaviour(score=SOUNDS_LIKE_NOISE)], indirect=True)
def test_loud_sound_the_speech_detector_scores_as_noise_neither_stops_vc_nor_becomes_a_turn(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher, whisper: FakeWhisperLoader, speech_scorer: FakeSpeechScorerLoader) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    wait_until(lambda: microphone.current.pieces_read * PIECE_SAMPLES > USER_TALKS_OVER_VC.size)
    launcher.current.release()
    thread.join(5)

    body = listen(client, timeout_s=0.5)

    assert reply["outcome"] == "finished"
    assert "stop" not in launcher.current.commands
    assert body == {"ok": True, "outcome": "timeout"}
    assert whisper.pipeline.calls == []
    assert speech_scorer.scorer.chunk_sizes != []
    assert client.get("/status").json()["speech_detector"]["state"] == "ready"


@pytest.mark.parametrize("settings", [{"speech_detector_on": False}], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
@pytest.mark.parametrize("speech_scorer", [FakeSpeechScorerBehaviour(score=SOUNDS_LIKE_NOISE)], indirect=True)
def test_with_the_speech_detector_switched_off_loudness_alone_stops_vc_as_before(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher, speech_scorer: FakeSpeechScorerLoader) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client)
    status = client.get("/status").json()["speech_detector"]

    assert reply["outcome"] == "interrupted"
    assert "stop" in launcher.current.commands
    assert body["outcome"] == "turn"
    assert body["interrupted"]["spoken_until_word"] == WORD_REACHED
    assert speech_scorer.loads == []
    assert status["state"] == "off"
    assert status["error"] is None


def test_each_microphone_open_makes_the_speech_detector_forget_what_it_heard_before(client: TestClient, microphone: FakeMicrophoneOpener, speech_scorer: FakeSpeechScorerLoader) -> None:
    wait_until(lambda: client.get("/status").json()["speech_detector"]["state"] == "ready")
    client.post("/start")
    wait_until(lambda: len(microphone.opened) == 1 and microphone.current.pieces_read > 0)
    resets_after_the_first_open = speech_scorer.scorer.resets

    client.post("/toggle", json={"on": False})
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is False)
    client.post("/toggle", json={"on": True})
    wait_until(lambda: len(microphone.opened) == 2 and microphone.current.pieces_read > 0)

    assert resets_after_the_first_open == 1
    assert speech_scorer.scorer.resets == 2


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
@pytest.mark.parametrize("speech_scorer", [FakeSpeechScorerBehaviour(load_error="model is corrupt")], indirect=True)
def test_a_speech_detector_that_failed_to_load_leaves_loudness_to_stop_vc_and_shows_the_failure_in_status(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client)
    status = client.get("/status").json()["speech_detector"]

    assert reply["outcome"] == "interrupted"
    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT
    assert status["state"] == "error"
    assert status["error"] == "model is corrupt"


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(transcribe_error="decoder crashed")], indirect=True)
def test_a_barge_in_turn_whisper_fails_on_still_tells_how_far_vc_got(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client)

    assert reply["outcome"] == "interrupted"
    assert body["error"]["code"] == "TRANSCRIPTION_FAILED"
    assert body["error"]["details"] == {"interrupted": {"spoken_until_word": WORD_REACHED, "spoken_s": SPOKEN_S_AT_WORD, "loudest_level": reply["loudest_level"]}}


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ECHO_BURST_AT_OPEN, hold_first_open=True)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_a_microphone_opening_while_vc_speaks_does_not_learn_its_echo_as_the_background(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    assert microphone.first_open_entered.wait(5)
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    microphone.release_first_open.set()
    wait_until(lambda: bool(microphone.opened) and microphone.current.pieces_read * PIECE_SAMPLES > ECHO_BURST_AT_OPEN.size)
    launcher.current.release()
    thread.join(5)
    wait_until(lambda: client.get("/status").json()["microphone"]["background_level"] is not None)

    status = client.get("/status").json()["microphone"]

    assert reply["outcome"] == "finished"
    assert status["background_level"] < 50
    assert status["speech_threshold"] == 150


def test_a_say_nobody_talked_over_answers_without_a_loudest_level(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    said = client.post("/say", json={"text": "Hello there"}).json()

    assert said["outcome"] == "finished"
    assert "loudest_level" not in said


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_a_turn_that_did_not_cut_vc_off_has_no_interrupted_details(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)

    body = listen(client)

    assert body["outcome"] == "turn"
    assert "interrupted" not in body


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(failing_opens=1)], indirect=True)
def test_say_opens_the_microphone_again_after_it_failed(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: client.get("/status").json()["microphone"]["last_error"] is not None)
    time.sleep(REQUEST_ARRIVAL_S)
    listening_after_failure = client.get("/status").json()["listening"]

    said = client.post("/say", json={"text": "Hello there"}).json()
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is True)

    assert listening_after_failure is False
    assert said["outcome"] == "finished"
    assert microphone.attempts == 2


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(unavailable=True)], indirect=True)
def test_say_still_speaks_when_the_microphone_cannot_be_opened_again_and_the_next_listen_reports_it(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: microphone.attempts == 1)
    time.sleep(REQUEST_ARRIVAL_S)

    said = client.post("/say", json={"text": "Hello there"}).json()
    wait_until(lambda: microphone.attempts == 2)
    time.sleep(REQUEST_ARRIVAL_S)
    body = listen(client, timeout_s=1.0)

    assert said["outcome"] == "finished"
    assert body["error"]["code"] == "MIC_NOT_AVAILABLE"


def test_say_does_not_open_the_microphone_again_while_it_is_open(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is True)

    client.post("/say", json={"text": "Hello there"})
    time.sleep(REQUEST_ARRIVAL_S)

    assert microphone.attempts == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS, word_after_stop=True)], indirect=True)
def test_a_word_the_voice_reports_after_the_stop_does_not_change_how_far_vc_got(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client)

    assert reply["outcome"] == "interrupted"
    assert reply["spoken_until_word"] == WORD_REACHED
    assert reply["spoken_s"] == SPOKEN_S_AT_WORD
    assert body["interrupted"]["spoken_until_word"] == WORD_REACHED
    assert body["interrupted"]["spoken_s"] == SPOKEN_S_AT_WORD


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS, queued=True)], indirect=True)
def test_talking_over_vc_also_cancels_a_say_waiting_its_turn_and_listen_reports_the_one_playing(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    playing, playing_reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    waiting, waiting_reply = say_in_background(client, "And one more thing")
    wait_until(lambda: len([command for command in launcher.current.commands if command.startswith("speak ")]) == 2)

    microphone.current.release.set()
    playing.join(5)
    waiting.join(5)
    body = listen(client)

    assert playing_reply["outcome"] == "interrupted"
    assert playing_reply["spoken_until_word"] == WORD_REACHED
    assert waiting_reply == {
        "ok": True,
        "outcome": "interrupted",
        "spoken_until_word": None,
        "spoken_s": 0.0,
        "loudest_level": playing_reply["loudest_level"],
    }
    assert body["interrupted"]["spoken_until_word"] == WORD_REACHED


@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_a_say_arriving_while_a_barge_in_is_being_handled_is_not_sent_and_answers_interrupted(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    playing, playing_reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    speech = client.app.state.speech_out

    speech.note_interruption(5000)
    late = client.post("/say", json={"text": "Too late"}).json()
    client.post("/stop-speaking")
    playing.join(5)
    after = client.post("/say", json={"text": "Next answer"}).json()

    assert late == {"ok": True, "outcome": "interrupted", "spoken_until_word": None, "spoken_s": 0.0, "loudest_level": 5000}
    assert not any("Too late" in command for command in launcher.current.commands)
    assert playing_reply["outcome"] == "interrupted"
    assert after["outcome"] == "finished"


ECHO_AFTER_THE_VOICE = joined(quiet(0.6), at_level(0.3, 1000), quiet(3.3))


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ECHO_AFTER_THE_VOICE, hold_at_s=HOLD_AT_S)], indirect=True)
def test_the_echo_tail_is_timed_from_the_voices_end_even_when_no_piece_was_read_meanwhile(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    said = client.post("/say", json={"text": "Hello there"}).json()
    microphone.current.release.set()
    body = listen(client, timeout_s=1.0)

    assert said["outcome"] == "finished"
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ECHO_AFTER_THE_VOICE, hold_at_s=HOLD_AT_S)], indirect=True)
def test_after_the_echo_tail_the_normal_rule_hears_the_user_again(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    client.post("/say", json={"text": "Hello there"})
    time.sleep(1.0)
    microphone.current.release.set()
    body = listen(client)

    assert body["outcome"] == "turn"
    assert "interrupted" not in body


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(failing_opens=4)], indirect=True)
def test_only_the_newest_microphone_failure_is_kept_so_the_listen_after_it_tries_again(client: TestClient, started: dict, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    wait_until(lambda: microphone.attempts == 1 and client.get("/status").json()["listening"] is False)
    for attempt in (2, 3, 4):
        client.post("/say", json={"text": "Hello there"})
        wait_until(lambda: microphone.attempts == attempt and client.get("/status").json()["listening"] is False)
    time.sleep(REQUEST_ARRIVAL_S)

    first = listen(client, timeout_s=1.0)
    attempts_after_first = microphone.attempts
    second = listen(client, timeout_s=0.5)

    assert first["error"]["code"] == "MIC_NOT_AVAILABLE"
    assert attempts_after_first == 4
    assert second == {"ok": True, "outcome": "timeout"}
    assert microphone.attempts == 5


@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_a_say_registered_during_the_barge_in_stop_but_checking_after_it_is_still_held_back(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    playing, playing_reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    speech = client.app.state.speech_out
    process = launcher.current
    register = speech._register_utterance
    send = process.send
    registered = threading.Event()
    go_on = threading.Event()
    late: dict[str, Any] = {}

    def register_then_wait(limit_s: float) -> tuple[Any, float]:
        result = register(limit_s)
        registered.set()
        go_on.wait(5)
        return result

    def start_the_late_say() -> None:
        late["thread"], late["reply"] = say_in_background(client, "Too late")

    def send_and_let_a_say_in(line: str) -> None:
        send(line)
        if line == "stop":
            start_the_late_say()
            registered.wait(5)

    speech._register_utterance = register_then_wait
    process.send = send_and_let_a_say_in
    speech.note_interruption(5000)
    speech.stop()
    go_on.set()
    late["thread"].join(5)
    playing.join(5)

    assert playing_reply["outcome"] == "interrupted"
    assert late["reply"]["outcome"] == "interrupted"
    assert late["reply"]["loudest_level"] == 5000
    assert not any("Too late" in command for command in process.commands)
    assert speech.speaking is False


def test_a_say_while_new_speech_is_blocked_answers_interrupted_without_being_sent_until_allowed_again(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    speech = client.app.state.speech_out

    speech.block_new_speech()
    blocked = client.post("/say", json={"text": "Held back"}).json()
    speech.allow_new_speech()
    allowed = client.post("/say", json={"text": "Spoken again"}).json()

    assert blocked == {"ok": True, "outcome": "interrupted", "spoken_until_word": None, "spoken_s": 0.0}
    assert not any("Held back" in command for command in launcher.current.commands)
    assert allowed["outcome"] == "finished"


@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_stop_all_and_block_stops_the_voice_and_holds_back_a_say_that_arrives_after_it(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    playing, playing_reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    speech = client.app.state.speech_out

    stopped = speech.stop_all_and_block()
    playing.join(5)
    after_stop = client.post("/say", json={"text": "Held back"}).json()
    speech.allow_new_speech()

    assert stopped is True
    assert playing_reply["outcome"] == "interrupted"
    assert "loudest_level" not in playing_reply
    assert after_stop["outcome"] == "interrupted"
    assert not any("Held back" in command for command in launcher.current.commands)
