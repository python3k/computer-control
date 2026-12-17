from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from fake_key import GESTURE_SETTLE_S, FakeKey, KeyHeldDuringAudio
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from sounds import joined, quiet, speech
from speech_calls import SENTENCE, say_in_background
from test_barge_in import HOLD_AT_S, PAUSED_AT_A_WORD, USER_TALKS_OVER_VC, play_while_vc_speaks
from test_listen import ONE_TURN, REQUEST_ARRIVAL_S, listen, listen_in_background, wait_for_whisper
from computer_controller.modules.vc.hotkey import TAP_S
from computer_controller.modules.vc.mic import PIECE_SAMPLES
from wait import wait_until

REAL_TIME_PIECE_S = 0.03
TALKING_HOLD_S = 0.6
CAPITAL_LETTER_HOLD_S = 0.3
AT_ONCE_S = 0.3
MID_SPEECH_S = 1.5
MID_ONE_TURN_S = 1.2
SPEECH_STILL_GOING = joined(quiet(0.51), speech(3.0), quiet(3.3))

SPEECH_THEN_A_LONG_PAUSE = joined(quiet(1.02), speech(0.99), quiet(5.0))
SPOKEN_MICROPHONE = FakeMicrophoneOpener(SPEECH_THEN_A_LONG_PAUSE)
HELD_ACROSS_SPEECH_AND_PAUSE = KeyHeldDuringAudio(SPOKEN_MICROPHONE, 1.02, 6.0)

QUIET_ONLY = quiet(4.0)
QUIET_MICROPHONE = FakeMicrophoneOpener(QUIET_ONLY)
HELD_IN_QUIET = KeyHeldDuringAudio(QUIET_MICROPHONE, 1.02, 3.0)

LONG_HOLD = quiet(4.0)
CAPPED_MICROPHONE = FakeMicrophoneOpener(LONG_HOLD)
HELD_PAST_THE_CAP = KeyHeldDuringAudio(CAPPED_MICROPHONE, 0.99, 3.99)


def real_time_microphone() -> FakeMicrophoneOpener:
    return FakeMicrophoneOpener(piece_pause_s=REAL_TIME_PIECE_S)


def start_voice(client: TestClient, mode: str) -> dict:
    return client.post("/start", json={"mode": mode}).json()


def toggle_on(client: TestClient) -> bool:
    return client.get("/status").json()["toggle_on"]


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_in_continuous_mode_switches_the_voice_off_and_the_next_press_on(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    closed = microphone.current.closed.wait(2)
    key.tap()
    wait_until(lambda: toggle_on(client) is True)

    assert closed is True
    wait_until(lambda: len(microphone.opened) == 2)


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_press_with_no_turn_being_heard_switches_the_voice_at_once_on_release(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    released_at = time.monotonic()
    wait_until(lambda: toggle_on(client) is False)
    switched_after_s = time.monotonic() - released_at

    assert switched_after_s < AT_ONCE_S


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(SPEECH_STILL_GOING, hold_at_s=MID_SPEECH_S)], indirect=True)
def test_a_mute_press_while_a_turn_is_being_heard_sends_the_words_so_far_as_a_turn_and_mutes(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    hearing = client.get("/status").json()["microphone"]["turn_in_progress"]
    thread, sent = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    microphone.current.release.set()
    thread.join(10)
    after_the_mute = listen(client)
    muted = client.get("/status").json()

    assert hearing is True
    assert sent["outcome"] == "turn"
    assert sent["ended"] == "key"
    assert sent["text"] == HEARD_TEXT
    assert sent["audio_s"] <= MID_SPEECH_S + 2 * PIECE_SAMPLES / 16000
    assert after_the_mute["outcome"] == "muted"
    assert microphone.current.closed.is_set()
    assert (muted["off_reason"], muted["enabled_by_caller"]) == ("key", True)
    assert len(whisper.pipeline.calls) == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_mute_press_with_no_turn_being_heard_answers_a_waiting_listen_muted(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    thread, waiting = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    key.tap()
    thread.join(10)

    assert waiting["outcome"] == "muted"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_mute_press_while_the_last_turn_is_transcribed_answers_the_waiting_listen_that_turn_and_the_next_listen_muted(client: TestClient, key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    thread, waiting = listen_in_background(client, timeout_s=5.0)
    wait_until(lambda: whisper.pipeline.started.is_set())
    time.sleep(REQUEST_ARRIVAL_S)
    hearing = client.get("/status").json()["microphone"]["turn_in_progress"]

    key.tap()
    wait_until(lambda: toggle_on(client) is False)
    whisper.release.set()
    thread.join(10)
    after_the_mute = listen(client)

    assert hearing is False
    assert waiting["outcome"] == "turn"
    assert waiting["text"] == HEARD_TEXT
    assert waiting["ended"] == "silence"
    assert after_the_mute == {"ok": True, "outcome": "muted"}


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_holding_caps_lock_in_continuous_mode_mutes_like_a_press(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")

    key.tap(held_s=0.8)
    wait_until(lambda: toggle_on(client) is False)

    assert client.get("/status").json()["off_reason"] == "key"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_a_double_tap_in_continuous_mode_is_two_presses(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "continuous")

    key.tap()
    first_released_at = time.monotonic()
    wait_until(lambda: toggle_on(client) is False)
    key.hold()
    second_pressed_after_s = time.monotonic() - first_released_at
    time.sleep(0.1)
    key.let_go()
    wait_until(lambda: toggle_on(client) is True)

    assert second_pressed_after_s < TAP_S


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_caps_lock_taps_holds_and_double_taps_in_push_to_talk_mode_switch_nothing_and_vc_presses_nothing(client: TestClient, key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    key.tap(held_s=0.8)
    time.sleep(GESTURE_SETTLE_S)
    key.double_tap()
    time.sleep(GESTURE_SETTLE_S)
    status = client.get("/status").json()
    body = listen(client, timeout_s=0.5)

    assert status["toggle_on"] is True
    assert status["enabled_by_caller"] is True
    assert status["off_reason"] is None
    assert status["mode"] == "ptt"
    assert status["microphone"]["open"] is True
    assert len(microphone.opened) == 1
    assert microphone.current.closed.is_set() is False
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []
    assert key.vc_presses == 0


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_short_shift_press_in_push_to_talk_mode_makes_no_turn(client: TestClient, talk_key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    talk_key.tap(held_s=CAPITAL_LETTER_HOLD_S)
    body = listen(client, timeout_s=0.5)

    assert toggle_on(client) is True
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_holding_shift_in_continuous_mode_makes_no_turn(client: TestClient, talk_key: FakeKey, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])

    talk_key.tap(held_s=TALKING_HOLD_S)
    body = listen(client, timeout_s=0.5)

    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_holding_shift_outside_a_call_opens_no_microphone_and_records_nothing(client: TestClient, talk_key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)

    talk_key.tap(held_s=TALKING_HOLD_S)
    time.sleep(GESTURE_SETTLE_S)
    status = client.get("/status").json()

    assert status["toggle_on"] is False
    assert status["off_reason"] == "start_up"
    assert status["microphone"]["open"] is False
    assert microphone.attempts == 0
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_holding_shift_after_a_caps_lock_press_in_push_to_talk_mode_still_records_a_turn(client: TestClient, key: FakeKey, talk_key: FakeKey, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    key.tap()
    time.sleep(GESTURE_SETTLE_S)

    talk_key.tap(held_s=TALKING_HOLD_S)
    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["ended"] == "key_released"
    assert len(microphone.opened) == 1
    assert len(whisper.pipeline.calls) == 1


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_caps_lock_press_while_shift_is_held_in_push_to_talk_mode_neither_ends_nor_sends_the_held_turn(client: TestClient, key: FakeKey, talk_key: FakeKey) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    talk_key.hold()
    wait_until(lambda: client.get("/status").json()["microphone"]["turn_in_progress"])
    time.sleep(TALKING_HOLD_S)
    thread, sent = listen_in_background(client, timeout_s=5.0)
    time.sleep(REQUEST_ARRIVAL_S)

    key.tap()
    time.sleep(GESTURE_SETTLE_S)
    after_the_press = client.get("/status").json()
    sent_before_the_release = dict(sent)
    talk_key.let_go()
    thread.join(10)

    assert after_the_press["toggle_on"] is True
    assert after_the_press["off_reason"] is None
    assert after_the_press["microphone"]["turn_in_progress"] is True
    assert sent_before_the_release == {}
    assert sent["outcome"] == "turn"
    assert sent["ended"] == "key_released"
    assert key.vc_presses == 0


@pytest.mark.parametrize("talk_key", [HELD_ACROSS_SPEECH_AND_PAUSE], indirect=True)
@pytest.mark.parametrize("microphone", [SPOKEN_MICROPHONE], indirect=True)
def test_holding_the_key_records_one_turn_spanning_the_hold_through_a_long_pause(client: TestClient, talk_key: KeyHeldDuringAudio, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")

    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["ended"] == "key_released"
    assert body["audio_s"] == pytest.approx(talk_key.held_s)
    assert body["text"] == HEARD_TEXT
    assert len(whisper.pipeline.calls) == 1
    assert len(whisper.pipeline.calls[0]) == round(talk_key.held_s * 16000)


@pytest.mark.parametrize("talk_key", [HELD_IN_QUIET], indirect=True)
@pytest.mark.parametrize("microphone", [QUIET_MICROPHONE], indirect=True)
def test_quiet_audio_while_the_key_is_held_is_kept_and_sent_to_whisper(client: TestClient, talk_key: KeyHeldDuringAudio, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")

    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["ended"] == "key_released"
    assert body["audio_s"] == pytest.approx(talk_key.held_s)
    assert len(whisper.pipeline.calls) == 1


SHORT_HOLD_MICROPHONE = FakeMicrophoneOpener(quiet(3.0))
HELD_SHORTER_THAN_A_SECOND = KeyHeldDuringAudio(SHORT_HOLD_MICROPHONE, 1.02, 1.62)


@pytest.mark.parametrize("talk_key", [HELD_SHORTER_THAN_A_SECOND], indirect=True)
@pytest.mark.parametrize("microphone", [SHORT_HOLD_MICROPHONE], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(texts=("Thank you.",))], indirect=True)
def test_a_stock_phrase_in_a_push_to_talk_hold_under_a_second_passes_as_heard(client: TestClient, talk_key: KeyHeldDuringAudio) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")

    body = listen(client)

    assert body["ended"] == "key_released"
    assert body["audio_s"] < 1.0
    assert body["text"] == "Thank you."
    assert body["unclear"] is False
    assert "unclear_reason" not in body


@pytest.mark.parametrize("settings", [{"max_turn_s": 1.5}], indirect=True)
@pytest.mark.parametrize("talk_key", [HELD_PAST_THE_CAP], indirect=True)
@pytest.mark.parametrize("microphone", [CAPPED_MICROPHONE], indirect=True)
def test_a_held_key_still_ends_the_turn_at_the_safety_cap_and_starts_no_new_one_until_released(client: TestClient, talk_key: KeyHeldDuringAudio) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")

    first = listen(client)
    second = listen(client, timeout_s=1.0)

    assert first["ended"] == "safety_cap"
    assert first["audio_s"] == pytest.approx(1.5, abs=PIECE_SAMPLES / 16000)
    assert second["outcome"] == "timeout"


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_pressing_the_key_while_vc_speaks_in_push_to_talk_stops_vc_and_the_turn_says_how_far_it_got(client: TestClient, talk_key: FakeKey, launcher: FakeWorkerLauncher) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())

    talk_key.hold()
    thread.join(5)
    time.sleep(TALKING_HOLD_S)
    talk_key.let_go()
    body = listen(client)

    assert reply["outcome"] == "interrupted"
    assert "loudest_level" in reply
    assert "stop" in launcher.current.commands
    assert body["ended"] == "key_released"
    assert body["interrupted"]["spoken_until_word"] == reply["spoken_until_word"]


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(USER_TALKS_OVER_VC, hold_at_s=HOLD_AT_S)], indirect=True)
@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_talking_loudly_over_vc_in_push_to_talk_still_stops_it_but_makes_no_turn(client: TestClient, microphone: FakeMicrophoneOpener, launcher: FakeWorkerLauncher, whisper: FakeWhisperLoader) -> None:
    start_voice(client, "ptt")
    thread, reply = play_while_vc_speaks(client, microphone, launcher)
    thread.join(5)

    body = listen(client, timeout_s=1.0)

    assert reply["outcome"] == "interrupted"
    assert reply["loudest_level"] > 2400
    assert body["outcome"] == "timeout"
    assert whisper.pipeline.calls == []


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
def test_status_shows_the_voice_key_and_whether_it_is_down(client: TestClient, key: FakeKey) -> None:
    start_voice(client, "ptt")
    released = client.get("/status").json()

    key.hold()
    wait_until(lambda: client.get("/status").json()["voice_key"]["down"] is True)
    key.let_go()

    assert released["voice_key"] == {"name": "capslock", "down": False, "light": False}
    assert released["mode"] == "ptt"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
def test_status_shows_the_push_to_talk_key_and_whether_it_is_down(client: TestClient, talk_key: FakeKey) -> None:
    released = client.get("/status").json()["ptt_key"]

    talk_key.hold()
    held = client.get("/status").json()["ptt_key"]
    talk_key.let_go()

    assert released == {"name": "lshift", "down": False}
    assert held == {"name": "lshift", "down": True}


@pytest.mark.parametrize("talk_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_a_held_push_to_talk_turn_taken_over_by_a_continuous_start_ends_at_once_as_released(client: TestClient, talk_key: FakeKey) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")
    wait_until(lambda: client.get("/status").json()["microphone"]["open"])
    talk_key.hold()
    wait_until(lambda: client.get("/status").json()["microphone"]["turn_in_progress"])
    time.sleep(TALKING_HOLD_S)

    start_voice(client, "continuous")
    body = listen(client)
    talk_key.let_go()

    assert body["outcome"] == "turn"
    assert body["ended"] == "key_released"


@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=MID_ONE_TURN_S)], indirect=True)
def test_a_continuous_turn_taken_over_by_a_push_to_talk_start_still_ends_by_silence(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    start_voice(client, "continuous")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())

    start_voice(client, "ptt")
    microphone.current.release.set()
    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["ended"] == "silence"


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_without_a_key_source_no_key_is_read_and_a_push_to_talk_start_listens_as_continuous(client: TestClient) -> None:
    wait_for_whisper(client)
    start_voice(client, "ptt")

    body = listen(client)
    status = client.get("/status").json()
    thread_names = [thread.name for thread in threading.enumerate()]

    assert status["voice_key"] is None
    assert "voice-key" not in thread_names
    assert body["ended"] == "silence"
