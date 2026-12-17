from __future__ import annotations

import asyncio
import tempfile
from pathlib import Path
from typing import Any

import pytest

from computer_controller.api.dbc import DbcModule, ModuleNotStartedError, build_browser_settings
from computer_controller.modules.dbc.backends import BACKENDS, CHROMIUM_EDGE, get_browser_backend

from .conftest import FAKE_BROWSER_EXECUTABLE, TestClient, build_dbc_settings, create_app


class RecordingManager:
    def __init__(self, settings: Any) -> None:
        self.settings = settings
        self.shut_down = False

    async def shutdown(self) -> None:
        self.shut_down = True


def test_stop_shuts_down_the_browser_sessions_start_created() -> None:
    managers: list[RecordingManager] = []

    def create_manager(settings: Any) -> RecordingManager:
        manager = RecordingManager(settings)
        managers.append(manager)
        return manager

    module = DbcModule(create_manager=create_manager)
    with TestClient(create_app(module)):
        pass

    assert managers[0].shut_down is True


def test_stop_without_start_does_nothing() -> None:
    module = DbcModule()

    asyncio.run(module.stop())

    with pytest.raises(ModuleNotStartedError):
        module.calls
    with pytest.raises(ModuleNotStartedError):
        module.browser_settings


def test_start_reads_the_dbc_environment_once_into_browser_settings(tmp_path: Path) -> None:
    environment = {
        "DBC_DEFAULT_BROWSER_BACKEND": "Chrome",
        "DBC_BROWSER_EXECUTABLE": FAKE_BROWSER_EXECUTABLE,
        "DBC_ATTACH_MODE_DEFAULT": "ISOLATED",
        "DBC_ARTIFACT_DIR": str(tmp_path / "a"),
        "DBC_USER_DATA_ROOT": str(tmp_path / "p"),
        "DBC_CHROME_ATTACH_PROFILE_DIR": str(tmp_path / "c"),
    }
    reads: list[str] = []

    def read_environment(prefix: str) -> dict[str, str]:
        reads.append(prefix)
        return environment if prefix == "DBC_" else {}

    module = DbcModule(read_environment=read_environment)
    settings = build_dbc_settings()
    asyncio.run(module.start(settings))

    browser_settings = module.browser_settings
    assert reads == ["DBC_", "LOCALAPPDATA"]
    assert browser_settings.default_browser_backend == "chrome"
    assert browser_settings.attach_mode_default == "isolated"
    assert browser_settings.browser_executable == FAKE_BROWSER_EXECUTABLE
    assert browser_settings.artifact_dir == tmp_path / "a"
    assert (tmp_path / "c").is_dir()
    asyncio.run(module.stop())


def test_browser_settings_default_to_the_apps_own_folders(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(tempfile, "gettempdir", lambda: str(tmp_path))
    monkeypatch.setattr(type(CHROMIUM_EDGE), "detect_executable", lambda self: "edge.exe")

    browser_settings = build_browser_settings(build_dbc_settings(), {}, str(tmp_path / "local"))

    assert browser_settings.default_browser_backend == "edge"
    assert browser_settings.attach_mode_default == "attach"
    assert browser_settings.browser_executable == "edge.exe"
    assert browser_settings.artifact_dir == tmp_path / "computer-controller" / "dbc" / "artifacts"
    assert browser_settings.user_data_root == tmp_path / "computer-controller" / "dbc" / "profiles"
    expected_profile = tmp_path / "local" / "computer-controller" / "dbc" / "chrome-attachable-profile"
    assert browser_settings.chrome_attach_profile_dir == expected_profile


def test_started_dbc_attaches_on_the_apps_own_debug_ports_and_stop_restores_the_core(tmp_path: Path) -> None:
    original_edge = BACKENDS["edge"]
    original_chrome = BACKENDS["chrome"]
    environment = {"DBC_BROWSER_EXECUTABLE": FAKE_BROWSER_EXECUTABLE, "DBC_ARTIFACT_DIR": str(tmp_path / "a"),
                   "DBC_USER_DATA_ROOT": str(tmp_path / "p"), "DBC_CHROME_ATTACH_PROFILE_DIR": str(tmp_path / "c")}
    module = DbcModule(read_environment=lambda prefix: environment if prefix == "DBC_" else {},
                       create_manager=RecordingManager)

    asyncio.run(module.start(build_dbc_settings()))
    started_edge = get_browser_backend("edge")
    started_chrome = get_browser_backend("chrome")
    asyncio.run(module.stop())

    assert (started_edge.default_debug_port, started_chrome.default_debug_port) == (9335, 9336)
    assert started_edge.process_image == original_edge.process_image
    assert BACKENDS["edge"] is original_edge
    assert BACKENDS["chrome"] is original_chrome
    assert (original_edge.default_debug_port, original_chrome.default_debug_port) == (9334, 9333)


def test_a_failed_start_leaves_the_core_debug_ports_unchanged(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    original_edge = BACKENDS["edge"]

    def refuse(settings: Any) -> RecordingManager:
        raise RuntimeError("no manager")

    module = DbcModule(read_environment=lambda prefix: {"DBC_BROWSER_EXECUTABLE": FAKE_BROWSER_EXECUTABLE,
                                                        "DBC_ARTIFACT_DIR": str(tmp_path / "a"),
                                                        "DBC_USER_DATA_ROOT": str(tmp_path / "p"),
                                                        "DBC_CHROME_ATTACH_PROFILE_DIR": str(tmp_path / "c")}
                       if prefix == "DBC_" else {}, create_manager=refuse)

    with pytest.raises(RuntimeError):
        asyncio.run(module.start(build_dbc_settings()))
    asyncio.run(module.stop())

    assert BACKENDS["edge"] is original_edge


def test_start_fails_loudly_when_no_browser_is_installed(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def detect_nothing(self: Any) -> str:
        raise FileNotFoundError("Unable to locate a supported edge executable.")

    monkeypatch.setattr(type(CHROMIUM_EDGE), "detect_executable", detect_nothing)
    module = DbcModule(read_environment=lambda prefix: {"DBC_ARTIFACT_DIR": str(tmp_path / "a")} if prefix == "DBC_" else {})

    with pytest.raises(FileNotFoundError):
        asyncio.run(module.start(build_dbc_settings()))


def test_validation_failure_of_a_non_json_body_is_logged_and_answers_422(client: TestClient, caplog: pytest.LogCaptureFixture) -> None:
    response = client.post("/v1/sessions/sess_alpha/click", content=b"not json", headers={"content-type": "application/json"})

    assert response.status_code == 422
    assert any("dbc_request_validation_failed" in record.message for record in caplog.records)


def test_manager_before_start_refuses() -> None:
    module = DbcModule()

    with pytest.raises(ModuleNotStartedError):
        module.manager
