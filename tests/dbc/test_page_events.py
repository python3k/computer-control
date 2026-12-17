from __future__ import annotations

import asyncio
import json

import pytest

from computer_controller.modules.dbc import page_events
from computer_controller.modules.dbc.page_events import PageEventListener, PageEventLog

TAB = "tab-1"


def console_call(level: str, *texts: str, timestamp: float = 1.0) -> dict:
    return {
        "type": level,
        "args": [{"type": "string", "value": text} for text in texts],
        "timestamp": timestamp,
        "stackTrace": {"callFrames": [{"url": "https://app.test/main.js", "lineNumber": 41}]},
    }


def test_console_call_is_recorded_with_level_text_and_location() -> None:
    log = PageEventLog()

    log.record("Runtime.consoleAPICalled", console_call("error", "Save failed:", "500"), TAB)

    entry = log.console_since(0)["entries"][0]
    assert entry["seq"] == 1
    assert entry["source"] == "console"
    assert entry["level"] == "error"
    assert entry["text"] == "Save failed: 500"
    assert entry["url"] == "https://app.test/main.js"
    assert entry["line"] == 41
    assert entry["tab_id"] == TAB


def test_non_string_console_arguments_are_rendered_as_text() -> None:
    log = PageEventLog()
    params = {"type": "log", "args": [{"type": "number", "value": 3}, {"type": "object", "description": "Object"}], "timestamp": 2.0}

    log.record("Runtime.consoleAPICalled", params, TAB)

    assert log.console_since(0)["entries"][0]["text"] == "3 Object"


def test_uncaught_exception_is_recorded_as_error() -> None:
    log = PageEventLog()
    params = {
        "timestamp": 3.0,
        "exceptionDetails": {
            "text": "Uncaught",
            "url": "https://app.test/main.js",
            "lineNumber": 7,
            "exception": {"description": "TypeError: x is undefined"},
        },
    }

    log.record("Runtime.exceptionThrown", params, TAB)

    entry = log.console_since(0)["entries"][0]
    assert entry["source"] == "exception"
    assert entry["level"] == "error"
    assert entry["text"] == "TypeError: x is undefined"
    assert entry["line"] == 7


def test_browser_log_entry_keeps_its_source() -> None:
    log = PageEventLog()
    params = {"entry": {"source": "security", "level": "error", "text": "Mixed Content", "url": "https://app.test/", "timestamp": 4.0}}

    log.record("Log.entryAdded", params, TAB)

    entry = log.console_since(0)["entries"][0]
    assert entry["source"] == "security"
    assert entry["text"] == "Mixed Content"


def test_replayed_console_message_is_recorded_once() -> None:
    log = PageEventLog()
    params = console_call("warning", "deprecated API", timestamp=5.0)

    log.record("Runtime.consoleAPICalled", params, TAB)
    log.record("Runtime.consoleAPICalled", params, TAB)

    assert len(log.console_since(0)["entries"]) == 1


def test_same_text_at_another_moment_is_recorded_again() -> None:
    log = PageEventLog()

    log.record("Runtime.consoleAPICalled", console_call("log", "tick", timestamp=6.0), TAB)
    log.record("Runtime.consoleAPICalled", console_call("log", "tick", timestamp=7.0), TAB)

    assert len(log.console_since(0)["entries"]) == 2


def test_error_status_response_is_recorded_with_request_method() -> None:
    log = PageEventLog()
    log.record("Network.requestWillBeSent", {"requestId": "r1", "request": {"url": "https://api.test/items", "method": "POST"}}, TAB)

    log.record("Network.responseReceived", {"requestId": "r1", "type": "Fetch", "response": {"url": "https://api.test/items", "status": 422, "statusText": "Unprocessable"}}, TAB)

    entry = log.network_since(0)["entries"][0]
    assert entry["url"] == "https://api.test/items"
    assert entry["method"] == "POST"
    assert entry["status"] == 422
    assert entry["status_text"] == "Unprocessable"
    assert entry["resource_type"] == "Fetch"
    assert entry["error_text"] is None


def test_successful_response_is_not_recorded() -> None:
    log = PageEventLog()

    log.record("Network.responseReceived", {"requestId": "r2", "response": {"url": "https://api.test/ok", "status": 200}}, TAB)

    assert log.network_since(0)["entries"] == []


def test_failed_request_is_recorded_with_error_and_cors_reason() -> None:
    log = PageEventLog()
    log.record("Network.requestWillBeSent", {"requestId": "r3", "request": {"url": "https://other.test/data", "method": "GET"}}, TAB)

    log.record("Network.loadingFailed", {"requestId": "r3", "type": "XHR", "errorText": "net::ERR_FAILED", "canceled": False, "corsErrorStatus": {"corsError": "MissingAllowOriginHeader"}}, TAB)

    entry = log.network_since(0)["entries"][0]
    assert entry["url"] == "https://other.test/data"
    assert entry["status"] is None
    assert entry["error_text"] == "net::ERR_FAILED"
    assert entry["blocked_reason"] == "MissingAllowOriginHeader"
    assert entry["canceled"] is False


def test_since_returns_only_newer_entries_and_the_cursor_to_continue_from() -> None:
    log = PageEventLog()
    log.record("Runtime.consoleAPICalled", console_call("log", "first", timestamp=8.0), TAB)
    log.record("Runtime.consoleAPICalled", console_call("log", "second", timestamp=9.0), TAB)

    page = log.console_since(1)

    assert [entry["text"] for entry in page["entries"]] == ["second"]
    assert page["next_since"] == 2
    assert log.console_since(2) == {"entries": [], "next_since": 2, "dropped": 0}


def test_full_log_drops_the_oldest_entry_and_counts_it() -> None:
    log = PageEventLog(capacity=2)

    for index in range(3):
        log.record("Runtime.consoleAPICalled", console_call("log", f"m{index}", timestamp=float(index)), TAB)

    page = log.console_since(0)
    assert [entry["text"] for entry in page["entries"]] == ["m1", "m2"]
    assert page["dropped"] == 1


class FakeWebSocket:
    def __init__(self, messages: list[dict], on_drained) -> None:
        self.sent: list[dict] = []
        self._messages = [json.dumps(message) for message in messages]
        self._on_drained = on_drained

    async def send(self, raw: str) -> None:
        self.sent.append(json.loads(raw))

    async def recv(self) -> str:
        if self._messages:
            return self._messages.pop(0)
        self._on_drained()
        await asyncio.sleep(10)
        return "{}"

    async def __aenter__(self) -> "FakeWebSocket":
        return self

    async def __aexit__(self, *exc) -> None:
        return None


def test_listener_enables_domains_records_events_and_stops_when_the_tab_changes(monkeypatch: pytest.MonkeyPatch) -> None:
    state = {"tab": TAB}
    events = [
        {"id": 1, "result": {}},
        {"method": "Runtime.consoleAPICalled", "params": console_call("error", "boom", timestamp=10.0)},
    ]
    socket = FakeWebSocket(events, on_drained=lambda: state.update(tab="tab-2"))
    connected_urls = []

    def fake_connect(url, **kwargs):
        connected_urls.append(url)
        return socket

    async def websocket_url_for_tab(tab_id: str) -> str:
        return f"ws://{tab_id}"

    monkeypatch.setattr(page_events.websockets, "connect", fake_connect)
    monkeypatch.setattr(page_events, "TAB_CHECK_INTERVAL_S", 0.01)
    listener = PageEventListener(active_tab_id=lambda: state["tab"], websocket_url_for_tab=websocket_url_for_tab)

    asyncio.run(listener._listen("ws://tab-1", TAB))

    assert connected_urls == ["ws://tab-1"]
    assert [command["method"] for command in socket.sent] == ["Runtime.enable", "Log.enable", "Network.enable"]
    assert [entry["text"] for entry in listener.log.console_since(0)["entries"]] == ["boom"]


def test_listener_retries_after_a_lost_connection_and_stops_cleanly(monkeypatch: pytest.MonkeyPatch) -> None:
    attempts = []

    async def websocket_url_for_tab(tab_id: str) -> str:
        attempts.append(tab_id)
        raise OSError("debug port closed")

    monkeypatch.setattr(page_events, "FIRST_RETRY_DELAY_S", 0.01)
    monkeypatch.setattr(page_events, "MAX_RETRY_DELAY_S", 0.01)

    async def run_briefly() -> PageEventListener:
        listener = PageEventListener(active_tab_id=lambda: TAB, websocket_url_for_tab=websocket_url_for_tab)
        listener.start()
        await asyncio.sleep(0.1)
        await listener.stop()
        return listener

    listener = asyncio.run(run_briefly())

    assert len(attempts) >= 2
    assert listener.listening is False
