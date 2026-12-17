from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from fake_microphone import FakeMicrophoneOpener
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from speech_calls import SENTENCE, say_in_background
from test_barge_in import PAUSED_AT_A_WORD
from test_listen import ONE_TURN, listen, listen_in_background, wait_for_whisper
from wait import wait_until

BEFORE_SPEECH_S = 0.3


def test_start_without_a_body_switches_the_voice_on_in_continuous_mode(client: TestClient, microphone: FakeMicrophoneOpener) -> None:
    body = client.post("/start").json()
    wait_until(lambda: client.get("/status").json()["microphone"]["open"] is True)
    status = client.get("/status").json()

    assert body == {"ok": True, "toggle_on": True, "mode": "continuous", "listening": True}
    assert status["toggle_on"] is True
    assert status["mode"] == "continuous"
    assert microphone.attempts == 1


def test_start_in_push_to_talk(client: TestClient) -> None:
    body = client.post("/start", json={"mode": "ptt"}).json()

    assert body["mode"] == "ptt"
    assert client.get("/status").json()["mode"] == "ptt"


@pytest.mark.parametrize("body", [{"mode": "shout"}, {"mode": "ptt", "session_id": "x"}])
def test_start_rejects_an_unknown_mode_or_field(client: TestClient, body: dict) -> None:
    response = client.post("/start", json=body)

    assert response.status_code == 422
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_a_start_answers_every_waiting_listen_taken_over(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)
    first, first_reply = listen_in_background(client, timeout_s=5.0)
    second, second_reply = listen_in_background(client, timeout_s=5.0)
    wait_until(lambda: len(client.app.state.speech_in._waiters) == 2)

    client.post("/start")
    first.join(5)
    second.join(5)

    assert first_reply == {"ok": True, "outcome": "taken_over"}
    assert second_reply == {"ok": True, "outcome": "taken_over"}


def test_a_listen_after_a_start_is_served(client: TestClient, started: dict) -> None:
    wait_for_whisper(client)
    client.post("/start")

    body = listen(client, timeout_s=0.5)

    assert body == {"ok": True, "outcome": "timeout"}


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN, hold_at_s=BEFORE_SPEECH_S)], indirect=True)
def test_a_turn_heard_after_a_start_goes_to_the_listen_after_it_with_the_microphone_kept_open(client: TestClient, started: dict, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())
    client.post("/start")

    microphone.current.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    body = listen(client)

    assert body["outcome"] == "turn"
    assert body["text"] == HEARD_TEXT
    assert len(microphone.opened) == 1


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_a_start_drops_the_unread_turns_heard_before_it(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: whisper.pipeline is not None and whisper.pipeline.finished == 1)

    client.post("/start")
    body = listen(client, timeout_s=0.5)

    assert body == {"ok": True, "outcome": "timeout"}


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
def test_a_start_while_the_voice_is_off_drops_the_unread_turns_too(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: whisper.pipeline is not None and whisper.pipeline.finished == 1)
    client.post("/toggle", json={"on": False})

    client.post("/start")
    body = listen(client, timeout_s=0.5)

    assert body == {"ok": True, "outcome": "timeout"}


@pytest.mark.parametrize("launcher", [PAUSED_AT_A_WORD], indirect=True)
def test_a_start_stops_the_voice_playing(client: TestClient, started: dict, launcher: FakeWorkerLauncher) -> None:
    thread, reply = say_in_background(client, SENTENCE)
    wait_until(lambda: bool(launcher.launched) and launcher.current.paused.is_set())

    client.post("/start")
    thread.join(5)

    assert reply["outcome"] == "interrupted"
    assert "stop" in launcher.current.commands
    assert client.get("/status").json()["speaking"] is False


@pytest.mark.parametrize("microphone", [FakeMicrophoneOpener(ONE_TURN)], indirect=True)
@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(hold_transcribing=True)], indirect=True)
def test_a_turn_still_being_transcribed_when_a_start_comes_is_dropped(client: TestClient, started: dict, whisper: FakeWhisperLoader) -> None:
    wait_for_whisper(client)
    wait_until(lambda: whisper.pipeline.started.is_set())
    client.post("/start")

    whisper.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    body = listen(client, timeout_s=0.5)

    assert body["outcome"] == "timeout"


@pytest.mark.parametrize("path", ["/sessions", "/sessions/sess_1/say", "/sessions/sess_1/listen", "/sessions/sess_1/stop-speaking"])
def test_the_session_routes_are_gone(client: TestClient, path: str) -> None:
    response = client.post(path)

    assert response.status_code == 404


def test_no_route_mentions_sessions(client: TestClient) -> None:
    paths = client.get("http://testserver/openapi.json").json()["paths"]

    vc_paths = [path for path in paths if path.startswith("/vc/")]
    assert sorted(vc_paths) == ["/vc/health", "/vc/listen", "/vc/say", "/vc/start", "/vc/status", "/vc/stop-speaking", "/vc/toggle"]
