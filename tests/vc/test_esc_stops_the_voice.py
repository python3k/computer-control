from __future__ import annotations

import time

import pytest
from fastapi.testclient import TestClient

from fake_key import FakeKey
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import WORD_AUDIO_MS, FakeBehaviour, FakeWorkerLauncher
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background
from test_key_mute_then_the_call_dies import spoken_lines, status
from test_key_mute_keeps_the_voice import start_and_mute_with_the_key
from test_voice_key_toggles_the_microphone import real_time_microphone
from test_say import wait_for_command_count
from wait import wait_until

KEY_POLLS_SETTLE_S = 0.2


@pytest.mark.parametrize("launcher", [FakeBehaviour(queued=True, pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
def test_esc_while_speaking_stops_the_line_playing_and_the_lines_queued_after_it(client: TestClient, started: dict, launcher: FakeWorkerLauncher, esc_key: FakeKey) -> None:
    playing_thread, playing = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)
    queued_thread, queued = say_in_background(client, "And one more thing")
    assert wait_for_command_count(launcher, 2)

    esc_key.tap()
    playing_thread.join(5)
    queued_thread.join(5)

    assert playing["outcome"] == "interrupted"
    assert playing["spoken_until_word"] == "tip"
    assert playing["spoken_s"] == PAUSE_AFTER_WORDS * WORD_AUDIO_MS / 1000
    assert playing["stopped_by"] == "esc"
    assert "loudest_level" not in playing
    assert queued["outcome"] == "interrupted"
    assert queued["spoken_until_word"] is None
    assert queued["stopped_by"] == "esc"
    assert launcher.current.commands[-1] == "stop"
    assert status(client)["speaking"] is False


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
def test_a_say_stopped_by_stop_speaking_carries_no_stopped_by(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    client.post("/stop-speaking")
    thread.join(5)

    assert reply["outcome"] == "interrupted"
    assert "stopped_by" not in reply


@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
def test_esc_while_silent_does_nothing(client: TestClient, started: dict, launcher: FakeWorkerLauncher, esc_key: FakeKey) -> None:
    esc_key.tap()
    time.sleep(KEY_POLLS_SETTLE_S)
    said = client.post("/say", json={"text": "Hello there"}).json()

    assert said["outcome"] == "finished"
    assert "stopped_by" not in said
    assert launcher.current.commands == ["speak u1 Hello there"]
    assert esc_key.reads > 0


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
def test_esc_held_down_before_the_voice_starts_does_not_stop_it(client: TestClient, started: dict, launcher: FakeWorkerLauncher, esc_key: FakeKey) -> None:
    esc_key.hold()
    time.sleep(KEY_POLLS_SETTLE_S)
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)
    time.sleep(KEY_POLLS_SETTLE_S)
    launcher.current.release()
    thread.join(5)
    esc_key.let_go()

    assert reply["outcome"] == "finished"
    assert "stopped_by" not in reply
    assert "stop" not in launcher.current.commands
    assert esc_key.reads > 0


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_esc_leaves_the_call_the_microphone_and_the_mode_as_they_were(client: TestClient, launcher: FakeWorkerLauncher, key: FakeKey, esc_key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    client.post("/start")
    wait_until(lambda: status(client)["microphone"]["open"])
    thread, stopped = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    esc_key.tap()
    thread.join(5)
    after_esc = status(client)
    launcher.current.release()
    next_say = client.post("/say", json={"text": "Still here"}).json()

    assert stopped["outcome"] == "interrupted"
    assert stopped["stopped_by"] == "esc"
    assert after_esc["toggle_on"] is True
    assert after_esc["enabled_by_caller"] is True
    assert after_esc["off_reason"] is None
    assert after_esc["mode"] == "continuous"
    assert after_esc["listening"] is True
    assert after_esc["microphone"]["open"] is True
    assert len(microphone.opened) == 1
    assert key.light_on is True
    assert key.vc_presses == 1
    assert next_say["outcome"] == "finished"
    assert "stopped_by" not in next_say


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
@pytest.mark.parametrize("microphone", [real_time_microphone()], indirect=True)
def test_esc_stops_a_say_while_muted_by_the_key_and_the_mute_stays(client: TestClient, launcher: FakeWorkerLauncher, key: FakeKey, esc_key: FakeKey, microphone: FakeMicrophoneOpener) -> None:
    start_and_mute_with_the_key(client, key, microphone)
    thread, stopped = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    esc_key.tap()
    thread.join(5)
    after_esc = status(client)

    assert stopped["outcome"] == "interrupted"
    assert stopped["stopped_by"] == "esc"
    assert after_esc["off_reason"] == "key"
    assert after_esc["enabled_by_caller"] is True
    assert after_esc["microphone"]["open"] is False
    assert spoken_lines(launcher) == [SENTENCE]


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
@pytest.mark.parametrize("esc_key", [FakeKey()], indirect=True)
def test_vc_only_reads_esc_and_never_presses_it(client: TestClient, started: dict, launcher: FakeWorkerLauncher, esc_key: FakeKey) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    assert launcher.current.paused.wait(5)

    esc_key.tap()
    thread.join(5)

    assert reply["stopped_by"] == "esc"
    assert esc_key.vc_presses == 0
