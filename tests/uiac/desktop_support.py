from __future__ import annotations

import ctypes
import warnings
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any

import httpx
import pytest

from computer_controller.modules.uiac.elements import process_name_of
from computer_controller.settings import CONFIG_FILE, read_configured_port

_user32 = ctypes.windll.user32

READ_ONLY_PATHS = frozenset({"/windows", "/tree", "/find", "/get", "/wait"})


class AppForegroundWarning(UserWarning):
    pass


@dataclass(frozen=True, slots=True)
class DesktopSnapshot:
    foreground_hwnd: int
    foreground_title: str
    foreground_process: str | None
    cursor: tuple[int, int]
    last_input_tick: int


class _LastInputInfo(ctypes.Structure):
    _fields_ = [("cbSize", wintypes.UINT), ("dwTime", wintypes.DWORD)]


def capture_desktop() -> DesktopSnapshot:
    hwnd = _user32.GetForegroundWindow() or 0
    title_buffer = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, title_buffer, len(title_buffer))
    process_id = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
    point = wintypes.POINT()
    _user32.GetCursorPos(ctypes.byref(point))
    last_input = _LastInputInfo(cbSize=ctypes.sizeof(_LastInputInfo))
    _user32.GetLastInputInfo(ctypes.byref(last_input))
    return DesktopSnapshot(
        foreground_hwnd=hwnd,
        foreground_title=title_buffer.value,
        foreground_process=process_name_of(process_id.value),
        cursor=(point.x, point.y),
        last_input_tick=last_input.dwTime,
    )


class UiacClient:
    def __init__(self, base_url: str) -> None:
        self._http = httpx.Client(base_url=base_url, timeout=60)

    def call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        response = self._http.post(path, json=body)
        return response.json()

    def ok(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self.call(path, body)
        assert payload["ok"] is True, f"{path} failed: {payload}"
        return payload

    def health(self) -> dict[str, Any]:
        return self._http.get("/health").json()

    def close(self) -> None:
        self._http.close()


@dataclass(slots=True)
class GuardRecord:
    path: str
    before: DesktopSnapshot
    after: DesktopSnapshot

    @property
    def user_input_during_call(self) -> bool:
        return self.before.last_input_tick != self.after.last_input_tick

    @property
    def cursor_moved(self) -> bool:
        return self.before.cursor != self.after.cursor

    @property
    def foreground_moved(self) -> bool:
        return self.before.foreground_hwnd != self.after.foreground_hwnd

    def describe(self) -> str:
        return (
            f"{self.path:<18} foreground {self.before.foreground_title!r}[{self.before.foreground_process}] -> "
            f"{self.after.foreground_title!r}[{self.after.foreground_process}] cursor {self.before.cursor} -> {self.after.cursor}"
        )


@dataclass(slots=True)
class GuardedUiacClient:
    """Wraps every UIAC call with a foreground-window and cursor snapshot taken by the test process."""

    inner: UiacClient
    target_process: str
    records: list[GuardRecord] = field(default_factory=list)

    def call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        before = capture_desktop()
        payload = self.inner.call(path, body)
        after = capture_desktop()
        self.records.append(GuardRecord(path=path, before=before, after=after))
        return payload

    def ok(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self.call(path, body)
        assert payload["ok"] is True, f"{path} failed: {payload}"
        return payload

    def moved_into_target_app(self, record: GuardRecord) -> bool:
        return (record.after.foreground_process or "").lower() == self.target_process.lower()


@pytest.fixture(scope="session")
def uiac() -> UiacClient:
    port = read_configured_port(CONFIG_FILE)
    client = UiacClient(f"http://127.0.0.1:{port}/uiac")
    try:
        health = client.health()
    except httpx.ConnectError as exc:
        pytest.fail(f"computer-controller is not running on port {port}; start it with start.bat first ({exc}).")
    assert health == {"ok": True, "service": "uia-controller"}
    yield client
    client.close()


@pytest.fixture
def guarded(uiac: UiacClient, request: pytest.FixtureRequest) -> GuardedUiacClient:
    client = GuardedUiacClient(inner=uiac, target_process=request.module.TARGET_PROCESS)
    yield client
    for record in client.records:
        marker = " (user input during call: inconclusive)" if record.user_input_during_call else ""
        print(f"[desktop-guard] {record.describe()}{marker}")
    judged = [record for record in client.records if not record.user_input_during_call]
    cursor_moves = [record for record in judged if record.cursor_moved]
    read_focus_moves = [record for record in judged if record.foreground_moved and record.path in READ_ONLY_PATHS]
    foreign_focus_moves = [record for record in judged if record.foreground_moved and not client.moved_into_target_app(record)]
    app_self_activations = [
        record
        for record in judged
        if record.foreground_moved and record.path not in READ_ONLY_PATHS and client.moved_into_target_app(record)
    ]
    for record in app_self_activations:
        warnings.warn(f"app-behaviour: target app took the foreground during {record.describe()}", AppForegroundWarning)
    violations = cursor_moves + read_focus_moves + foreign_focus_moves
    assert not violations, "UIAC call moved the cursor or the foreground: " + "; ".join(record.describe() for record in violations)
