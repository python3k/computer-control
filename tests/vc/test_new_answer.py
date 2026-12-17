from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from conftest import build_settings
from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeBehaviour, FakeWorkerLauncher
from sounds import at_level, joined
from speech_calls import SENTENCE, say_in_background
from test_say import wait_for_command_count
from computer_controller.modules.vc.speech_in import AudioLoop
from computer_controller.modules.vc.speech_out import Interruption
from wait import wait_until

FIRST_ANSWER_S = 0.5
USER_TALKS_OVER_BOTH_ANSWERS = joined(at_level(FIRST_ANSWER_S, 4000), at_level(1.0, 4000))


class VoiceThatKeepsSpeaking:
    """Stands in for the voice when one answer ends and the next starts between two microphone pieces: speaking
    never reads false, and only the answer count shows that a new answer began."""

    def __init__(self) -> None:
        self.speaking = True
        self.answers_begun = 1
        self.interruptions = 0

    def silent_for_s(self) -> float | None:
        return None

    def note_interruption(self, loudest_level: int) -> Interruption:
        self.interruptions += 1
        return Interruption(None, 0.0, loudest_level)

    def stop(self) -> bool:
        return True


def test_the_audio_loop_lets_the_user_stop_an_answer_that_began_within_the_piece_the_last_one_ended() -> None:
    voice = VoiceThatKeepsSpeaking()
    microphone = FakeMicrophoneOpener(USER_TALKS_OVER_BOTH_ANSWERS, hold_at_s=FIRST_ANSWER_S)
    audio_loop = AudioLoop(build_settings(), microphone, lambda turn, interruption: None, lambda error, generation, attempt: None, lambda attempt: None, voice)
    audio_loop.start()
    audio_loop.want(True)
    try:
        wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set() and voice.interruptions == 1)

        voice.answers_begun = 2
        microphone.current.release.set()

        wait_until(lambda: voice.interruptions == 2, limit_s=2.0)
    finally:
        audio_loop.shutdown()


def test_each_say_after_the_voice_fell_silent_begins_a_new_answer(client: TestClient, started: dict) -> None:
    client.post("/say", json={"text": "One"})
    client.post("/say", json={"text": "Two"})

    assert client.app.state.speech_out.answers_begun == 2


@pytest.mark.parametrize("launcher", [FakeBehaviour(queued=True, pause_after_words=3)], indirect=True)
def test_a_say_queued_behind_one_still_playing_does_not_begin_a_new_answer(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    first, _ = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())
    second, _ = say_in_background(client, "Two")
    assert wait_for_command_count(launcher, 2)

    begun_while_queued = client.app.state.speech_out.answers_begun
    launcher.current.release()
    first.join(5)
    second.join(5)

    assert begun_while_queued == 1
