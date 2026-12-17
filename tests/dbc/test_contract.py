from __future__ import annotations

from typing import Any

import pytest

from computer_controller.api.dbc import DbcModule
from computer_controller.modules.dbc.browser import INVALID_URL_MESSAGE
from computer_controller.modules.dbc.errors import ControllerError
from computer_controller.modules.dbc.models import TabInfo

from .conftest import TestClient, create_app
from .stubs import StubSession

TOKEN = "secret-token"
SESSION = "sess_alpha"
CLICK_BODY = {"target": {"strategy": "text", "value": "Go"}}
ACTION_ROUTES = [
    ("open_url", {"url": "https://example.com"}),
    ("click", CLICK_BODY),
    ("type", {"target": {"strategy": "selector", "value": "#q"}, "text": "hi", "clear_first": True, "submit": False}),
    ("press_key", {"key": "Enter"}),
    ("scroll", {"target": {"strategy": "document"}, "delta_px": 100}),
    ("wait_for", {"condition": {"kind": "url_contains", "value": "x"}}),
    ("switch_tab", {"tab_id": "tab_2"}),
]
PROTECTED_ROUTES = [
    ("POST", "/v1/sessions/ensure", {}),
    ("GET", f"/v1/sessions/{SESSION}", None),
    ("POST", f"/v1/sessions/{SESSION}/activate", None),
    ("GET", f"/v1/sessions/{SESSION}/url", None),
    ("GET", f"/v1/sessions/{SESSION}/title", None),
    ("GET", f"/v1/sessions/{SESSION}/tabs", None),
    ("GET", f"/v1/sessions/{SESSION}/console", None),
    ("GET", f"/v1/sessions/{SESSION}/network", None),
    ("POST", f"/v1/sessions/{SESSION}/dom-snapshot", {}),
    ("POST", f"/v1/sessions/{SESSION}/screenshot", {}),
] + [("POST", f"/v1/sessions/{SESSION}/{action}", body) for action, body in ACTION_ROUTES]


class ContractSession(StubSession):
    async def activate(self) -> tuple[bool, str | None]:
        return True, "tab_1"

    async def list_tabs(self) -> list[TabInfo]:
        return [TabInfo(tab_id="tab_1", title="Stub", url="about:blank", active=True)]

    async def navigate(self, url: str) -> None:
        return None

    async def wait_for(self, condition: Any) -> dict[str, Any]:
        return {"satisfied": True}

    async def switch_tab(self, tab_id: str) -> None:
        return None

    async def screenshot(self, artifact_dir: Any, full_page: bool) -> dict[str, str]:
        return {"screenshot_id": "shot_1", "path": "C:/x.png"}


def use_session(module: DbcModule, session: StubSession, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(module.manager, "get_session", lambda session_id: session)


def test_health_answers_with_the_original_service_name(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "desktop-browser-controller"}


def test_health_answers_without_the_token_when_auth_is_on(module: DbcModule) -> None:
    with TestClient(create_app(module, bearer_token=TOKEN)) as client:
        response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "desktop-browser-controller"}


@pytest.mark.parametrize(("method", "path", "body"), PROTECTED_ROUTES)
def test_every_session_route_refuses_a_request_without_the_token(module: DbcModule, method: str, path: str, body: Any) -> None:
    with TestClient(create_app(module, bearer_token=TOKEN)) as client:
        response = client.request(method, path, json=body)

    assert response.status_code == 401
    assert response.json() == {"detail": "Unauthorized"}


def test_session_route_accepts_the_right_token(module: DbcModule) -> None:
    with TestClient(create_app(module, bearer_token=TOKEN)) as client:
        response = client.get(f"/v1/sessions/{SESSION}", headers={"Authorization": f"Bearer {TOKEN}"})

    assert response.status_code == 200
    assert response.json()["error"]["code"] == "SESSION_NOT_FOUND"


def test_unknown_session_answers_session_not_found_with_status_200(client: TestClient) -> None:
    response = client.get(f"/v1/sessions/{SESSION}")

    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "error": {"code": "SESSION_NOT_FOUND", "message": "Requested session was not found.", "retryable": False, "details": None},
    }


def test_label_like_session_id_answers_invalid_request(client: TestClient) -> None:
    response = client.get("/v1/sessions/interactive%20chat/url")

    assert response.json() == {
        "ok": False,
        "error": {
            "code": "INVALID_REQUEST",
            "message": "session_id must be an opaque URL-safe identifier suitable for path transport.",
            "retryable": False,
            "details": {"session_id": "interactive chat"},
        },
    }


def test_headless_ensure_answers_invalid_request_before_browser_work(client: TestClient) -> None:
    response = client.post("/v1/sessions/ensure", json={"headless": True})

    assert response.status_code == 200
    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_ensure_answers_the_session_info(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    async def ensure(request: Any) -> StubSession:
        return StubSession(session_id=SESSION, session_label=request.session_label)

    monkeypatch.setattr(module.manager, "ensure_session", ensure)

    response = client.post("/v1/sessions/ensure", json={"session_label": "chat"})

    assert response.json() == {
        "ok": True,
        "session": {
            "session_id": SESSION,
            "session_label": "chat",
            "browser_type": "edge",
            "attached": True,
            "active_tab_id": "tab_1",
            "created_at": None,
            "tab_count": 1,
        },
    }


def test_unexpected_failure_answers_controller_internal_error(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    async def explode(request: Any) -> None:
        raise ValueError("boom")

    monkeypatch.setattr(module.manager, "ensure_session", explode)

    response = client.post("/v1/sessions/ensure", json={})

    assert response.status_code == 200
    assert response.json() == {
        "ok": False,
        "error": {"code": "CONTROLLER_INTERNAL_ERROR", "message": "boom", "retryable": True, "details": {"exception_type": "ValueError"}},
    }


def test_malformed_body_answers_422_with_fastapi_detail(client: TestClient) -> None:
    response = client.post("/v1/sessions/ensure", json={"session_id": "has space"})

    assert response.status_code == 422
    assert list(response.json()) == ["detail"]
    assert response.json()["detail"][0]["loc"] == ["body", "session_id"]


def test_read_routes_answer_their_reply_shapes(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    use_session(module, ContractSession(session_id=SESSION, session_label=None), monkeypatch)

    url = client.get(f"/v1/sessions/{SESSION}/url").json()
    title = client.get(f"/v1/sessions/{SESSION}/title").json()
    tabs = client.get(f"/v1/sessions/{SESSION}/tabs").json()
    activated = client.post(f"/v1/sessions/{SESSION}/activate").json()
    session = client.get(f"/v1/sessions/{SESSION}").json()

    assert url == {"ok": True, "session_id": SESSION, "url": "about:blank", "active_tab_id": "tab_1"}
    assert title == {"ok": True, "session_id": SESSION, "title": "Stub", "active_tab_id": "tab_1"}
    assert tabs == {"ok": True, "tabs": [{"tab_id": "tab_1", "title": "Stub", "url": "about:blank", "active": True}]}
    assert activated == {"ok": True, "session_id": SESSION, "activated": True, "active_tab_id": "tab_1"}
    assert session["session"]["session_id"] == SESSION


def test_screenshot_and_dom_snapshot_answer_their_reply_shapes(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    use_session(module, ContractSession(session_id=SESSION, session_label=None), monkeypatch)

    shot = client.post(f"/v1/sessions/{SESSION}/screenshot", json={"full_page": False, "format": "png"}).json()
    snapshot = client.post(
        f"/v1/sessions/{SESSION}/dom-snapshot",
        json={"scope_selector": "body", "include_visible_text": True, "include_interactables": True, "max_nodes": 10},
    ).json()

    assert shot["ok"] is True
    assert shot["artifact"] == {"screenshot_id": "shot_1", "path": "C:/x.png"}
    assert snapshot["ok"] is True
    assert snapshot["snapshot"]["snapshot_id"] == "dom_test0001"


@pytest.mark.parametrize(("action", "body"), ACTION_ROUTES)
def test_every_action_answers_the_success_envelope(
    client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch, action: str, body: dict[str, Any]
) -> None:
    use_session(module, ContractSession(session_id=SESSION, session_label=None), monkeypatch)

    payload = client.post(f"/v1/sessions/{SESSION}/{action}", json=body).json()

    assert set(payload) == {"ok", "session_id", "action", "result", "browser_state", "evidence", "timing"}
    assert payload["ok"] is True
    assert payload["action"] == action
    assert payload["browser_state"] == {"url": "about:blank", "title": "Stub", "active_tab_id": "tab_1"}
    assert set(payload["timing"]) == {"started_at", "completed_at", "duration_ms"}


def test_action_on_unknown_session_answers_the_failure_envelope(client: TestClient) -> None:
    payload = client.post(f"/v1/sessions/{SESSION}/click", json=CLICK_BODY).json()

    assert set(payload) == {"ok", "session_id", "action", "error", "browser_state", "timing"}
    assert payload["ok"] is False
    assert payload["action"] == "click"
    assert payload["error"] == {"code": "SESSION_NOT_FOUND", "message": "Requested session was not found.", "retryable": False, "details": None}
    assert payload["browser_state"] == {"url": None, "title": None, "active_tab_id": None}


def test_open_url_with_an_invalid_url_carries_the_next_action(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    class InvalidUrlSession(ContractSession):
        async def navigate(self, url: str) -> None:
            raise ControllerError("INVALID_REQUEST", INVALID_URL_MESSAGE)

    use_session(module, InvalidUrlSession(session_id=SESSION, session_label=None), monkeypatch)

    payload = client.post(f"/v1/sessions/{SESSION}/open_url", json={"url": "example"}).json()

    assert payload["error"]["next_action"] == "Retry with a fully qualified URL including https:// scheme"
    assert payload["browser_state"]["url"] == "about:blank"


def test_action_with_an_unexpected_failure_answers_internal_error(client: TestClient, module: DbcModule, monkeypatch: pytest.MonkeyPatch) -> None:
    class ExplodingSession(ContractSession):
        async def click(self, target: Any) -> dict[str, Any]:
            raise RuntimeError("kaput")

    use_session(module, ExplodingSession(session_id=SESSION, session_label=None), monkeypatch)

    payload = client.post(f"/v1/sessions/{SESSION}/click", json=CLICK_BODY).json()

    assert payload["error"] == {
        "code": "CONTROLLER_INTERNAL_ERROR",
        "message": "kaput",
        "retryable": True,
        "details": {"exception_type": "RuntimeError"},
    }
    assert payload["browser_state"] == {"url": None, "title": None, "active_tab_id": None}
