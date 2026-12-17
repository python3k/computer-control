from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from computer_controller import __main__ as entry_point
from computer_controller.app import create_app
from computer_controller.registry import registered_modules

from .conftest import build_settings
from .fake_module import FakeModule

LOCAL_CLIENT = ("127.0.0.1", 50000)


class StubServer:
    def __init__(self) -> None:
        self.should_exit = False


class FailingStopModule(FakeModule):
    async def stop(self) -> None:
        raise RuntimeError("cannot stop")


def test_module_failing_to_stop_is_logged_and_others_still_stop(tmp_path):
    events: list[str] = []
    app = create_app(build_settings(tmp_path), [FakeModule("dc", events), FailingStopModule("vc", events)])

    with TestClient(app):
        pass

    app_log = (tmp_path / "computer-controller.log").read_text(encoding="utf-8")
    assert "Module vc failed to stop" in app_log
    assert app.state.module_states == {"dc": "stopped", "vc": "started"}


def test_registry_holds_the_ported_modules_in_start_order():
    names = [module.name for module in registered_modules()]

    assert names == ["vc", "dc"]


def test_local_shutdown_asks_attached_server_to_exit(tmp_path):
    app = create_app(build_settings(tmp_path), [])
    server = StubServer()
    app.state.server = server

    with TestClient(app, client=LOCAL_CLIENT) as client:
        reply = client.post("/shutdown")

    assert reply.json() == {"ok": True, "action": "shutdown"}
    assert server.should_exit


def test_local_shutdown_without_attached_server_is_a_conflict(tmp_path):
    app = create_app(build_settings(tmp_path), [])

    with TestClient(app, client=LOCAL_CLIENT) as client:
        reply = client.post("/shutdown")

    assert reply.status_code == 409


def test_bearer_mode_without_token_refuses_module_requests(tmp_path):
    settings = build_settings(tmp_path).__class__(
        host="127.0.0.1", port=8890, auth_mode="bearer", bearer_token=None, log_dir=tmp_path
    )
    app = create_app(settings, [FakeModule("dbc", [], requires_auth=True)])

    with TestClient(app) as client:
        reply = client.get("/dbc/health")

    assert reply.status_code == 500


def test_non_local_bind_is_refused(monkeypatch):
    monkeypatch.setenv("COMPUTER_CONTROLLER_HOST", "0.0.0.0")

    with pytest.raises(ValueError, match="0.0.0.0"):
        entry_point.main()


def test_main_runs_server_on_configured_port(monkeypatch, tmp_path):
    started: list[tuple[str, int]] = []

    def record_run(server) -> None:
        started.append((server.config.host, server.config.port))

    monkeypatch.setenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1")
    monkeypatch.setenv("COMPUTER_CONTROLLER_PORT", "8899")
    monkeypatch.setenv("COMPUTER_CONTROLLER_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(entry_point.uvicorn.Server, "run", record_run)

    entry_point.main()

    assert started == [("127.0.0.1", 8899)]
