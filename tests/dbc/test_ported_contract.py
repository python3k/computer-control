from __future__ import annotations

import json
import logging

from computer_controller.api.dbc import DbcModule
from computer_controller.modules.dbc.errors import ControllerError

from .conftest import TestClient, create_app
from .stubs import StubSession


class ModuleClient(TestClient):
    __test__ = False

    def __init__(self, module: DbcModule, bearer_token: str | None) -> None:
        super().__init__(create_app(module, bearer_token))
        self.module = module
        self.__enter__()


def build_client(auth_mode: str = "disabled", bearer_token: str | None = None) -> ModuleClient:
    token = bearer_token if auth_mode == "bearer" else None
    return ModuleClient(DbcModule(), token)


def test_ensure_session_accepts_session_label_with_spaces_and_returns_metadata(monkeypatch) -> None:
    client = build_client()

    async def fake_ensure_session(request):
        return StubSession(session_id=request.session_id or "sess_generated", session_label=request.session_label)

    monkeypatch.setattr(client.module.manager, "ensure_session", fake_ensure_session)

    response = client.post(
        "/v1/sessions/ensure",
        json={
            "session_id": "sess_alpha",
            "session_label": "interactive chat",
            "browser_type": "edge",
            "headless": False,
            "attach_policy": "reuse_or_create",
            "initial_url": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["session"]["session_id"] == "sess_alpha"
    assert response.json()["session"]["session_label"] == "interactive chat"


def test_ensure_session_accepts_unicode_session_label(monkeypatch) -> None:
    client = build_client()

    async def fake_ensure_session(request):
        return StubSession(session_id=request.session_id or "sess_generated", session_label=request.session_label)

    monkeypatch.setattr(client.module.manager, "ensure_session", fake_ensure_session)

    response = client.post(
        "/v1/sessions/ensure",
        json={
            "session_id": "sess_unicode",
            "session_label": "über chat / 東京",
            "browser_type": "edge",
            "headless": False,
            "attach_policy": "reuse_or_create",
            "initial_url": None,
        },
    )

    assert response.status_code == 200
    assert response.json()["session"]["session_label"] == "über chat / 東京"


def test_ensure_session_rejects_non_url_safe_session_id() -> None:
    client = build_client()

    response = client.post(
        "/v1/sessions/ensure",
        json={
            "session_id": "interactive chat",
            "session_label": "interactive chat",
            "browser_type": "edge",
            "headless": False,
            "attach_policy": "reuse_or_create",
            "initial_url": None,
        },
    )

    assert response.status_code == 422
    assert any(error["loc"][-1] == "session_id" for error in response.json()["detail"])


def test_get_session_rejects_label_like_path_identifier() -> None:
    client = build_client()

    response = client.get("/v1/sessions/interactive%20chat")

    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_get_session_works_with_opaque_session_id(monkeypatch) -> None:
    client = build_client()

    def fake_get_session(session_id: str):
        assert session_id == "sess_alpha"
        return StubSession(session_id="sess_alpha", session_label="interactive chat")

    monkeypatch.setattr(client.module.manager, "get_session", fake_get_session)

    response = client.get("/v1/sessions/sess_alpha")

    assert response.status_code == 200
    assert response.json()["session"]["session_id"] == "sess_alpha"
    assert response.json()["session"]["session_label"] == "interactive chat"


def test_health_endpoint() -> None:
    client = build_client()
    response = client.get("/health")
    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "desktop-browser-controller"}


def test_auth_required_returns_401() -> None:
    client = build_client(auth_mode="bearer", bearer_token="secret")
    response = client.post(
        "/v1/sessions/ensure",
        json={
            "browser_type": "edge",
            "headless": False,
            "attach_policy": "reuse_or_create",
            "initial_url": None,
        },
    )
    assert response.status_code == 401


def test_invalid_headless_request_rejected_before_browser_work() -> None:
    client = build_client()
    response = client.post(
        "/v1/sessions/ensure",
        json={
            "browser_type": "edge",
            "headless": True,
            "attach_policy": "reuse_or_create",
            "initial_url": None,
        },
    )
    assert response.status_code == 200
    assert response.json()["ok"] is False
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_validation_logging_for_malformed_click_request(caplog) -> None:
    client = build_client()
    caplog.set_level(logging.WARNING, logger="computer_controller.api.dbc")

    response = client.post(
        "/v1/sessions/sess_invalid/click",
        json={
            "target": {"value": "ETFs"},
            "postcondition": {
                "kind": "text_present",
                "value": "Top Gainers",
                "target": {"strategy": "selector", "value": "main"},
            },
            "unexpected": "x" * 260,
        },
    )

    assert response.status_code == 422
    log_payload = next(
        json.loads(record.message)
        for record in caplog.records
        if "dbc_request_validation_failed" in record.message
    )
    assert log_payload["method"] == "POST"
    assert log_payload["path"] == "/dbc/v1/sessions/sess_invalid/click"
    assert log_payload["session_id"] == "sess_invalid"
    assert log_payload["request_body"]["target"]["value"] == "ETFs"
    assert log_payload["request_body"]["unexpected"].startswith("x" * 50)
    assert "<trimmed:" in log_payload["request_body"]["unexpected"]
    assert any(error["loc"][-1] == "strategy" for error in log_payload["errors"])
    assert any(error["type"] == "extra_forbidden" for error in log_payload["errors"])


def test_validation_logging_for_malformed_ensure_request(caplog) -> None:
    client = build_client()
    caplog.set_level(logging.WARNING, logger="computer_controller.api.dbc")

    response = client.post(
        "/v1/sessions/ensure",
        json={
            "session_id": "sess_payload",
            "browser_type": "edge",
            "headless": False,
            "attach_policy": "reuse_or_create",
            "tab_disposition": "new_tab",
            "initial_url": None,
            "extra_field": "should-not-pass",
        },
    )

    assert response.status_code == 422
    log_payload = next(
        json.loads(record.message)
        for record in caplog.records
        if "dbc_request_validation_failed" in record.message
    )
    assert log_payload["method"] == "POST"
    assert log_payload["path"] == "/dbc/v1/sessions/ensure"
    assert log_payload["session_id"] == "sess_payload"
    assert log_payload["request_body"]["tab_disposition"] == "new_tab"
    assert log_payload["request_body"]["extra_field"] == "should-not-pass"
    assert any(error["type"] == "extra_forbidden" for error in log_payload["errors"])


def test_click_returns_ambiguous_candidates_in_error_details(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_alpha", session_label="interactive chat")

    async def fake_click(target):
        raise ControllerError(
            "TARGET_AMBIGUOUS",
            "More than one visible element matched target.",
            {
                "match_count": 3,
                "candidates": [
                    {
                        "role": "button",
                        "text": "Search site",
                        "selector_hint": "#header-search",
                        "target": {"strategy": "selector", "value": "#header-search"},
                    },
                    {
                        "role": "button",
                        "text": "Search docs",
                        "selector_hint": "#footer-search",
                        "target": {"strategy": "selector", "value": "#footer-search"},
                    },
                ],
            },
        )

    session.click = fake_click
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_alpha/click",
        json={"target": {"strategy": "text", "value": "Search"}},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "TARGET_AMBIGUOUS"
    assert payload["error"]["details"]["match_count"] == 3
    assert len(payload["error"]["details"]["candidates"]) == 2
    assert payload["error"]["details"]["candidates"][0]["target"] == {
        "strategy": "selector",
        "value": "#header-search",
    }
    assert "next_action" not in payload["error"]


def test_open_url_invalid_request_returns_next_action(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_alpha", session_label="interactive chat")

    async def fake_navigate(url):
        raise ControllerError(
            "INVALID_REQUEST",
            "Cannot navigate to invalid URL",
            {"url": url},
        )

    session.navigate = fake_navigate
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_alpha/open_url",
        json={"url": "google.com"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["action"] == "open_url"
    assert payload["error"]["code"] == "INVALID_REQUEST"
    assert payload["error"]["message"] == "Cannot navigate to invalid URL"
    assert payload["error"]["details"] == {"url": "google.com"}
    assert payload["error"]["next_action"] == "Retry with a fully qualified URL including https:// scheme"


def test_open_url_non_invalid_failure_omits_next_action(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_alpha", session_label="interactive chat")

    async def fake_navigate(url):
        raise ControllerError("BROWSER_NOT_AVAILABLE", "Browser debugging connection closed during navigation.")

    session.navigate = fake_navigate
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_alpha/open_url",
        json={"url": "https://example.com"},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is False
    assert payload["error"]["code"] == "BROWSER_NOT_AVAILABLE"
    assert "next_action" not in payload["error"]


def test_scroll_action_returns_movement_evidence(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_scroll", session_label="interactive chat")
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_scroll/scroll",
        json={
            "target": {"strategy": "document"},
            "direction": "down",
            "delta_px": 700,
        },
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["action"] == "scroll"
    assert payload["result"]["scrolled"] is True
    assert payload["result"]["previous_offset"] == 0
    assert payload["result"]["new_offset"] == 700
    assert payload["evidence"]["movement_verified"] is True


def test_press_key_remains_separate_from_scroll_evidence(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_keys", session_label="interactive chat")
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_keys/press_key",
        json={"key": "PageDown", "modifiers": []},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["action"] == "press_key"
    assert payload["result"]["pressed"] is True
    assert payload["evidence"]["movement_verified"] is None


def test_dom_snapshot_truncated_field_passes_through_api(monkeypatch) -> None:
    """Contract test: truncated=True from dom_snapshot() must survive DomSnapshotBody
    serialization and appear in the API response. Regression guard for the extra='forbid'
    validation error that caused every dbc_get_dom_snapshot call to fail in production."""
    client = build_client()
    session = StubSession(session_id="sess_snap", session_label=None)
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_snap/dom-snapshot",
        json={"scope_selector": "body", "include_visible_text": True, "include_interactables": True, "max_nodes": 400},
    )

    assert response.status_code == 200
    payload = response.json()
    assert payload["ok"] is True
    assert payload["snapshot"]["truncated"] is True
    assert payload["snapshot"]["snapshot_id"] == "dom_test0001"
    assert len(payload["snapshot"]["nodes"]) == 1


def test_dom_snapshot_layout_fields_pass_through_api(monkeypatch) -> None:
    client = build_client()
    session = StubSession(session_id="sess_layout", session_label=None)
    received = {}

    async def dom_snapshot_with_layout(request):
        received["include_layout"] = request.include_layout
        return {
            "snapshot_id": "dom_test0002",
            "url": "https://example.com",
            "title": "Example",
            "nodes": [{
                "node_id": "n1", "role": "button", "text": "Go", "selector_hint": "button",
                "visible": True, "enabled": True,
                "rect": {"x": 16.0, "y": 120.5, "width": 88.25, "height": 32.0},
            }],
            "truncated": False,
            "viewport_physical_offset_x": 0,
            "viewport_physical_offset_y": 80,
            "viewport": {"width": 1280, "height": 720, "scroll_x": 0, "scroll_y": 240, "device_pixel_ratio": 1.25},
        }

    session.dom_snapshot = dom_snapshot_with_layout
    monkeypatch.setattr(client.module.manager, "get_session", lambda session_id: session)

    response = client.post(
        "/v1/sessions/sess_layout/dom-snapshot",
        json={"scope_selector": "body", "include_visible_text": True, "include_interactables": True, "max_nodes": 400, "include_layout": True},
    )

    assert response.status_code == 200
    snapshot = response.json()["snapshot"]
    assert received["include_layout"] is True
    assert snapshot["nodes"][0]["rect"] == {"x": 16.0, "y": 120.5, "width": 88.25, "height": 32.0}
    assert snapshot["viewport"]["scroll_y"] == 240
    assert snapshot["viewport"]["device_pixel_ratio"] == 1.25


def test_dom_snapshot_without_layout_returns_no_layout_fields() -> None:
    client = build_client()
    session = StubSession(session_id="sess_snap", session_label=None)
    client.module.manager.get_session = lambda session_id: session

    response = client.post(
        "/v1/sessions/sess_snap/dom-snapshot",
        json={"scope_selector": "body", "include_visible_text": True, "include_interactables": True, "max_nodes": 400},
    )

    snapshot = response.json()["snapshot"]
    assert snapshot["nodes"][0]["rect"] is None
    assert snapshot["viewport"] is None


def _session_with_page_events(session_id: str):
    from computer_controller.modules.dbc.page_events import PageEventLog

    log = PageEventLog()
    log.record("Runtime.consoleAPICalled", {"type": "error", "args": [{"type": "string", "value": "boom"}], "timestamp": 1.0}, "tab-1")
    log.record("Network.requestWillBeSent", {"requestId": "r1", "request": {"url": "https://api.test/items", "method": "GET"}}, "tab-1")
    log.record("Network.responseReceived", {"requestId": "r1", "type": "Fetch", "response": {"url": "https://api.test/items", "status": 500}}, "tab-1")
    session = StubSession(session_id=session_id, session_label=None)
    session.page_events = type("Listener", (), {"log": log, "listening": True})()
    return session


def test_console_endpoint_returns_recorded_entries() -> None:
    client = build_client()
    session = _session_with_page_events("sess_events")
    client.module.manager.get_session = lambda session_id: session

    payload = client.get("/v1/sessions/sess_events/console?since=0").json()

    assert payload["ok"] is True
    assert payload["listening"] is True
    assert payload["entries"][0]["text"] == "boom"
    assert payload["entries"][0]["level"] == "error"
    assert payload["next_since"] == 1


def test_network_endpoint_returns_failed_requests_after_the_cursor() -> None:
    client = build_client()
    session = _session_with_page_events("sess_events")
    client.module.manager.get_session = lambda session_id: session

    payload = client.get("/v1/sessions/sess_events/network?since=1").json()

    assert payload["ok"] is True
    assert payload["entries"][0]["status"] == 500
    assert payload["entries"][0]["method"] == "GET"
    assert payload["next_since"] == 2


def test_console_endpoint_without_listener_answers_browser_not_available() -> None:
    client = build_client()
    session = StubSession(session_id="sess_plain", session_label=None)
    client.module.manager.get_session = lambda session_id: session

    payload = client.get("/v1/sessions/sess_plain/console").json()

    assert payload["ok"] is False
    assert payload["error"]["code"] == "BROWSER_NOT_AVAILABLE"
