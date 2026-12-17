from __future__ import annotations

import threading
from typing import Iterator

import pytest
from fastapi.testclient import TestClient

from conftest import VC_BASE_URL, build_settings, create_app
from fake_microphone import FakeMicrophoneOpener
from fake_speech_detector import FakeSpeechScorerLoader
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import FakeWhisperLoader
from speech_calls import say_in_background
from computer_controller.modules.vc.speech_detector import SpeechDetector
from computer_controller.modules.vc.speech_in import SpeechIn
from computer_controller.modules.vc.speech_out import SpeechOut, SpeechResult
from computer_controller.modules.vc.stt import SpeechToText
from wait import wait_until

HELD_LIMIT_S = 5.0
RACING_SAY_SETTLES_S = 1.0


class SpeechOutWithARacingSay(SpeechOut):
    """Holds the next `say` just after it passed its checks in the app, and lets it go on inside the next stop,
    after anything that runs before the stop and before the stop looks for speech to stop: the narrowest point of
    the race a voice-off or a takeover must close."""

    def __init__(self, *arguments, **keywords) -> None:
        super().__init__(*arguments, **keywords)
        self.hold_next_say = False
        self.say_held = threading.Event()
        self._say_may_go_on = threading.Event()
        self._racing_say_returned = threading.Event()

    def speak(self, text: str) -> SpeechResult:
        if not self.hold_next_say:
            return super().speak(text)
        self.hold_next_say = False
        self.say_held.set()
        self._say_may_go_on.wait(HELD_LIMIT_S)
        try:
            return super().speak(text)
        finally:
            self._racing_say_returned.set()

    def stop(self) -> bool:
        if self.say_held.is_set() and not self._say_may_go_on.is_set():
            self._say_may_go_on.set()
            self._racing_say_returned.wait(RACING_SAY_SETTLES_S)
        return super().stop()


@pytest.fixture
def speech(launcher: FakeWorkerLauncher) -> SpeechOutWithARacingSay:
    return SpeechOutWithARacingSay(build_settings(), launch=launcher)


@pytest.fixture
def racing_client(speech: SpeechOutWithARacingSay, whisper: FakeWhisperLoader, speech_scorer: FakeSpeechScorerLoader) -> Iterator[TestClient]:
    settings = build_settings()
    stt = SpeechToText(settings, load=whisper)
    speech_detector = SpeechDetector(settings, load=speech_scorer)
    speech_in = SpeechIn(settings, voice=speech, stt=stt, open_microphone=FakeMicrophoneOpener(), speech_detector=speech_detector)
    app = create_app(settings, speech_out=speech, speech_in=speech_in)
    with TestClient(app, base_url=VC_BASE_URL, raise_server_exceptions=False) as test_client:
        wait_until(lambda: test_client.get("/status").json()["speech_detector"]["state"] == "ready")
        yield test_client


def spoken_commands(launcher: FakeWorkerLauncher) -> list[str]:
    return [command for command in launcher.current.commands if command.startswith("speak")]


def start_a_say_past_its_checks(client: TestClient, speech: SpeechOutWithARacingSay):
    speech.hold_next_say = True
    thread, reply = say_in_background(client, "Hello there")
    assert speech.say_held.wait(HELD_LIMIT_S)
    return thread, reply


def test_a_say_already_past_its_check_when_the_voice_goes_off_answers_interrupted_and_is_never_sent(racing_client: TestClient, speech: SpeechOutWithARacingSay, launcher: FakeWorkerLauncher) -> None:
    racing_client.post("/start")
    thread, reply = start_a_say_past_its_checks(racing_client, speech)

    racing_client.post("/toggle", json={"on": False})
    thread.join(5)

    assert reply == {"ok": True, "outcome": "interrupted", "spoken_until_word": None, "spoken_s": 0.0}
    assert spoken_commands(launcher) == []


def test_a_say_already_past_its_check_when_a_start_takes_over_is_never_sent_and_the_say_after_the_start_speaks(racing_client: TestClient, speech: SpeechOutWithARacingSay, launcher: FakeWorkerLauncher) -> None:
    racing_client.post("/start")
    thread, reply = start_a_say_past_its_checks(racing_client, speech)

    racing_client.post("/start")
    thread.join(5)
    said_after_the_start = racing_client.post("/say", json={"text": "Welcome"}).json()

    assert reply == {"ok": True, "outcome": "interrupted", "spoken_until_word": None, "spoken_s": 0.0}
    assert said_after_the_start["outcome"] == "finished"
    wait_until(lambda: len(spoken_commands(launcher)) == 1)
    assert spoken_commands(launcher)[0].endswith(" Welcome")


def test_switching_the_voice_on_again_lets_say_speak(racing_client: TestClient, launcher: FakeWorkerLauncher) -> None:
    racing_client.post("/start")
    racing_client.post("/toggle", json={"on": False})

    racing_client.post("/toggle", json={"on": True})
    body = racing_client.post("/say", json={"text": "Back again"}).json()

    assert body["outcome"] == "finished"
    assert len(spoken_commands(launcher)) == 1


def test_a_start_after_the_voice_went_off_lets_say_speak_without_any_takeover(racing_client: TestClient, launcher: FakeWorkerLauncher) -> None:
    racing_client.post("/start")
    racing_client.post("/toggle", json={"on": False})

    racing_client.post("/start")
    body = racing_client.post("/say", json={"text": "Back again"}).json()

    assert body["outcome"] == "finished"
    assert len(spoken_commands(launcher)) == 1
