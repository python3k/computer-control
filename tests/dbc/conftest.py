from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as StarletteTestClient

from computer_controller.api.dbc import DbcModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.dbc import backends, browser
from computer_controller.settings import ControllerSettings

DBC_ENVIRONMENT_NAMES = (
    "DBC_DEFAULT_BROWSER_BACKEND",
    "DBC_DEFAULT_BROWSER_TYPE",
    "DBC_BROWSER_EXECUTABLE",
    "DBC_ARTIFACT_DIR",
    "DBC_USER_DATA_ROOT",
    "DBC_CHROME_ATTACH_PROFILE_DIR",
    "DBC_ATTACH_MODE_DEFAULT",
)
FAKE_BROWSER_EXECUTABLE = r"C:\no-such-folder\msedge.exe"


class BrowserProcessBlocked(RuntimeError):
    pass


def refuse(name: str) -> Any:
    def refusing(*args: Any, **kwargs: Any) -> None:
        raise BrowserProcessBlocked(f"test tried to start or kill a browser process through {name}")

    return refusing


def blocking_subprocess(real_subprocess: Any) -> SimpleNamespace:
    return SimpleNamespace(
        Popen=refuse("subprocess.Popen"),
        run=refuse("subprocess.run"),
        DEVNULL=real_subprocess.DEVNULL,
        CREATE_NO_WINDOW=getattr(real_subprocess, "CREATE_NO_WINDOW", 0),
    )


@pytest.fixture(autouse=True)
def block_browser_processes(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("e2e") is not None:
        return
    monkeypatch.setattr(browser, "subprocess", blocking_subprocess(browser.subprocess))
    monkeypatch.setattr(backends, "subprocess", blocking_subprocess(backends.subprocess))


@pytest.fixture(autouse=True)
def isolated_dbc_environment() -> Iterator[None]:
    saved = {name: os.environ.get(name) for name in DBC_ENVIRONMENT_NAMES}
    for name in DBC_ENVIRONMENT_NAMES:
        os.environ.pop(name, None)
    state_dir = Path(tempfile.mkdtemp(prefix="dbc-test-state-"))
    os.environ["DBC_BROWSER_EXECUTABLE"] = FAKE_BROWSER_EXECUTABLE
    os.environ["DBC_ARTIFACT_DIR"] = str(state_dir / "artifacts")
    os.environ["DBC_USER_DATA_ROOT"] = str(state_dir / "profiles")
    os.environ["DBC_CHROME_ATTACH_PROFILE_DIR"] = str(state_dir / "chrome-attachable-profile")
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def build_dbc_settings(bearer_token: str | None = None) -> ControllerSettings:
    log_dir = Path(tempfile.mkdtemp(prefix="dbc-test-logs-"))
    auth_mode = "bearer" if bearer_token else "disabled"
    return ControllerSettings(host="127.0.0.1", port=8890, auth_mode=auth_mode, bearer_token=bearer_token, log_dir=log_dir)


def create_app(module: DbcModule, bearer_token: str | None = None) -> FastAPI:
    settings = build_dbc_settings(bearer_token)
    return create_controller_app(settings, [module])


class TestClient(StarletteTestClient):
    __test__ = False

    def __init__(self, app: FastAPI, **kwargs: Any) -> None:
        kwargs.setdefault("base_url", "http://testserver/dbc")
        super().__init__(app, **kwargs)


@pytest.fixture
def module() -> DbcModule:
    return DbcModule()


@pytest.fixture
def client(module: DbcModule) -> Iterator[TestClient]:
    with TestClient(create_app(module)) as test_client:
        yield test_client
