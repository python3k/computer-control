from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from conftest import build_settings
from fake_key import GESTURE_SETTLE_S, FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeBehaviour, FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background
from test_idle import MID_TURN_S
from test_key_mute_then_the_call_dies import ONE_SECOND_IDLE, spoken_lines, status
from test_listen import ONE_TURN, REQUEST_ARRIVAL_S, listen, listen_in_background, wait_for_whisper
from test_voice_key_toggles_the_microphone import real_time_microphone
from test_say import wait_for_command_count
from computer_controller.api.vc import CALL_ENDED_LINE
from computer_controller.modules.vc.speech_in import AudioLoop
from computer_controller.modules.vc.speech_out import SpeechOut
from computer_controller.modules.vc.turns import FinishedTurn, TurnDetector
from wait import wait_until


def start_and_mute_with_the_key(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    assert microphone.current.closed.wait(2)


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_say_while_muted_by_the_key_speaks_and_leaves_the_microphone_closed(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    start_and_mute_with_the_key(client, key, microphone)

    said = client.post("/say", json={"text": "Still here"}).json()
    after_say = status(client)

    assert said["ok"] is True
    assert said["outcome"] == "finished"
    assert "loudest_level" not in said
    assert spoken_lines(launcher) == ["Still here"]
    assert after_say["toggle_on"] is False
    assert after_say["off_reason"] == "key"
    assert after_say["enabled_by_caller"] is True
    assert after_say["listening"] is False
    assert after_say["microphone"]["open"] is False
    assert len(microphone.opened) == 1
    assert key.light_on is False


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_listen_while_muted_by_the_key_answers_muted(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    start_and_mute_with_the_key(client, key, microphone)

    heard = client.post("/listen").json()

    assert heard == {"ok": True, "outcome": "muted"}
    assert len(microphone.opened) == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_say_after_a_key_mute_and_then_a_toggle_off_answers_voice_off(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    start_and_mute_with_the_key(client, key, microphone)
    client.post("/toggle", json={"on": False})

    said = client.post("/say", json={"text": "Hello"}).json()

    assert said["ok"] is False
    assert said["error"]["code"] == "VOICE_OFF"
    assert spoken_lines(launcher) == []


@pytest.mark.parametrize("settings", [ONE_SECOND_IDLE], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_say_after_the_idle_end_of_a_call_muted_by_the_key_answers_voice_off_and_one_already_past_its_check_is_held_back(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    start_and_mute_with_the_key(client, key, microphone)
    wait_until(lambda: status(client)["enabled_by_caller"] is False)
    wait_until(lambda: CALL_ENDED_LINE in spoken_lines(launcher))
    wait_until(lambda: status(client)["speaking"] is False)

    said = client.post("/say", json={"text": "Hello"}).json()
    past_its_check = client.app.state.speech_out.speak("Late answer")

    assert said["ok"] is False
    assert said["error"]["code"] == "VOICE_OFF"
    assert past_its_check.outcome == "interrupted"
    assert spoken_lines(launcher) == [CALL_ENDED_LINE]
    assert status(client)["off_reason"] == "key"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_the_key_s_light_follows_the_microphone_not_the_voice(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    light_while_open = key.light_on
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    client.post("/say", json={"text": "Muted but speaking"})
    light_while_muted_and_speaking = key.light_on
    key.tap()
    wait_until(lambda: len(microphone.opened) == 2)

    assert light_while_open is True
    assert light_while_muted_and_speaking is False
    assert key.light_on is True


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_key_mute_neither_stops_nor_blocks_the_voice(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, monkeypatch: pytest.MonkeyPatch) -> None:
    stops: list[bool] = []
    stop_the_voice = SpeechOut.stop

    def stop_and_note_it(speech: SpeechOut) -> bool:
        stops.append(speech._new_speech_blocked)
        return stop_the_voice(speech)

    monkeypatch.setattr(SpeechOut, "stop", stop_and_note_it)

    start_and_mute_with_the_key(client, key, microphone)
    blocked_after_the_mute = client.app.state.speech_out._new_speech_blocked

    assert stops == []
    assert blocked_after_the_mute is False


@pytest.mark.parametrize("launcher", [FakeBehaviour(queued=True, pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_key_mute_and_unmute_while_vc_speaks_leave_the_line_playing_and_the_queued_line_to_be_spoken(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    playing_thread, playing = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)
    queued_thread, queued = say_in_background(client, "And one more thing")
    assert wait_for_command_count(launcher, 2)

    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    closed = microphone.current.closed.wait(2)
    speaking_while_muted = status(client)["speaking"]
    time.sleep(GESTURE_SETTLE_S)
    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is True)
    speaking_after_the_unmute = status(client)["speaking"]
    launcher.current.release()
    playing_thread.join(5)
    queued_thread.join(5)

    assert closed is True
    assert speaking_while_muted is True
    assert speaking_after_the_unmute is True
    assert playing["outcome"] == "finished"
    assert queued["outcome"] == "finished"
    assert "stop" not in launcher.current.commands
    assert spoken_lines(launcher) == [SENTENCE, "And one more thing"]


@pytest.mark.parametrize("launcher", [FakeBehaviour(queued=True, pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_start_on_a_call_muted_by_the_key_stops_the_line_playing_and_the_queued_line(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    playing_thread, playing = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)
    queued_thread, queued = say_in_background(client, "And one more thing")
    assert wait_for_command_count(launcher, 2)
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    speaking_while_muted = status(client)["speaking"]

    client.post("/start")
    playing_thread.join(5)
    queued_thread.join(5)
    after_start = status(client)

    assert speaking_while_muted is True
    assert playing["outcome"] == "interrupted"
    assert "loudest_level" not in playing
    assert queued["outcome"] == "interrupted"
    assert queued["spoken_until_word"] is None
    assert "stop" in launcher.current.commands
    assert after_start["toggle_on"] is True
    assert after_start["speaking"] is False


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_key_mute_during_a_takeover_s_stop_leaves_say_able_to_speak_while_muted(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    speech = client.app.state.speech_out
    stop = speech.stop
    takeover_stopping = threading.Event()
    finish_takeover = threading.Event()
    calls = []

    def stop_held_the_first_time() -> bool:
        calls.append(True)
        if len(calls) == 1:
            takeover_stopping.set()
            finish_takeover.wait(5)
        return stop()

    speech.stop = stop_held_the_first_time
    taking_over = threading.Thread(target=client.post, args=("/start",), daemon=True)
    taking_over.start()
    assert takeover_stopping.wait(5)
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    finish_takeover.set()
    taking_over.join(5)
    speech.stop = stop

    said = client.post("/say", json={"text": "Still here"}).json()
    after_say = status(client)

    assert said["ok"] is True
    assert said["outcome"] == "finished"
    assert spoken_lines(launcher) == ["Still here"]
    assert after_say["off_reason"] == "key"
    assert after_say["enabled_by_caller"] is True


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_turn_whose_listen_timed_out_after_a_key_mute_is_returned_by_the_next_listen_once_transcribed(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: whisper.pipeline.started.is_set())
    waiting_thread, waiting = listen_in_background(client, timeout_s=1.0)
    time.sleep(REQUEST_ARRIVAL_S)
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    waiting_thread.join(5)

    next_thread, heard = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)
    still_waiting = next_thread.is_alive()
    whisper.release.set()
    next_thread.join(5)
    after = listen(client)

    assert waiting == {"ok": True, "outcome": "timeout"}
    assert still_waiting is True
    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT
    assert after == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_key_mute_between_two_listens_while_a_turn_is_transcribed_returns_that_turn_to_the_next_listen(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: whisper.pipeline.started.is_set())
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")

    next_thread, heard = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)
    still_waiting = next_thread.is_alive()
    whisper.release.set()
    next_thread.join(5)
    after = listen(client)

    assert still_waiting is True
    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT
    assert after == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_listen_after_a_key_mute_still_transcribing_at_its_timeout_answers_timeout_and_keeps_the_turn(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: whisper.pipeline.started.is_set())
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")

    timed_out = listen(client, timeout_s=0.5)
    whisper.release.set()
    heard = listen(client)

    assert timed_out == {"ok": True, "outcome": "timeout"}
    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_listen_registered_after_an_unmute_is_never_answered_muted_by_the_mute_before_it(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: whisper.pipeline.started.is_set())
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    time.sleep(GESTURE_SETTLE_S)
    key.tap()
    wait_until(lambda: status(client)["toggle_on"] is True)

    first_thread, first = listen_in_background(client, timeout_s=1.5)
    second_thread, second = listen_in_background(client, timeout_s=1.5)
    time.sleep(REQUEST_ARRIVAL_S)
    whisper.release.set()
    first_thread.join(5)
    second_thread.join(5)

    assert sorted([first["outcome"], second["outcome"]]) == ["timeout", "turn"]


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=MID_TURN_S)], indirect=True)
def test_a_listen_after_a_key_mute_waits_for_the_turn_the_mute_ended_before_it_is_counted_for_transcription(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, monkeypatch: pytest.MonkeyPatch) -> None:
    ended_by_the_mute = threading.Event()
    let_the_turn_on = threading.Event()
    hand_on = AudioLoop._hand_on

    def hold_the_turn_before_handing_it_on(audio_loop: AudioLoop, turn: FinishedTurn, detector: TurnDetector) -> None:
        ended_by_the_mute.set()
        let_the_turn_on.wait(5)
        hand_on(audio_loop, turn, detector)

    monkeypatch.setattr(AudioLoop, "_hand_on", hold_the_turn_before_handing_it_on)
    wait_for_whisper(client)
    client.post("/start")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    key.tap()
    wait_until(lambda: status(client)["off_reason"] == "key")
    microphone.current.release.set()
    assert ended_by_the_mute.wait(5)

    listen_thread, heard = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)
    still_waiting = listen_thread.is_alive()
    let_the_turn_on.set()
    listen_thread.join(5)

    assert still_waiting is True
    assert heard["outcome"] == "turn"
    assert heard["text"] == HEARD_TEXT


def test_a_key_mute_that_missed_the_microphone_s_close_is_reported_when_the_microphone_next_opens() -> None:
    reported_generations: list[int] = []
    microphone = FakeMicrophoneOpener()
    audio_loop = AudioLoop(build_settings(), microphone, lambda turn, interruption: None, lambda error, generation, attempt: None, lambda attempt: None, on_sent_and_closed=reported_generations.append)
    audio_loop.start()
    try:
        audio_loop.close_after_sending_the_turn()

        audio_loop.want(True)
        wait_until(lambda: bool(microphone.opened))
        wait_until(lambda: reported_generations == [0], limit_s=1.0)

        assert not microphone.current.closed.is_set()
    finally:
        audio_loop.shutdown()
