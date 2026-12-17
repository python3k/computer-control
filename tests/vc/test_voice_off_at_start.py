from __future__ import annotations

import time

from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from test_listen import REQUEST_ARRIVAL_S, listen, wait_for_whisper


def test_after_vc_starts_the_voice_is_off_and_the_microphone_closed(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)
    time.sleep(REQUEST_ARRIVAL_S)

    status = client.get("/status").json()

    assert status["toggle_on"] is False
    assert status["state"] == "off"
    assert status["listening"] is False
    assert status["microphone"]["open"] is False
    assert microphone.attempts == 0


def test_after_vc_starts_say_answers_voice_off_without_speaking(client: TestClient, launcher: FakeWorkerLauncher) -> None:
    body = client.post("/say", json={"text": "Hello"}).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "VOICE_OFF"
    assert launcher.current.commands == []


def test_after_vc_starts_listen_answers_muted_at_once_without_opening_the_microphone(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    wait_for_whisper(client)

    began = time.monotonic()
    body = listen(client, timeout_s=5.0)
    took_s = time.monotonic() - began

    assert body == {"ok": True, "outcome": "muted"}
    assert took_s < 1.0
    assert microphone.attempts == 0
