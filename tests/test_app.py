from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from computer_controller.app import ModuleStartError, create_app
from computer_controller.settings import ControllerSettings

from .conftest import build_settings
from .fake_module import FakeModule


def test_modules_start_in_registry_order_and_stop_in_reverse(tmp_path):
    events: list[str] = []
    modules = [FakeModule("dc", events), FakeModule("dbc", events), FakeModule("uiac", events)]
    app = create_app(build_settings(tmp_path), modules)

    with TestClient(app):
        assert events == ["start:dc", "start:dbc", "start:uiac"]

    assert events == ["start:dc", "start:dbc", "start:uiac", "stop:uiac", "stop:dbc", "stop:dc"]


def test_failing_start_names_module_and_stops_started_modules(tmp_path):
    events: list[str] = []
    modules = [FakeModule("dc", events), FakeModule("dbc", events, fail_on_start=True), FakeModule("uiac", events)]
    app = create_app(build_settings(tmp_path), modules)

    with pytest.raises(ModuleStartError, match="'dbc'"):
        with TestClient(app):
            pass

    assert events == ["start:dc", "start:dbc", "stop:dc"]
    assert app.state.module_states["dbc"] == "failed"
    assert app.state.module_states["uiac"] == "not_started"


def test_routes_are_served_under_module_prefix(tmp_path):
    app = create_app(build_settings(tmp_path), [FakeModule("uiac", [])])

    with TestClient(app) as client:
        prefixed_reply = client.get("/uiac/health")
        unprefixed_reply = client.get("/log")

    assert prefixed_reply.json() == {"status": "ok", "service": "fake-uiac"}
    assert unprefixed_reply.status_code == 404


def test_root_health_lists_module_states(tmp_path):
    app = create_app(build_settings(tmp_path), [FakeModule("dc", []), FakeModule("cc", [])])

    with TestClient(app) as client:
        reply = client.get("/health")

    assert reply.json() == {
        "status": "ok",
        "service": "computer-controller",
        "modules": {"dc": "started", "cc": "started"},
    }
    assert app.state.module_states == {"dc": "stopped", "cc": "stopped"}


def test_module_log_lines_go_to_module_file_and_prefixed_console(tmp_path, capsys):
    app = create_app(build_settings(tmp_path), [FakeModule("vc", [])])

    with TestClient(app) as client:
        client.get("/vc/log")

    module_log = (tmp_path / "vc.log").read_text(encoding="utf-8")
    app_log = (tmp_path / "computer-controller.log").read_text(encoding="utf-8")
    console = capsys.readouterr().err
    assert "hello from vc" in module_log
    assert "hello from vc" not in app_log
    assert "Module vc started" in app_log
    assert any(line.startswith("[VC] ") and "hello from vc" in line for line in console.splitlines())
    assert any(line.startswith("[CCTRL] ") and "Module vc started" in line for line in console.splitlines())


def test_auth_is_enforced_only_on_modules_that_declare_it(tmp_path):
    modules = [FakeModule("vc", []), FakeModule("dbc", [], requires_auth=True)]
    app = create_app(build_settings(tmp_path, bearer_token="secret"), modules)

    with TestClient(app) as client:
        missing_token_reply = client.get("/dbc/items/1")
        valid_token_reply = client.get("/dbc/items/1", headers={"Authorization": "Bearer secret"})
        open_module_reply = client.get("/vc/items/1")

    assert missing_token_reply.status_code == 401
    assert valid_token_reply.status_code == 200
    assert open_module_reply.status_code == 200


def test_module_health_answers_without_a_token_when_auth_is_on(tmp_path):
    modules = [FakeModule("dbc", [], requires_auth=True)]
    app = create_app(build_settings(tmp_path, bearer_token="secret"), modules)

    with TestClient(app) as client:
        reply = client.get("/dbc/health")

    assert reply.status_code == 200
    assert reply.json() == {"status": "ok", "service": "fake-dbc"}


def test_auth_is_off_when_no_token_is_configured(tmp_path):
    app = create_app(build_settings(tmp_path), [FakeModule("dbc", [], requires_auth=True)])

    with TestClient(app) as client:
        reply = client.get("/dbc/health")

    assert reply.status_code == 200


def test_auth_mode_defaults_to_bearer_only_when_token_is_set(monkeypatch):
    monkeypatch.delenv("COMPUTER_CONTROLLER_TOKEN", raising=False)
    settings_without_token = ControllerSettings.from_env()
    monkeypatch.setenv("COMPUTER_CONTROLLER_TOKEN", "secret")
    settings_with_token = ControllerSettings.from_env()

    assert settings_without_token.auth_mode == "disabled"
    assert settings_with_token.auth_mode == "bearer"
    assert settings_with_token.port == 8890


def test_auth_follows_the_token_alone(monkeypatch):
    monkeypatch.delenv("COMPUTER_CONTROLLER_TOKEN", raising=False)
    monkeypatch.setenv("COMPUTER_CONTROLLER_AUTH_MODE", "bearer")

    settings = ControllerSettings.from_env()

    assert settings.auth_mode == "disabled"


def test_app_has_no_shutdown_route(tmp_path):
    app = create_app(build_settings(tmp_path), [])

    with TestClient(app) as client:
        reply = client.post("/shutdown")

    assert reply.status_code == 404
