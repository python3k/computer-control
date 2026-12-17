from __future__ import annotations

import pytest

from computer_controller.api.uiac import UiacModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.uiac import uia

from .conftest import TestClient, build_uiac_settings, create_app

POST_PATHS = [
    "/windows",
    "/tree",
    "/find",
    "/get",
    "/invoke",
    "/toggle",
    "/set-value",
    "/select",
    "/expand",
    "/collapse",
    "/scroll-into-view",
    "/pattern",
    "/monitors",
    "/window/at",
    "/window/place",
    "/window/move",
    "/window/resize",
    "/window/set-state",
    "/window/snap",
    "/window/activate",
    "/window/capture",
    "/focus",
    "/text",
    "/wait-change",
    "/wait",
]
TOKEN = "secret-token"


def test_module_identity_matches_the_registry_contract() -> None:
    module = UiacModule()

    assert (module.name, module.label, module.prefix) == ("uiac", "UIAC", "/uiac")


def test_health_names_the_uia_controller_under_uiac(client: TestClient) -> None:
    reply = client.get("/health")

    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "service": "uia-controller"}


def test_health_answers_without_a_token_in_bearer_mode() -> None:
    with TestClient(create_app(bearer_token=TOKEN)) as client:
        reply = client.get("/health")

    assert reply.status_code == 200
    assert reply.json() == {"ok": True, "service": "uia-controller"}


@pytest.mark.parametrize("path", POST_PATHS)
def test_routes_take_only_post(client: TestClient, path: str) -> None:
    reply = client.get(path)

    assert reply.status_code == 405


@pytest.mark.parametrize("path", POST_PATHS)
def test_routes_are_not_served_without_the_prefix(path: str) -> None:
    with TestClient(create_app(), base_url="http://testserver") as client:
        reply = client.post(path, json={})

    assert reply.status_code == 404


@pytest.mark.parametrize("path", POST_PATHS)
def test_bearer_mode_rejects_a_missing_token_on_every_route(path: str) -> None:
    with TestClient(create_app(bearer_token=TOKEN)) as client:
        reply = client.post(path, json={})

    assert reply.status_code == 401
    assert reply.json() == {"detail": "Unauthorized"}


def test_bearer_mode_rejects_a_wrong_token() -> None:
    with TestClient(create_app(bearer_token=TOKEN)) as client:
        reply = client.post("/windows", json={}, headers={"Authorization": "Bearer wrong"})

    assert reply.status_code == 401


def test_bearer_mode_accepts_the_matching_token() -> None:
    with TestClient(create_app(bearer_token=TOKEN)) as client:
        reply = client.post("/monitors", json={}, headers={"Authorization": f"Bearer {TOKEN}"})

    assert reply.status_code == 200
    assert reply.json()["ok"] is True


def test_bearer_mode_without_a_token_configured_is_a_server_error() -> None:
    settings = build_uiac_settings()
    misconfigured = type(settings)(
        host=settings.host, port=settings.port, auth_mode="bearer", bearer_token=None, log_dir=settings.log_dir
    )
    with TestClient(create_controller_app(misconfigured, [UiacModule()])) as client:
        reply = client.post("/windows", json={})

    assert reply.status_code == 500
    assert reply.json() == {"detail": "Bearer auth mode requires COMPUTER_CONTROLLER_TOKEN."}


def test_validation_error_is_a_bad_selector_envelope_with_422(client: TestClient) -> None:
    reply = client.post("/find", json={"selector": {"name": "x", "nonsense_field": 1}})

    assert reply.status_code == 422
    body = reply.json()
    assert body["ok"] is False
    assert set(body["error"]) == {"code", "message", "retryable", "details"}
    assert body["error"]["code"] == "BAD_SELECTOR"
    assert body["error"]["message"] == "Request body failed validation."
    assert body["error"]["retryable"] is False
    assert set(body["error"]["details"]["errors"][0]) == {"loc", "msg", "type"}


def test_controller_error_is_an_envelope_with_200(client: TestClient) -> None:
    reply = client.post("/get", json={"selector": {"scope": {"hwnd": 1}}, "timeout_ms": 0})

    assert reply.status_code == 200
    body = reply.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "WINDOW_NOT_FOUND"
    assert body["error"]["retryable"] is True


def test_unexpected_error_is_a_controller_internal_error_with_200(monkeypatch: pytest.MonkeyPatch) -> None:
    def fail_listing(title: str | None, process: str | None) -> list[dict]:
        raise RuntimeError("listing broke")

    monkeypatch.setattr(uia, "list_windows", fail_listing)
    with TestClient(create_app(), raise_server_exceptions=False) as client:
        reply = client.post("/windows", json={})

    assert reply.status_code == 200
    assert reply.json() == {
        "ok": False,
        "error": {
            "code": "CONTROLLER_INTERNAL_ERROR",
            "message": "listing broke",
            "retryable": True,
            "details": {"exception_type": "RuntimeError"},
        },
    }


def test_windows_accepts_no_body(client: TestClient) -> None:
    reply = client.post("/windows")

    assert reply.status_code == 200
    assert reply.json()["ok"] is True


def test_monitors_reply_lists_numbered_monitors(client: TestClient) -> None:
    body = client.post("/monitors", json={}).json()

    assert body["ok"] is True
    assert [monitor["index"] for monitor in body["monitors"]] == list(range(1, len(body["monitors"]) + 1))
