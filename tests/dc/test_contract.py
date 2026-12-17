from __future__ import annotations

import os

import pytest

from .conftest import TestClient, create_app

READ_ONLY_PATHS = ["/health", "/capabilities", "/displays", "/env", "/cursor", "/focus"]
ACTION_PATHS = [
    "/cursor/move",
    "/actions/mouse/move",
    "/actions/mouse/drag-path",
    "/actions/keyboard/chord",
    "/actions/keyboard/type",
    "/actions/screenshot",
    "/actions/execute",
]


def use_bearer_auth(token: str | None) -> None:
    os.environ["DESKTOP_CONTROLLER_AUTH_MODE"] = "bearer"
    if token is not None:
        os.environ["DESKTOP_CONTROLLER_BEARER_TOKEN"] = token


def test_health_names_the_desktop_controller_under_dc() -> None:
    client = TestClient(create_app())

    reply = client.get("/health")

    assert reply.status_code == 200
    assert reply.json() == {"status": "ok", "service": "desktop-controller"}


@pytest.mark.parametrize("path", READ_ONLY_PATHS)
def test_read_only_routes_answer_under_dc(path: str) -> None:
    client = TestClient(create_app())

    reply = client.get(path)

    assert reply.status_code == 200


@pytest.mark.parametrize("path", READ_ONLY_PATHS[1:])
def test_read_only_routes_are_not_served_without_the_prefix(path: str) -> None:
    client = TestClient(create_app(), base_url="http://testserver")

    reply = client.get(path)

    assert reply.status_code == 404


@pytest.mark.parametrize("path", ACTION_PATHS)
def test_action_routes_take_only_post(path: str) -> None:
    client = TestClient(create_app())

    reply = client.get(path)

    assert reply.status_code == 405


def test_capabilities_keep_the_original_reply() -> None:
    client = TestClient(create_app())

    body = client.get("/capabilities").json()

    assert body["controllerVersion"] == "0.1.0"
    assert body["protocolVersion"] == "1.0"
    assert body["coordModes"] == ["virtual-desktop"]
    drag_path = body["actions"]["dragPath"]
    assert drag_path["supported"] is True
    assert drag_path["buttons"] == ["left", "right", "middle"]
    assert drag_path["holdButtonOptional"] is True


def test_displays_list_every_screen() -> None:
    client = TestClient(create_app())

    body = client.get("/displays").json()

    assert set(body) == {"count", "primaryScreen", "items"}
    assert body["count"] == len(body["items"])


def test_env_cursor_and_focus_answer_with_a_code() -> None:
    client = TestClient(create_app())

    env_body = client.get("/env").json()
    cursor_body = client.get("/cursor").json()
    focus_body = client.get("/focus").json()

    assert (env_body["status"], env_body["code"]) == ("ok", "OK")
    assert env_body["coordFrameId"].startswith("vdesk-")
    assert (cursor_body["status"], cursor_body["code"]) == ("ok", "OK")
    assert set(cursor_body["cursor"]) == {"x", "y"}
    assert cursor_body["coordFrameType"] == "virtual_desktop_physical_px"
    assert (focus_body["status"], focus_body["code"]) == ("ok", "OK")
    assert isinstance(focus_body["userIdleMs"], int)


def test_invalid_action_answers_200_with_action_invalid_request() -> None:
    client = TestClient(create_app())

    reply = client.post("/actions/execute", json={"actionId": "bad-1", "actionType": "moveMouse"})

    assert reply.status_code == 200
    body = reply.json()
    assert body["actionId"] == "bad-1"
    assert body["status"] == "failed"
    assert body["code"] == "ACTION_INVALID_REQUEST"
    assert body["details"]["message"]


def test_invalid_typed_route_body_answers_200_with_action_invalid_request() -> None:
    client = TestClient(create_app())

    reply = client.post("/actions/keyboard/type", json={})

    assert reply.status_code == 200
    body = reply.json()
    assert body["actionId"] == "invalid-request"
    assert body["code"] == "ACTION_INVALID_REQUEST"
    assert body["details"]["message"] == "request validation failed"
    assert body["details"]["errors"]


def test_bearer_mode_rejects_a_missing_token_with_the_original_body() -> None:
    use_bearer_auth("secret-token")
    client = TestClient(create_app())

    reply = client.get("/capabilities")

    assert reply.status_code == 401
    assert reply.json() == {"status": "failed", "code": "UNAUTHORIZED", "message": "invalid or missing bearer token"}


def test_bearer_mode_accepts_the_matching_token() -> None:
    use_bearer_auth("secret-token")
    client = TestClient(create_app())

    reply = client.get("/capabilities", headers={"Authorization": "Bearer secret-token"})

    assert reply.status_code == 200


def test_bearer_mode_leaves_dc_health_open() -> None:
    use_bearer_auth("secret-token")
    client = TestClient(create_app())

    reply = client.get("/health")

    assert reply.status_code == 200
    assert reply.json()["service"] == "desktop-controller"


def test_bearer_mode_without_a_token_answers_500_missing_bearer_token() -> None:
    use_bearer_auth(None)
    client = TestClient(create_app())

    reply = client.get("/env")

    assert reply.status_code == 500
    assert reply.json() == {"status": "failed", "code": "AUTH_CONFIGURATION_INVALID", "message": "missing bearer token"}


def test_unknown_auth_mode_answers_500_unsupported_auth_mode() -> None:
    os.environ["DESKTOP_CONTROLLER_AUTH_MODE"] = "basic"
    client = TestClient(create_app())

    reply = client.get("/env")

    assert reply.status_code == 500
    assert reply.json() == {"status": "failed", "code": "AUTH_CONFIGURATION_INVALID", "message": "unsupported auth mode"}


def test_dc_auth_does_not_guard_the_root_health() -> None:
    use_bearer_auth("secret-token")
    client = TestClient(create_app(), base_url="http://testserver")

    reply = client.get("/health")

    assert reply.status_code == 200
    assert "modules" in reply.json()


def test_root_health_shows_dc_started() -> None:
    client = TestClient(create_app(), base_url="http://testserver")

    body = client.get("/health").json()

    assert "dc" in body["modules"]
