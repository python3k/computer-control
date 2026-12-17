from __future__ import annotations

import asyncio
import threading
import time
from typing import Any, Awaitable, Callable, Iterator

import httpx
import pytest
import uvicorn

from conftest import build_settings, create_app
from fake_microphone import FakeMicrophoneOpener
from fake_speech_detector import FakeSpeechScorerLoader
from fake_speech_worker import FakeWorkerLauncher
from fake_whisper import HEARD_TEXT, FakeWhisperBehaviour, FakeWhisperLoader
from sounds import joined, quiet, speech
from computer_controller.modules.vc.errors import ControllerError
from computer_controller.modules.vc.speech_detector import SpeechDetector
from computer_controller.modules.vc.speech_in import HeardTurn, SpeechIn
from computer_controller.modules.vc.speech_out import SpeechOut
from computer_controller.modules.vc.stt import SpeechToText
from wait import wait_until

QUIET_THEN_ONE_TURN = joined(quiet(1.5), speech(0.99), quiet(3.3))
HOLD_BEFORE_SPEECH_S = 1.2
CLIENT_GIVES_UP_S = 0.2
SERVER_NOTICES_S = 1.2
LIVE_LISTEN_REGISTERS_S = 0.3
CONNECTION_CLOSE_SETTLES_S = 0.1


@pytest.fixture
def microphone() -> FakeMicrophoneOpener:
    return FakeMicrophoneOpener(QUIET_THEN_ONE_TURN, hold_at_s=HOLD_BEFORE_SPEECH_S)


@pytest.fixture
def server_url(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader, speech_scorer: FakeSpeechScorerLoader) -> Iterator[str]:
    settings = build_settings()
    speech = SpeechOut(settings, launch=FakeWorkerLauncher())
    stt = SpeechToText(settings, load=whisper)
    speech_detector = SpeechDetector(settings, load=speech_scorer)
    speech_in = SpeechIn(settings, stt=stt, open_microphone=microphone, speech_detector=speech_detector)
    app = create_app(settings, speech_out=speech, speech_in=speech_in)
    config = uvicorn.Config(app, host="127.0.0.1", port=0, log_level="warning", timeout_graceful_shutdown=1)
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()
    wait_until(lambda: server.started)
    port = server.servers[0].sockets[0].getsockname()[1]
    yield f"http://127.0.0.1:{port}/vc"
    server.should_exit = True
    thread.join(5)


def engines_ready(status: dict[str, Any]) -> bool:
    engines = [status["speech_to_text"], status["speech_detector"]]
    errors = [engine["error"] for engine in engines if engine["state"] == "error"]
    assert errors == [], f"an engine failed to load, so the scenario can never start: {errors}"
    return all(engine["state"] == "ready" for engine in engines)


def start_when_ready(server_url: str, microphone: FakeMicrophoneOpener) -> None:
    with httpx.Client(timeout=5) as client:
        wait_until(lambda: engines_ready(client.get(f"{server_url}/status").json()))
        client.post(f"{server_url}/start")
    wait_until(lambda: bool(microphone.opened) and microphone.current.held.is_set())


def abandon_a_listen(server_url: str) -> None:
    with httpx.Client(timeout=CLIENT_GIVES_UP_S) as client:
        with pytest.raises(httpx.ReadTimeout):
            client.post(f"{server_url}/listen", json={"timeout_s": 30})


def listen(server_url: str, timeout_s: float) -> dict[str, Any]:
    with httpx.Client(timeout=timeout_s + 5) as client:
        return client.post(f"{server_url}/listen", json={"timeout_s": timeout_s}).json()


def listen_in_background(server_url: str, timeout_s: float) -> tuple[threading.Thread, dict[str, Any]]:
    reply: dict[str, Any] = {}

    def call_listen() -> None:
        reply.update(listen(server_url, timeout_s))

    thread = threading.Thread(target=call_listen, daemon=True)
    thread.start()
    return thread, reply


def test_a_turn_goes_to_the_live_listen_not_to_one_its_client_abandoned(server_url: str, microphone: FakeMicrophoneOpener) -> None:
    start_when_ready(server_url, microphone)
    abandon_a_listen(server_url)
    thread, reply = listen_in_background(server_url, timeout_s=8.0)
    time.sleep(LIVE_LISTEN_REGISTERS_S)

    microphone.current.release.set()
    thread.join(15)

    assert reply["outcome"] == "turn"
    assert reply["text"] == HEARD_TEXT


def test_an_abandoned_listen_is_unregistered_so_the_turn_waits_for_the_next_listen(server_url: str, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    start_when_ready(server_url, microphone)
    abandon_a_listen(server_url)
    time.sleep(SERVER_NOTICES_S)

    microphone.current.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    reply = listen(server_url, timeout_s=3.0)

    assert reply["outcome"] == "turn"
    assert reply["text"] == HEARD_TEXT


def test_a_turn_given_to_a_listen_that_leaves_is_put_back_for_the_next_listen(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader, speech_scorer: FakeSpeechScorerLoader) -> None:
    settings = build_settings()
    speech_in = SpeechIn(settings, stt=SpeechToText(settings, load=whisper), open_microphone=microphone, speech_detector=SpeechDetector(settings, load=speech_scorer))

    async def leave_once_the_turn_has_arrived() -> bool:
        microphone.current.release.set()
        while whisper.pipeline.finished < 1:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        return True

    async def scenario() -> tuple[object, object]:
        speech_in.start(asyncio.get_running_loop())
        speech_in.take_over("continuous")
        while not engines_ready(speech_in.status()) or not (microphone.opened and microphone.current.held.is_set()):
            await asyncio.sleep(0.01)
        left = await speech_in.listen(5.0, leave_once_the_turn_has_arrived)
        kept = await speech_in.listen(1.0)
        speech_in.shutdown()
        return left, kept

    left, kept = asyncio.run(scenario())

    assert left == "abandoned"
    assert isinstance(kept, HeardTurn)
    assert kept.text == HEARD_TEXT


def test_of_two_waiting_listens_the_newest_gets_the_turn(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader, speech_scorer: FakeSpeechScorerLoader) -> None:
    settings = build_settings()
    speech_in = SpeechIn(settings, stt=SpeechToText(settings, load=whisper), open_microphone=microphone, speech_detector=SpeechDetector(settings, load=speech_scorer))

    async def scenario() -> tuple[object, object]:
        speech_in.start(asyncio.get_running_loop())
        speech_in.take_over("continuous")
        while not engines_ready(speech_in.status()) or not (microphone.opened and microphone.current.held.is_set()):
            await asyncio.sleep(0.01)
        older = asyncio.create_task(speech_in.listen(2.0))
        await asyncio.sleep(0.05)
        newer = asyncio.create_task(speech_in.listen(2.0))
        await asyncio.sleep(0.05)
        microphone.current.release.set()
        results = await asyncio.gather(older, newer)
        speech_in.shutdown()
        return results[0], results[1]

    older, newer = asyncio.run(scenario())

    assert older == "timeout"
    assert isinstance(newer, HeardTurn)


def test_a_turn_that_lands_on_an_abandoned_listen_before_it_is_noticed_is_kept_for_the_next_listen(server_url: str, microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    start_when_ready(server_url, microphone)
    abandon_a_listen(server_url)
    time.sleep(CONNECTION_CLOSE_SETTLES_S)

    microphone.current.release.set()
    wait_until(lambda: whisper.pipeline.finished == 1)
    reply = listen(server_url, timeout_s=3.0)

    assert reply["outcome"] == "turn"
    assert reply["text"] == HEARD_TEXT


def run_scenario(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader, scenario: Callable[[SpeechIn], Awaitable[Any]]) -> Any:
    settings = build_settings()
    speech_in = SpeechIn(settings, stt=SpeechToText(settings, load=whisper), open_microphone=microphone, speech_detector=SpeechDetector(settings, load=FakeSpeechScorerLoader()))

    async def started_then_scenario() -> Any:
        speech_in.start(asyncio.get_running_loop())
        speech_in.take_over("continuous")
        while not engines_ready(speech_in.status()) or not (microphone.opened and microphone.current.held.is_set()):
            await asyncio.sleep(0.01)
        try:
            return await scenario(speech_in)
        finally:
            speech_in.shutdown()

    return asyncio.run(started_then_scenario())


def leave_once_a_result_has_arrived(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader, also: Callable[[], None] = lambda: None) -> Callable[[], Awaitable[bool]]:
    async def is_disconnected() -> bool:
        microphone.current.release.set()
        while whisper.pipeline.finished < 1:
            await asyncio.sleep(0.01)
        await asyncio.sleep(0.05)
        also()
        return True

    return is_disconnected


@pytest.mark.parametrize("whisper", [FakeWhisperBehaviour(transcribe_error="decoder crashed")], indirect=True)
def test_a_transcription_failure_given_to_a_listen_that_leaves_is_passed_on_like_a_turn(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    async def scenario(speech_in: SpeechIn) -> tuple[object, ControllerError | None]:
        left = await speech_in.listen(5.0, leave_once_a_result_has_arrived(microphone, whisper))
        try:
            await speech_in.listen(1.0)
        except ControllerError as error:
            return left, error
        return left, None

    left, error = run_scenario(microphone, whisper, scenario)

    assert left == "abandoned"
    assert error is not None
    assert error.code == "TRANSCRIPTION_FAILED"


def test_a_turn_given_to_a_listen_that_leaves_is_not_kept_once_a_start_took_over(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    async def scenario(speech_in: SpeechIn) -> object:
        a_start_takes_over = leave_once_a_result_has_arrived(microphone, whisper, also=lambda: speech_in.take_over("continuous"))
        await speech_in.listen(5.0, a_start_takes_over)
        return await speech_in.listen(0.5)

    after_the_start = run_scenario(microphone, whisper, scenario)

    assert after_the_start == "timeout"


def test_a_turn_reaching_an_abandoned_newest_listen_goes_to_the_live_older_one(microphone: FakeMicrophoneOpener, whisper: FakeWhisperLoader) -> None:
    async def scenario(speech_in: SpeechIn) -> tuple[object, object]:
        older = asyncio.create_task(speech_in.listen(3.0))
        await asyncio.sleep(0.05)
        newer = asyncio.create_task(speech_in.listen(5.0, leave_once_a_result_has_arrived(microphone, whisper)))
        results = await asyncio.gather(older, newer)
        return results[0], results[1]

    older, newer = run_scenario(microphone, whisper, scenario)

    assert newer == "abandoned"
    assert isinstance(older, HeardTurn)
    assert older.text == HEARD_TEXT
