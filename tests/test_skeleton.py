from __future__ import annotations

import pytest
from fastapi.testclient import TestClient

from computer_controller import __main__ as entry_point
from computer_controller.app import create_app
from computer_controller import settings as settings_module
from computer_controller.registry import registered_modules
from computer_controller.settings import DEFAULT_PORT, read_configured_port

from .conftest import build_settings
from .fake_module import FakeModule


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

    assert names == ["vc", "dc", "uiac", "dbc", "cc"]


def test_bearer_mode_without_token_refuses_module_requests(tmp_path):
    settings = build_settings(tmp_path).__class__(
        host="127.0.0.1", port=8890, auth_mode="bearer", bearer_token=None, log_dir=tmp_path
    )
    app = create_app(settings, [FakeModule("dbc", [], requires_auth=True)])

    with TestClient(app) as client:
        reply = client.get("/dbc/items/1")

    assert reply.status_code == 500


def test_non_local_bind_is_refused(monkeypatch):
    monkeypatch.setenv("COMPUTER_CONTROLLER_HOST", "0.0.0.0")

    with pytest.raises(ValueError, match="0.0.0.0"):
        entry_point.main()


def test_main_runs_server_on_port_from_config_file_ignoring_port_variable(monkeypatch, tmp_path):
    started: list[tuple[str, int]] = []

    def record_run(server) -> None:
        started.append((server.config.host, server.config.port))

    config_file = tmp_path / "computer-controller.json"
    config_file.write_text('{"port": 8911}', encoding="utf-8")
    monkeypatch.setattr(settings_module, "CONFIG_FILE", config_file)
    monkeypatch.setenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1")
    monkeypatch.setenv("COMPUTER_CONTROLLER_PORT", "8899")
    monkeypatch.setenv("COMPUTER_CONTROLLER_LOG_DIR", str(tmp_path))
    monkeypatch.setattr(entry_point.uvicorn.Server, "run", record_run)

    entry_point.main()

    assert started == [("127.0.0.1", 8911)]


def test_repo_config_file_sets_the_default_port():
    port = read_configured_port(settings_module.CONFIG_FILE)

    assert port == DEFAULT_PORT == 8890


def test_port_is_default_when_config_file_is_missing(tmp_path):
    port = read_configured_port(tmp_path / "absent.json")

    assert port == 8890


def test_port_is_default_when_config_file_has_no_port(tmp_path):
    config_file = tmp_path / "computer-controller.json"
    config_file.write_text("{}", encoding="utf-8")

    port = read_configured_port(config_file)

    assert port == 8890


@pytest.mark.parametrize("content", ['{"port": "8890"}', '{"port": 0}', '{"port": 70000}', '{"port": true}', "not json"])
def test_bad_port_in_config_file_fails_naming_the_file(tmp_path, content):
    config_file = tmp_path / "computer-controller.json"
    config_file.write_text(content, encoding="utf-8")

    with pytest.raises(ValueError, match="computer-controller.json"):
        read_configured_port(config_file)


def test_bad_port_stops_the_app_at_startup(monkeypatch, tmp_path):
    config_file = tmp_path / "computer-controller.json"
    config_file.write_text('{"port": "abc"}', encoding="utf-8")
    monkeypatch.setattr(settings_module, "CONFIG_FILE", config_file)

    with pytest.raises(ValueError, match="computer-controller.json"):
        entry_point.main()
