from __future__ import annotations

import threading
import time

import pytest
from fastapi.testclient import TestClient

from conftest import build_settings
from fake_speech_worker import FakeBehaviour, FakeWorkerLauncher
from speech_calls import PAUSE_AFTER_WORDS, SENTENCE, say_in_background
from computer_controller.modules.vc.speech_out import SpeechOut


class RecordingSleep:
    def __init__(self, real_pause_s: float = 0.001) -> None:
        self.delays: list[float] = []
        self.recorded = threading.Condition()
        self._real_pause_s = real_pause_s

    def __call__(self, delay_s: float) -> None:
        with self.recorded:
            self.delays.append(delay_s)
            self.recorded.notify_all()
        time.sleep(self._real_pause_s)

    def wait_for_count(self, count: int, timeout_s: float = 5.0) -> bool:
        with self.recorded:
            return self.recorded.wait_for(lambda: len(self.delays) >= count, timeout_s)


def wait_until_restarted(speech: SpeechOut, restarts: int, timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if speech.restarts >= restarts and speech.worker_alive:
            return True
        time.sleep(0.01)
    return False


def wait_until_worker_alive(client: TestClient, timeout_s: float = 5.0) -> dict:
    deadline = time.monotonic() + timeout_s
    while True:
        worker = client.get("/status").json()["voice_worker"]
        if worker["alive"] or time.monotonic() >= deadline:
            return worker
        time.sleep(0.01)


def test_dead_worker_is_restarted_and_speaks_again(client: TestClient, started: dict, launcher) -> None:
    launcher.current.die()

    assert launcher.wait_for_launch_count(2)
    worker = wait_until_worker_alive(client)
    reply = client.post("/say", json={"text": "Back again"}).json()

    assert worker["alive"] is True
    assert worker["restarts"] == 1
    assert worker["last_exit_at"] is not None
    assert worker["failing"] is False
    assert reply["outcome"] == "finished"
    assert reply["spoken_until_word"] == "again"
    assert launcher.current.commands == ["speak u1 Back again"]


@pytest.mark.parametrize("launcher", [FakeBehaviour(pause_after_words=PAUSE_AFTER_WORDS)], indirect=True)
def test_worker_dying_mid_say_reports_engine_not_ready(client: TestClient, started: dict, launcher) -> None:
    first_worker = launcher.current
    thread, reply = say_in_background(client, SENTENCE)
    assert first_worker.paused.wait(5)

    first_worker.die()
    thread.join(5)

    assert reply["ok"] is False
    assert reply["error"]["code"] == "ENGINE_NOT_READY"
    assert launcher.wait_for_launch_count(2)
    assert client.get("/status").json()["speaking"] is False


def test_worker_that_exits_at_every_start_is_restarted_with_growing_delay() -> None:
    settings = build_settings(worker_restart_delay_s=0.01, worker_restart_max_delay_s=0.04)
    launcher = FakeWorkerLauncher(quick_exit_on=frozenset(range(1, 1001)))
    sleep = RecordingSleep()
    speech = SpeechOut(settings, launch=launcher, sleep=sleep)

    speech.start()
    assert sleep.wait_for_count(6)
    status = speech.worker_status()
    speech.shutdown()

    assert sleep.delays[:6] == [0.01, 0.02, 0.04, 0.04, 0.04, 0.04]
    assert status["failing"] is True
    assert status["last_exit_at"] is not None


def test_failing_clears_once_a_restarted_worker_stays_up() -> None:
    settings = build_settings(worker_stable_after_s=0.2)
    launcher = FakeWorkerLauncher(quick_exit_on=frozenset({1, 2, 3, 4}))
    speech = SpeechOut(settings, launch=launcher)

    speech.start()
    assert launcher.wait_for_launch_count(5)
    failing_right_after_restart = speech.worker_status()["failing"]
    time.sleep(0.3)
    status = speech.worker_status()
    speech.shutdown()

    assert failing_right_after_restart is True
    assert status == {"alive": True, "restarts": 4, "last_exit_at": status["last_exit_at"], "failing": False}


def test_launch_error_does_not_stop_the_restarts() -> None:
    settings = build_settings()
    launcher = FakeWorkerLauncher(launch_fails_on=frozenset({2, 3}))
    speech = SpeechOut(settings, launch=launcher)
    speech.start()

    launcher.current.die()
    assert wait_until_restarted(speech, restarts=1)
    result = speech.speak("Still here")
    status = speech.worker_status()
    speech.shutdown()

    assert launcher.attempts == 4
    assert status["restarts"] == 1
    assert result.outcome == "finished"
    assert result.spoken_until_word == "here"


def test_restarts_keep_going_past_a_thousand_failed_launches() -> None:
    settings = build_settings(worker_restart_delay_s=0.01, worker_restart_max_delay_s=0.04)
    failed_launches = 1100
    launcher = FakeWorkerLauncher(quick_exit_on=frozenset({1}), launch_fails_on=frozenset(range(2, 2 + failed_launches)))
    sleep = RecordingSleep(real_pause_s=0.0)
    speech = SpeechOut(settings, launch=launcher, sleep=sleep)

    speech.start()
    restarted = wait_until_restarted(speech, restarts=1, timeout_s=30.0)
    speech.shutdown()

    assert restarted is True
    assert launcher.attempts == 2 + failed_launches
    assert max(sleep.delays) == 0.04


def test_shutdown_while_a_worker_is_starting_kills_the_new_worker() -> None:
    settings = build_settings()
    launcher = FakeWorkerLauncher(hold_launch_on=2)
    speech = SpeechOut(settings, launch=launcher)
    speech.start()

    launcher.current.die()
    assert launcher.held_launch_entered.wait(5)
    speech.shutdown()
    launcher.held_launch_release.set()
    assert launcher.wait_for_launch_count(2)
    new_worker = launcher.current
    deadline = time.monotonic() + 2.0
    while new_worker.is_alive() and time.monotonic() < deadline:
        time.sleep(0.01)

    assert new_worker.is_alive() is False


def test_failing_counts_only_quick_exits_after_a_stable_worker() -> None:
    settings = build_settings(worker_stable_after_s=0.1)
    launcher = FakeWorkerLauncher(quick_exit_on=frozenset({2, 3}))
    speech = SpeechOut(settings, launch=launcher)
    speech.start()
    time.sleep(0.2)

    launcher.current.die()
    assert wait_until_restarted(speech, restarts=3)
    status = speech.worker_status()
    speech.shutdown()

    assert status["failing"] is False


def test_failing_shows_after_three_failed_launches_and_clears_once_a_worker_stays_up() -> None:
    settings = build_settings(worker_stable_after_s=0.2)
    launcher = FakeWorkerLauncher(launch_fails_on=frozenset({2, 3, 4}), hold_launch_on=5)
    speech = SpeechOut(settings, launch=launcher)
    speech.start()
    time.sleep(0.3)

    launcher.current.die()
    assert launcher.held_launch_entered.wait(5)
    status_after_three_failed_launches = speech.worker_status()
    launcher.held_launch_release.set()
    assert wait_until_restarted(speech, restarts=1)
    time.sleep(0.3)
    status_after_worker_stayed_up = speech.worker_status()
    speech.shutdown()

    assert status_after_three_failed_launches["alive"] is False
    assert status_after_three_failed_launches["failing"] is True
    assert status_after_worker_stayed_up["alive"] is True
    assert status_after_worker_stayed_up["failing"] is False


def test_failing_shows_after_three_quick_exits() -> None:
    settings = build_settings(worker_stable_after_s=0.1)
    launcher = FakeWorkerLauncher(quick_exit_on=frozenset({2, 3, 4}))
    speech = SpeechOut(settings, launch=launcher)
    speech.start()
    time.sleep(0.2)

    launcher.current.die()
    assert wait_until_restarted(speech, restarts=4)
    status = speech.worker_status()
    speech.shutdown()

    assert status["failing"] is True
