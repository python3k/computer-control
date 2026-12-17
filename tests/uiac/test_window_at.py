from __future__ import annotations

import ctypes
from ctypes import wintypes

import pytest

from computer_controller.modules.uiac import win32, windowing

from .conftest import TestClient

GA_ROOT = 2
_user32 = ctypes.windll.user32


def test_window_at_describes_the_window_under_the_point(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "top_level_window_at", lambda x, y: 4242)
    monkeypatch.setattr(windowing, "describe_window", lambda hwnd: {"hwnd": hwnd, "title": "Untitled - Paint"})

    body = client.post("/window/at", json={"x": 2814, "y": 347}).json()

    assert body == {"ok": True, "window": {"hwnd": 4242, "title": "Untitled - Paint"}}


def test_window_at_reports_window_not_found_when_nothing_is_there(client: TestClient, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "top_level_window_at", lambda x, y: 0)

    body = client.post("/window/at", json={"x": -99999, "y": -99999}).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "WINDOW_NOT_FOUND"
    assert body["error"]["details"] == {"point": {"x": -99999, "y": -99999}}


def test_window_at_requires_both_coordinates(client: TestClient) -> None:
    body = client.post("/window/at", json={"x": 10}).json()

    assert body["ok"] is False
    assert body["error"]["code"] == "BAD_SELECTOR"


def test_window_at_matches_what_windows_reports_for_the_same_point(client: TestClient) -> None:
    foreground = _user32.GetForegroundWindow()
    rect = wintypes.RECT()
    if not foreground or not _user32.GetWindowRect(foreground, ctypes.byref(rect)):
        pytest.skip("no foreground window to probe")
    x, y = (rect.left + rect.right) // 2, (rect.top + rect.bottom) // 2
    expected = _user32.GetAncestor(_user32.WindowFromPoint(wintypes.POINT(x, y)), GA_ROOT)

    body = client.post("/window/at", json={"x": x, "y": y}).json()

    assert body["ok"] is True
    assert body["window"]["hwnd"] == expected
    assert {"title", "process", "class_name", "rect", "monitor"} <= set(body["window"])
