from __future__ import annotations

import os
from unittest.mock import patch

import pytest

from computer_controller.modules.dc.executor import ControllerError, DesktopExecutor, Point

from .conftest import TestClient, create_app

BOUNDS = {"screen": 1, "left": 0, "top": 0, "right": 1919, "bottom": 1079, "width": 1920, "height": 1080, "isPrimary": True}
CURSOR = Point(5, 6)


def build_action(action_id: str, action_type: str, payload: dict, required: bool = False) -> dict:
    return {
        "actionId": action_id,
        "actionType": action_type,
        "screen": 1,
        "approval": {"required": required, "timeoutMs": 1000},
        "payload": payload,
        "motion": {"durationMs": 0, "steps": 1, "easing": "linear"},
        "safety": {"abortOnUserInput": False},
    }


def post_with_fixed_screen(client: TestClient, path: str, body: dict) -> dict:
    with (
        patch.object(DesktopExecutor, "resolve_screen", return_value=BOUNDS),
        patch.object(DesktopExecutor, "get_cursor", return_value=CURSOR),
    ):
        reply = client.post(path, json=body)
    assert reply.status_code == 200
    return reply.json()


@pytest.mark.parametrize(
    ("action_type", "payload"),
    [
        ("moveMouse", {"x": 10, "y": 20}),
        ("mouseClick", {"x": 10, "y": 20, "button": "left"}),
        ("mouseClick", {"button": "left"}),
        ("scroll", {"x": 10, "y": 20, "deltaX": 0, "deltaY": 120}),
        ("scroll", {"deltaX": 0, "deltaY": 120}),
        ("pressAndHold", {"button": "left", "holdMs": 10}),
    ],
)
def test_dry_run_answers_success_without_input(action_type: str, payload: dict) -> None:
    os.environ["DESKTOP_CONTROLLER_DRY_RUN"] = "1"
    client = TestClient(create_app())

    body = post_with_fixed_screen(client, "/actions/execute", build_action(f"dry-{action_type}", action_type, payload))

    assert body["status"] == "success"
    assert body["code"] == "OK"
    assert body["details"]["executionMode"] == "dry_run"


def test_dry_run_screenshot_reports_the_snapshot() -> None:
    os.environ["DESKTOP_CONTROLLER_DRY_RUN"] = "1"
    client = TestClient(create_app())
    with patch("computer_controller.api.dc.take_snapshot") as take_snapshot:
        take_snapshot.return_value.model_dump.return_value = {"id": "snap"}
        body = post_with_fixed_screen(client, "/actions/execute", build_action("dry-shot", "takeScreenshot", {}))

    assert body["details"]["snapshot"] == {"id": "snap"}
    assert body["details"]["executionMode"] == "dry_run"


def test_dry_run_type_text_reports_dry_run() -> None:
    os.environ["DESKTOP_CONTROLLER_DRY_RUN"] = "1"
    client = TestClient(create_app())

    body = post_with_fixed_screen(client, "/actions/keyboard/type", {"text": "hi"})

    assert body["details"]["executionMode"] == "dry_run"


@pytest.mark.parametrize(
    ("action_type", "payload", "executor_method"),
    [
        ("pressAndHold", {"button": "left", "holdMs": 10}, "press_and_hold"),
        ("drag", {"fromX": 1, "fromY": 2, "toX": 3, "toY": 4, "button": "left"}, "drag"),
        ("keyChord", {"keys": ["ctrl", "c"]}, "key_chord"),
        ("typeText", {"text": "hi"}, "type_text"),
    ],
)
def test_live_action_failure_answers_with_the_controller_error_code(
    action_type: str, payload: dict, executor_method: str
) -> None:
    client = TestClient(create_app())
    failure = ControllerError("SOME_FAILURE", "it failed")
    with patch.object(DesktopExecutor, executor_method, side_effect=failure):
        body = post_with_fixed_screen(client, "/actions/execute", build_action(f"fail-{action_type}", action_type, payload))

    assert body["status"] == "failed"
    assert body["code"] == "SOME_FAILURE"


def test_live_action_unexpected_error_answers_action_execution_failed() -> None:
    client = TestClient(create_app())
    with patch.object(DesktopExecutor, "press_and_hold", side_effect=RuntimeError("boom")):
        body = post_with_fixed_screen(
            client, "/actions/execute", build_action("boom", "pressAndHold", {"button": "left", "holdMs": 10})
        )

    assert body["status"] == "failed"
    assert body["code"] == "ACTION_EXECUTION_FAILED"


def test_live_press_and_hold_succeeds_through_the_executor() -> None:
    client = TestClient(create_app())
    with patch.object(DesktopExecutor, "press_and_hold") as press_and_hold:
        body = post_with_fixed_screen(
            client, "/actions/execute", build_action("hold", "pressAndHold", {"button": "left", "holdMs": 10}, True)
        )

    press_and_hold.assert_called_once()
    assert body["status"] == "success"


def test_live_drag_succeeds_through_the_executor() -> None:
    client = TestClient(create_app())
    with patch.object(DesktopExecutor, "drag", return_value=3):
        body = post_with_fixed_screen(
            client,
            "/actions/execute",
            build_action("drag", "drag", {"fromX": 1, "fromY": 2, "toX": 3, "toY": 4, "button": "left"}),
        )

    assert body["status"] == "success"


@pytest.mark.parametrize(
    ("path", "body", "executor_method"),
    [
        ("/actions/mouse/move", {"x": 1, "y": 2, "screen": 1}, "move_mouse"),
        ("/actions/mouse/drag-path", {"points": [{"x": 1, "y": 1}, {"x": 2, "y": 2}], "screen": 1}, "drag_path"),
    ],
)
@pytest.mark.parametrize(
    ("failure", "expected_code"),
    [
        (ControllerError("ACTION_INTERRUPTED_BY_USER", "moved"), "ACTION_INTERRUPTED_BY_USER"),
        (RuntimeError("boom"), "ACTION_EXECUTION_FAILED"),
    ],
)
def test_typed_routes_answer_failures_with_a_code(
    path: str, body: dict, executor_method: str, failure: Exception, expected_code: str
) -> None:
    client = TestClient(create_app())
    with patch.object(DesktopExecutor, executor_method, side_effect=failure):
        reply = post_with_fixed_screen(client, path, body)

    assert reply["code"] == expected_code


def test_stop_closes_the_state_store_and_a_second_stop_is_safe() -> None:
    client = TestClient(create_app())
    client.__exit__(None, None, None)
    client.__exit__(None, None, None)
