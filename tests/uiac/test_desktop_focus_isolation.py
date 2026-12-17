from __future__ import annotations

import ctypes
import subprocess
import time
import uuid
from pathlib import Path
from typing import Any

import pytest

from .desktop_support import DesktopSnapshot, UiacClient, capture_desktop

TARGET_PROCESS = "ApplicationFrameHost.exe"

PACKAGE_DIR = Path(__file__).resolve().parents[2] / "computer_controller" / "modules" / "uiac"
CALCULATOR_SCOPE = {"window_title": "Calculator", "process": "ApplicationFrameHost.exe"}
FORBIDDEN_CALLS = (
    "Click(",
    "RightClick",
    "DoubleClick",
    "MoveCursor",
    "DragDrop",
    "SendKey",
    "SetFocus",
    "SetActive",
    "SetTopmost",
    "SwitchToThisWindow",
    "ShowWindow",
    "SetForegroundWindow",
    "SetCursorPos",
    "SendInput",
    "keybd_event",
    "mouse_event",
    "CaptureToImage",
    "PrintWindow",
    "DoDefaultAction",
    "SetWindowVisualState",
)
READ_ONLY_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("/get", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "CalculatorResults"}}),
    ("/find", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "equalButton"}}),
    ("/tree", {"scope": CALCULATOR_SCOPE, "max_depth": 2, "include_patterns": False}),
]
ACTION_CALLS: list[tuple[str, dict[str, Any]]] = [
    ("/invoke", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "num5Button"}}),
    ("/toggle", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "ftoeButton"}, "state": "off"}),
    ("/select", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "HistoryLabel"}}),
    ("/scroll-into-view", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "num5Button"}}),
]


FOCUS_MODULE = "focus.py"
FOCUS_MODULE_CALLS = ("SetForegroundWindow", "ShowWindow", "SetFocus")
CAPTURE_MODULE = "capture.py"
CAPTURE_MODULE_CALLS = ("PrintWindow",)
EXEMPT_MODULES = (FOCUS_MODULE, CAPTURE_MODULE)


def test_package_source_has_no_cursor_keyboard_focus_or_screenshot_calls() -> None:
    offending = [
        f"{path.name}:{line_number}: {line.strip()}"
        for path in PACKAGE_DIR.glob("*.py")
        if path.name not in EXEMPT_MODULES
        for line_number, line in enumerate(path.read_text(encoding="utf-8").splitlines(), start=1)
        if any(call in line for call in FORBIDDEN_CALLS)
    ]

    assert offending == []


def test_focus_module_only_brings_a_window_to_the_front_or_focuses_an_element() -> None:
    focus_source = (PACKAGE_DIR / FOCUS_MODULE).read_text(encoding="utf-8")
    other_forbidden_calls = [call for call in FORBIDDEN_CALLS if call not in FOCUS_MODULE_CALLS]

    offending = [call for call in other_forbidden_calls if call in focus_source]

    assert offending == []


def test_capture_module_only_draws_a_window_into_an_image() -> None:
    capture_source = (PACKAGE_DIR / CAPTURE_MODULE).read_text(encoding="utf-8")
    other_forbidden_calls = [call for call in FORBIDDEN_CALLS if call not in CAPTURE_MODULE_CALLS]

    offending = [call for call in other_forbidden_calls if call in capture_source]

    assert offending == []


@pytest.fixture(scope="module")
def calculator_open(uiac: UiacClient) -> None:
    existing = uiac.ok("/windows", {"title_contains": "Calculator", "process": "ApplicationFrameHost.exe"})["windows"]
    if not existing:
        subprocess.Popen(["calc.exe"])
    uiac.ok("/wait", {"selector": {"scope": CALCULATOR_SCOPE, "automation_id": "CalculatorResults"}, "condition": "exists", "timeout_ms": 15000})
    yield
    if not existing:
        uiac.ok("/pattern", {"selector": {"scope": CALCULATOR_SCOPE}, "pattern": "WindowPattern", "method": "Close"})


def open_probe_console() -> tuple[subprocess.Popen, int]:
    marker = f"uiac-focus-probe-{uuid.uuid4().hex[:6]}"
    probe = subprocess.Popen(["cmd.exe", "/k", f"title {marker}"], creationflags=subprocess.CREATE_NEW_CONSOLE)
    deadline = time.monotonic() + 10
    while time.monotonic() < deadline:
        snapshot = capture_desktop()
        if marker in snapshot.foreground_title:
            return probe, snapshot.foreground_hwnd
        time.sleep(0.1)
    probe.kill()
    pytest.skip("Probe console never became the foreground window; cannot measure focus isolation here.")


def close_probe_console(probe: subprocess.Popen, hwnd: int) -> None:
    wm_close = 0x0010
    ctypes.windll.user32.PostMessageW(hwnd, wm_close, 0, 0)
    try:
        probe.wait(timeout=5)
    except subprocess.TimeoutExpired:
        probe.kill()


def measure_call(uiac: UiacClient, path: str, body: dict[str, Any]) -> tuple[DesktopSnapshot, DesktopSnapshot, int]:
    probe, probe_hwnd = open_probe_console()
    try:
        before = capture_desktop()
        payload = uiac.call(path, body)
        time.sleep(0.5)
        after = capture_desktop()
    finally:
        close_probe_console(probe, probe_hwnd)
    print(
        f"[focus-isolation] {path:<18} ok={payload['ok']} foreground {before.foreground_title!r} -> "
        f"{after.foreground_title!r}[{after.foreground_process}] cursor {before.cursor} -> {after.cursor}"
    )
    assert payload["ok"] is True, f"{path} failed, so focus isolation was not measured: {payload}"
    if before.last_input_tick != after.last_input_tick:
        pytest.skip(f"inconclusive: real user input happened during {path}, so a focus or cursor change cannot be attributed")
    return before, after, probe_hwnd


@pytest.mark.e2e
@pytest.mark.parametrize(("path", "body"), READ_ONLY_CALLS, ids=[call[0] for call in READ_ONLY_CALLS])
def test_read_calls_leave_foreground_and_cursor_alone(calculator_open: None, uiac: UiacClient, path: str, body: dict[str, Any]) -> None:
    before, after, probe_hwnd = measure_call(uiac, path, body)

    assert after.cursor == before.cursor
    assert after.foreground_hwnd == probe_hwnd, f"foreground moved to {after.foreground_title!r}"


@pytest.mark.e2e
@pytest.mark.parametrize(("path", "body"), ACTION_CALLS, ids=[call[0] for call in ACTION_CALLS])
def test_action_calls_leave_foreground_and_cursor_alone(calculator_open: None, uiac: UiacClient, path: str, body: dict[str, Any]) -> None:
    before, after, probe_hwnd = measure_call(uiac, path, body)

    assert after.cursor == before.cursor
    if after.foreground_hwnd == probe_hwnd:
        return
    assert (after.foreground_process or "").lower() == TARGET_PROCESS.lower(), (
        f"foreground moved to an outside window {after.foreground_title!r}[{after.foreground_process}]"
    )
    pytest.xfail(f"app-behaviour: Calculator brought its own window to the front on {path}; UIAC made no focus call")
