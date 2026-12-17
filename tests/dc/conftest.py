from __future__ import annotations

import os
import tempfile
import uuid
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient as StarletteTestClient

from computer_controller.api.dc import DcModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.dc.executor import DesktopExecutor
from computer_controller.settings import ControllerSettings

REAL_INPUT_CALLS = frozenset({"SendInput", "SetCursorPos", "keybd_event", "mouse_event", "SetForegroundWindow"})
DC_ENVIRONMENT_NAMES = (
    "DESKTOP_CONTROLLER_SQLITE_PATH",
    "DESKTOP_CONTROLLER_APPROVAL_DISABLE",
    "DESKTOP_CONTROLLER_APPROVAL_MODE",
    "DESKTOP_CONTROLLER_AUTH_MODE",
    "DESKTOP_CONTROLLER_BEARER_TOKEN",
    "DESKTOP_CONTROLLER_DISABLE_TAKEOVER_CHECK",
    "DESKTOP_CONTROLLER_DRY_RUN",
    "DESKTOP_CONTROLLER_ACTION_IDEMPOTENCY_TTL_SECONDS",
    "SNAPSHOTTER_DRAW_CURSOR",
    "SNAPSHOTTER_STORAGE_DIR",
)


class RealInputBlocked(RuntimeError):
    pass


class InputBlockingUser32:
    def __init__(self, user32: Any) -> None:
        self._user32 = user32

    def __getattr__(self, name: str) -> Any:
        if name in REAL_INPUT_CALLS:
            raise RealInputBlocked(f"test tried real desktop input through user32.{name}")
        return getattr(self._user32, name)


@pytest.fixture(autouse=True)
def block_real_desktop_input(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("e2e") is not None:
        return
    original_init = DesktopExecutor.__init__

    def init_with_blocked_input(self: DesktopExecutor) -> None:
        original_init(self)
        self._user32 = InputBlockingUser32(self._user32)

    monkeypatch.setattr(DesktopExecutor, "__init__", init_with_blocked_input)


@pytest.fixture(autouse=True)
def isolated_dc_environment() -> Iterator[None]:
    saved = {name: os.environ.get(name) for name in DC_ENVIRONMENT_NAMES}
    state_dir = Path(tempfile.mkdtemp(prefix="dc-test-state-"))
    os.environ["DESKTOP_CONTROLLER_SQLITE_PATH"] = str(state_dir / f"state-{uuid.uuid4().hex}.sqlite3")
    os.environ["DESKTOP_CONTROLLER_APPROVAL_DISABLE"] = "1"
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def create_app() -> FastAPI:
    log_dir = Path(tempfile.mkdtemp(prefix="dc-test-logs-"))
    settings = ControllerSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=log_dir)
    return create_controller_app(settings, [DcModule()])


class TestClient(StarletteTestClient):
    __test__ = False

    def __init__(self, app: FastAPI, **kwargs: Any) -> None:
        kwargs.setdefault("base_url", "http://testserver/dc")
        super().__init__(app, **kwargs)
        self.__enter__()
