from __future__ import annotations

import os
import tempfile
from collections.abc import Iterator
from pathlib import Path
from typing import Any

import pytest
import uiautomation as auto
from fastapi import FastAPI
from fastapi.testclient import TestClient as StarletteTestClient

from computer_controller.api.uiac import UiacModule
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.uiac import focus, win32
from computer_controller.settings import ControllerSettings

from .desktop_support import guarded, uiac  # noqa: F401  (fixtures for the e2e tests)

UIAC_ENVIRONMENT_NAMES = ("UIA_DEFAULT_TIMEOUT_MS",)
BLOCKED_USER32_CALLS = frozenset(
    {"SetWindowPos", "SetWindowPlacement", "SetWindowLongPtrW", "SetForegroundWindow", "BringWindowToTop", "ShowWindow", "AttachThreadInput"}
)
BLOCKED_PATTERN_MEMBERS = {
    auto.InvokePattern: ("Invoke",),
    auto.TogglePattern: ("Toggle", "SetToggleState"),
    auto.ValuePattern: ("SetValue",),
    auto.RangeValuePattern: ("SetValue",),
    auto.SelectionItemPattern: ("Select", "AddToSelection", "RemoveFromSelection"),
    auto.ExpandCollapsePattern: ("Expand", "Collapse"),
    auto.ScrollItemPattern: ("ScrollIntoView",),
    auto.ScrollPattern: ("Scroll", "SetScrollPercent"),
    auto.WindowPattern: ("Close", "SetWindowVisualState"),
    auto.Control: ("SetFocus", "Click", "SendKeys", "SetActive", "SetTopmost", "MoveCursorToMyCenter"),
}


class RealDesktopChangeBlocked(RuntimeError):
    pass


def refuse(name: str) -> Any:
    def refusing(*args: Any, **kwargs: Any) -> None:
        raise RealDesktopChangeBlocked(f"test tried to change the real desktop through {name}")

    return refusing


class ChangeBlockingUser32:
    def __init__(self, user32: Any) -> None:
        self._user32 = user32

    def __getattr__(self, name: str) -> Any:
        if name in BLOCKED_USER32_CALLS:
            return refuse(f"user32.{name}")
        return getattr(self._user32, name)


@pytest.fixture(autouse=True)
def block_real_desktop_changes(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    if request.node.get_closest_marker("e2e") is not None:
        return
    monkeypatch.setattr(win32, "_user32", ChangeBlockingUser32(win32._user32))
    monkeypatch.setattr(focus, "_user32", ChangeBlockingUser32(focus._user32))
    for owner, members in BLOCKED_PATTERN_MEMBERS.items():
        for member in members:
            monkeypatch.setattr(owner, member, refuse(f"{owner.__name__}.{member}"), raising=False)


@pytest.fixture(autouse=True)
def isolated_uiac_environment() -> Iterator[None]:
    saved = {name: os.environ.get(name) for name in UIAC_ENVIRONMENT_NAMES}
    os.environ["UIA_DEFAULT_TIMEOUT_MS"] = "0"
    yield
    for name, value in saved.items():
        if value is None:
            os.environ.pop(name, None)
        else:
            os.environ[name] = value


def build_uiac_settings(bearer_token: str | None = None) -> ControllerSettings:
    log_dir = Path(tempfile.mkdtemp(prefix="uiac-test-logs-"))
    auth_mode = "bearer" if bearer_token else "disabled"
    return ControllerSettings(host="127.0.0.1", port=8890, auth_mode=auth_mode, bearer_token=bearer_token, log_dir=log_dir)


def create_app(bearer_token: str | None = None) -> FastAPI:
    settings = build_uiac_settings(bearer_token)
    return create_controller_app(settings, [UiacModule()])


class TestClient(StarletteTestClient):
    __test__ = False

    def __init__(self, app: FastAPI, **kwargs: Any) -> None:
        kwargs.setdefault("base_url", "http://testserver/uiac")
        super().__init__(app, **kwargs)


@pytest.fixture
def client() -> Iterator[TestClient]:
    with TestClient(create_app()) as test_client:
        yield test_client
