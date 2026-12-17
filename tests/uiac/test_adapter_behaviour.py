from __future__ import annotations

import asyncio
import re
import threading
from collections.abc import Callable, Iterator
from pathlib import Path
from typing import Any

import comtypes
import pytest

from computer_controller.api import uiac as adapter
from computer_controller.api.uiac import ModuleNotStartedError, UiacModule
from computer_controller.modules.uiac import actions, capture, focus, uia, watch, windowing
from computer_controller.modules.uiac.errors import ControllerError

from .conftest import TestClient, build_uiac_settings

ELEMENT_NOT_AVAILABLE = -2147220991
WINDOW_SCOPE = {"scope": {"hwnd": 4242}}
ELEMENT_SELECTOR = {"selector": {"scope": {"hwnd": 4242}, "automation_id": "x"}}
IDENTITY = {"name": "Fake", "automation_id": "x"}
ELEMENT_ACTIONS = [
    ("/invoke", "invoke", "invoke", {}),
    ("/toggle", "toggle", "toggle", {"state": "on"}),
    ("/set-value", "set-value", "set_value", {"value": "text"}),
    ("/select", "select", "select", {}),
    ("/expand", "expand", "expand", {}),
    ("/collapse", "collapse", "collapse", {}),
    ("/scroll-into-view", "scroll-into-view", "scroll_into_view", {}),
    ("/pattern", "pattern", "call_pattern", {"pattern": "WindowPattern", "method": "Close"}),
]
WINDOW_ACTIONS = [
    ("/window/place", "place", "place", {"monitor": 1}),
    ("/window/move", "move", "move", {"x": 1, "y": 2}),
    ("/window/resize", "resize", "resize", {"width": 300, "height": 200}),
    ("/window/set-state", "set-state", "set_state", {"state": "normal"}),
    ("/window/snap", "snap", "snap", {"monitor": 1, "zone": "left"}),
    ("/window/activate", "activate", "activate", {}),
]


class FakeControl:
    Name = "Display is 42"


def com_error(hresult: int) -> comtypes.COMError:
    return comtypes.COMError(hresult, "fake", (None, None, None, 0, None))


def answer_with(result: Any) -> Callable[..., Any]:
    def answer(*args: Any, **kwargs: Any) -> Any:
        return result

    return answer


@pytest.fixture
def control(monkeypatch: pytest.MonkeyPatch) -> FakeControl:
    found = FakeControl()
    monkeypatch.setattr(uia, "resolve_one", answer_with(found))
    monkeypatch.setattr(adapter, "identity_of", answer_with(IDENTITY))
    return found


@pytest.fixture
def described(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    element = {"name": "Fake", "enabled": True, "visible": False}
    monkeypatch.setattr(adapter, "describe", lambda *args, **kwargs: dict(element))
    return element


@pytest.mark.parametrize(("path", "action", "function_name", "extra"), ELEMENT_ACTIONS)
def test_element_actions_answer_with_the_element_and_the_result(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch, path: str, action: str, function_name: str, extra: dict
) -> None:
    monkeypatch.setattr(actions, function_name, answer_with({"done": function_name}))

    body = client.post(path, json={**ELEMENT_SELECTOR, **extra}).json()

    assert body == {"ok": True, "action": action, "element": IDENTITY, "result": {"done": function_name}}


def test_focus_answers_with_the_element_and_the_result(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(focus, "focus_element", answer_with({"has_keyboard_focus": True, "accepted": True}))

    body = client.post("/focus", json=ELEMENT_SELECTOR).json()

    assert body["action"] == "focus"
    assert body["result"] == {"has_keyboard_focus": True, "accepted": True}


@pytest.mark.parametrize(("path", "action", "function_name", "extra"), WINDOW_ACTIONS)
def test_window_actions_answer_with_the_window_afterwards(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch, path: str, action: str, function_name: str, extra: dict
) -> None:
    monkeypatch.setattr(windowing, "window_handle_of", answer_with(4242))
    monkeypatch.setattr(windowing, function_name, answer_with({"done": function_name}))
    monkeypatch.setattr(windowing, "describe_window", lambda hwnd: {"hwnd": hwnd})

    body = client.post(path, json={**WINDOW_SCOPE, **extra}).json()

    assert body == {"ok": True, "action": action, "window": {"hwnd": 4242}, "result": {"done": function_name}}


def test_tree_answers_with_the_dumped_tree(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uia, "dump_tree", answer_with({"name": "root"}))

    body = client.post("/tree", json=WINDOW_SCOPE).json()

    assert body == {"ok": True, "tree": {"name": "root"}}


def test_find_all_answers_with_every_match(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(uia, "find_elements", answer_with([{"name": "a"}, {"name": "b"}]))

    body = client.post("/find", json={**ELEMENT_SELECTOR, "all": True}).json()

    assert body == {"ok": True, "elements": [{"name": "a"}, {"name": "b"}]}


def test_find_one_answers_with_the_described_element(client: TestClient, control: FakeControl, described: dict) -> None:
    body = client.post("/find", json=ELEMENT_SELECTOR).json()

    assert body == {"ok": True, "elements": [described]}


def test_get_answers_with_the_element_state(client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(adapter, "read_state", answer_with({"value": "42"}))

    body = client.post("/get", json=ELEMENT_SELECTOR).json()

    assert body == {"ok": True, "element": {"value": "42"}}


def test_lookup_retries_until_the_window_appears(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    attempts: list[int] = []

    def appear_on_second_try(selector: Any) -> FakeControl:
        attempts.append(1)
        if len(attempts) < 2:
            raise ControllerError("WINDOW_NOT_FOUND", "not yet")
        return FakeControl()

    monkeypatch.setattr(uia, "resolve_one", appear_on_second_try)
    monkeypatch.setattr(adapter, "read_state", answer_with({"value": "42"}))

    body = client.post("/get", json={**ELEMENT_SELECTOR, "timeout_ms": 2000}).json()

    assert body["ok"] is True
    assert len(attempts) == 2


def test_com_failure_answers_uia_unavailable(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_with_com(*args: Any) -> None:
        raise com_error(-1)

    monkeypatch.setattr(uia, "list_windows", fail_with_com)

    body = client.post("/windows", json={}).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "UIA_UNAVAILABLE"


@pytest.mark.parametrize(
    ("condition", "extra"),
    [
        ("exists", {}),
        ("enabled", {}),
        ("value_equals", {"field": "name", "value": "Display is 42"}),
        ("value_equals", {"field": "text", "value": "typed"}),
        ("value_equals", {"field": "value", "value": "42"}),
    ],
)
def test_wait_holds_for_a_present_element(
    client: TestClient, control: FakeControl, described: dict, monkeypatch: pytest.MonkeyPatch, condition: str, extra: dict
) -> None:
    monkeypatch.setattr(adapter, "read_text", answer_with("typed"))
    monkeypatch.setattr(adapter, "read_value", answer_with("42"))

    body = client.post("/wait", json={**ELEMENT_SELECTOR, "condition": condition, **extra}).json()

    assert body["ok"] is True
    assert body["condition"] == condition


@pytest.mark.parametrize("condition", ["not_exists", "visible"])
def test_wait_times_out_with_the_last_observation(
    client: TestClient, control: FakeControl, described: dict, condition: str
) -> None:
    body = client.post("/wait", json={**ELEMENT_SELECTOR, "condition": condition, "timeout_ms": 100, "poll_interval_ms": 50}).json()

    assert body["error"]["code"] == "TIMEOUT"
    assert body["error"]["details"]["last_observation"]["name"] == "Fake"


def test_wait_not_exists_keeps_waiting_on_an_ambiguous_match(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def ambiguous(selector: Any) -> None:
        raise ControllerError("AMBIGUOUS_MATCH", "two")

    monkeypatch.setattr(uia, "resolve_one", ambiguous)

    body = client.post("/wait", json={**ELEMENT_SELECTOR, "condition": "not_exists", "timeout_ms": 0}).json()

    assert body["error"]["details"]["last_observation"] == {"lookup": "AMBIGUOUS_MATCH"}


def test_wait_passes_on_a_lookup_error_that_is_not_transient(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    def bad(selector: Any) -> None:
        raise ControllerError("BAD_SELECTOR", "bad")

    monkeypatch.setattr(uia, "resolve_one", bad)

    body = client.post("/wait", json={**ELEMENT_SELECTOR, "condition": "exists"}).json()

    assert body["error"]["code"] == "BAD_SELECTOR"


def observing(states: list[Any]) -> Callable[..., dict[str, Any]]:
    remaining: Iterator[Any] = iter(states)

    def observe(*args: Any) -> dict[str, Any]:
        state = next(remaining)
        if isinstance(state, Exception):
            raise state
        return {"fingerprint": state, "state": {"name": state}}

    return observe


def post_wait_change(client: TestClient) -> dict[str, Any]:
    request = {**ELEMENT_SELECTOR, "watch": "name", "timeout_ms": 2000, "poll_interval_ms": 50}
    return client.post("/wait-change", json=request).json()


def test_wait_change_reports_the_change(client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "observe", observing(["a", "a", "b"]))

    body = post_wait_change(client)

    assert body["changed"] is True
    assert body["fingerprint"] == "b"


def test_wait_change_finds_the_element_again_after_it_disappeared(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "observe", observing(["a", com_error(ELEMENT_NOT_AVAILABLE), "b"]))

    body = post_wait_change(client)

    assert body["changed"] is True
    assert body["observation"] == {"name": "b"}


def test_wait_change_reports_a_lookup_when_the_element_is_gone(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "observe", observing(["a", com_error(ELEMENT_NOT_AVAILABLE)]))
    lookups: list[int] = []

    def gone_after_first(selector: Any) -> FakeControl:
        lookups.append(1)
        if len(lookups) > 1:
            raise ControllerError("ELEMENT_NOT_FOUND", "gone")
        return FakeControl()

    monkeypatch.setattr(uia, "resolve_one", gone_after_first)

    body = post_wait_change(client)

    assert body["changed"] is True
    assert body["observation"] == {"lookup": "ELEMENT_NOT_FOUND"}


def test_wait_change_passes_on_a_lookup_error_that_is_not_transient(
    client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(watch, "observe", observing(["a", com_error(ELEMENT_NOT_AVAILABLE)]))
    lookups: list[int] = []

    def ambiguous_after_first(selector: Any) -> FakeControl:
        lookups.append(1)
        if len(lookups) > 1:
            raise ControllerError("AMBIGUOUS_MATCH", "two")
        return FakeControl()

    monkeypatch.setattr(uia, "resolve_one", ambiguous_after_first)

    body = post_wait_change(client)

    assert body["error"]["code"] == "AMBIGUOUS_MATCH"


def test_wait_change_passes_on_other_com_failures(client: TestClient, control: FakeControl, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(watch, "observe", observing(["a", com_error(-1)]))

    body = post_wait_change(client)

    assert body["error"]["code"] == "UIA_UNAVAILABLE"


REPO_DIR = Path(__file__).resolve().parents[2]
APP_CAPTURE_DIR = REPO_DIR / "runs" / "captures"
FAKE_PIXELS = capture.WindowPixels(hwnd=4242, width=2, height=1, rgb=b"\x01\x02\x03\x01\x02\x03")


@pytest.fixture
def captured_window(control: FakeControl, monkeypatch: pytest.MonkeyPatch) -> list[str]:
    encoding_threads: list[str] = []
    real_encode_png = capture.encode_png

    def encode_and_note_the_thread(width: int, height: int, rgb: bytes) -> bytes:
        encoding_threads.append(threading.current_thread().name)
        return real_encode_png(width, height, rgb)

    monkeypatch.setattr(windowing, "window_handle_of", answer_with(4242))
    monkeypatch.setattr(windowing, "describe_window", lambda hwnd: {"hwnd": hwnd})
    monkeypatch.setattr(capture, "grab_window", answer_with(FAKE_PIXELS))
    monkeypatch.setattr(capture, "encode_png", encode_and_note_the_thread)
    return encoding_threads


def post_capture(client: TestClient) -> dict[str, Any]:
    body = client.post("/window/capture", json=WINDOW_SCOPE).json()
    saved = Path(body["result"]["path"])
    saved.unlink(missing_ok=True)
    return body


def test_window_capture_saves_in_the_app_runs_captures_folder(client: TestClient, captured_window: list[str]) -> None:
    body = post_capture(client)

    saved = Path(body["result"]["path"])
    assert saved.parent == APP_CAPTURE_DIR
    assert re.fullmatch(r"window-4242-\d{8}-\d{6}-\d{6}\.png", saved.name)


def test_window_capture_answers_like_the_core_save(client: TestClient, captured_window: list[str]) -> None:
    body = post_capture(client)

    encoded = capture.encode_png(FAKE_PIXELS.width, FAKE_PIXELS.height, FAKE_PIXELS.rgb)
    result = body["result"]
    assert body["ok"] is True
    assert body["action"] == "capture"
    assert body["window"] == {"hwnd": 4242}
    assert list(result) == ["path", "width", "height", "bytes", "uniform"]
    assert result["width"] == 2
    assert result["height"] == 1
    assert result["bytes"] == len(encoded)
    assert result["uniform"] is True


def test_window_capture_saves_on_the_uiac_files_thread(client: TestClient, captured_window: list[str]) -> None:
    post_capture(client)

    assert len(captured_window) == 1
    assert captured_window[0].startswith("uiac-files")


def test_stop_twice_after_start_does_nothing_more() -> None:
    module = UiacModule(read_environment=lambda prefix: {})
    settings = build_uiac_settings()

    async def start_then_stop_twice() -> None:
        await module.start(settings)
        await module.stop()
        await module.stop()

    asyncio.run(start_then_stop_twice())

    with pytest.raises(ModuleNotStartedError):
        module.file_executor


def test_calls_before_start_are_refused() -> None:
    module = UiacModule()

    with pytest.raises(ModuleNotStartedError):
        module.calls


def test_stop_without_start_does_nothing() -> None:
    module = UiacModule()

    asyncio.run(module.stop())

    with pytest.raises(ModuleNotStartedError):
        module.calls
