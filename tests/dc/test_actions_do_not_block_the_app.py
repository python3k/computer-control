from __future__ import annotations

import threading
import time
from unittest.mock import patch

from computer_controller.modules.dc.executor import DesktopExecutor, Point

from .conftest import TestClient, create_app

BOUNDS = {"screen": 1, "left": 0, "top": 0, "right": 1919, "bottom": 1079, "width": 1920, "height": 1080, "isPrimary": True}
CURSOR = Point(5, 6)
SLOW_ACTION_LIMIT_SECONDS = 3.0
ROOT_HEALTH_URL = "http://testserver/health"


def build_press_and_hold(action_id: str) -> dict:
    return {
        "actionId": action_id,
        "actionType": "pressAndHold",
        "screen": 1,
        "approval": {"required": False, "timeoutMs": 1000},
        "payload": {"button": "left", "holdMs": 10},
        "motion": {"durationMs": 0, "steps": 1, "easing": "linear"},
        "safety": {"abortOnUserInput": False},
    }


def build_key_chord_action(action_id: str) -> dict:
    return {
        "actionId": action_id,
        "actionType": "keyChord",
        "screen": 1,
        "approval": {"required": False, "timeoutMs": 1000},
        "payload": {"keys": ["ctrl", "c"]},
        "motion": {"durationMs": 0, "steps": 1, "easing": "linear"},
        "safety": {"abortOnUserInput": False},
    }


def test_root_health_answers_while_a_slow_dc_action_runs() -> None:
    client = TestClient(create_app())
    slow_action_started = threading.Event()
    release_slow_action = threading.Event()
    slow_action_finished = threading.Event()
    replies: list[int] = []

    def hold_until_released(button: str, hold_ms: int) -> None:
        slow_action_started.set()
        release_slow_action.wait(SLOW_ACTION_LIMIT_SECONDS)
        slow_action_finished.set()

    def post_slow_action() -> None:
        reply = client.post("/actions/execute", json=build_press_and_hold("slow-hold"))
        replies.append(reply.status_code)

    with (
        patch.object(DesktopExecutor, "resolve_screen", return_value=BOUNDS),
        patch.object(DesktopExecutor, "get_cursor", return_value=CURSOR),
        patch.object(DesktopExecutor, "press_and_hold", side_effect=hold_until_released),
    ):
        slow_request = threading.Thread(target=post_slow_action)
        slow_request.start()
        assert slow_action_started.wait(SLOW_ACTION_LIMIT_SECONDS)
        health_reply = client.get(ROOT_HEALTH_URL)
        health_answered_during_action = not slow_action_finished.is_set()
        release_slow_action.set()
        slow_request.join(SLOW_ACTION_LIMIT_SECONDS * 2)

    assert health_reply.status_code == 200
    assert health_answered_during_action
    assert replies == [200]


def test_two_dc_actions_never_run_at_the_same_time() -> None:
    client = TestClient(create_app())
    active_lock = threading.Lock()
    active_actions = [0]
    most_active_at_once = [0]

    def chord_slowly(keys: list[str], hold_ms: int) -> None:
        with active_lock:
            active_actions[0] += 1
            most_active_at_once[0] = max(most_active_at_once[0], active_actions[0])
        time.sleep(0.3)
        with active_lock:
            active_actions[0] -= 1

    statuses: list[int] = []

    def post_execute() -> None:
        reply = client.post("/actions/execute", json=build_key_chord_action("chord-execute"))
        statuses.append(reply.status_code)

    def post_typed_chord() -> None:
        reply = client.post("/actions/keyboard/chord", json={"keys": ["ctrl", "v"], "screen": 1})
        statuses.append(reply.status_code)

    with (
        patch.object(DesktopExecutor, "resolve_screen", return_value=BOUNDS),
        patch.object(DesktopExecutor, "get_cursor", return_value=CURSOR),
        patch.object(DesktopExecutor, "key_chord", side_effect=chord_slowly),
    ):
        requests = [threading.Thread(target=post_execute), threading.Thread(target=post_typed_chord)]
        for request in requests:
            request.start()
        for request in requests:
            request.join(SLOW_ACTION_LIMIT_SECONDS * 2)

    assert statuses == [200, 200]
    assert most_active_at_once[0] == 1


def test_dc_actions_run_on_the_dc_actions_thread() -> None:
    client = TestClient(create_app())
    thread_names: list[str] = []

    def record_the_thread(keys: list[str], hold_ms: int) -> None:
        thread_names.append(threading.current_thread().name)

    with (
        patch.object(DesktopExecutor, "resolve_screen", return_value=BOUNDS),
        patch.object(DesktopExecutor, "get_cursor", return_value=CURSOR),
        patch.object(DesktopExecutor, "key_chord", side_effect=record_the_thread),
    ):
        execute_reply = client.post("/actions/execute", json=build_key_chord_action("chord-thread"))
        typed_reply = client.post("/actions/keyboard/chord", json={"keys": ["ctrl", "v"], "screen": 1})

    assert execute_reply.status_code == 200
    assert typed_reply.status_code == 200
    assert len(thread_names) == 2
    assert all(name.startswith("dc-actions") for name in thread_names)
