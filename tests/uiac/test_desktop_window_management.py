from __future__ import annotations

import ctypes
import subprocess
import sys
import time
import uuid
from ctypes import wintypes
from dataclasses import dataclass, field
from pathlib import Path
from typing import Any, Iterator

import pytest

from .desktop_support import DesktopSnapshot, UiacClient, capture_desktop

pytestmark = pytest.mark.e2e

WINDOW_APP = Path(__file__).with_name("window_app.py")
WINDOW_WIDTH = 420
WINDOW_HEIGHT = 300
WINDOW_OFFSET_X = 120
WINDOW_OFFSET_Y = 90
SETTLE_AFTER_CALL_S = 0.3
WINDOW_CLOSE_TIMEOUT_S = 5
WPF_RESTORETOMAXIMIZED = 0x0002
SHELL_TASKBAR_CLASSES = ("Shell_TrayWnd", "Shell_SecondaryTrayWnd")
CREATE_NO_WINDOW = 0x08000000
WM_CLOSE = 0x0010
DWMWA_EXTENDED_FRAME_BOUNDS = 9

_user32 = ctypes.windll.user32
_dwmapi = ctypes.windll.dwmapi


class _WindowPlacement(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


@dataclass(frozen=True, slots=True)
class TestWindow:
    process: subprocess.Popen
    hwnd: int

    @property
    def scope(self) -> dict[str, int]:
        return {"hwnd": self.hwnd}


@dataclass(slots=True)
class CallRecord:
    path: str
    before: DesktopSnapshot
    after: DesktopSnapshot

    @property
    def inconclusive(self) -> bool:
        return self.before.last_input_tick != self.after.last_input_tick

    @property
    def moved_foreground_or_cursor(self) -> bool:
        return self.before.foreground_hwnd != self.after.foreground_hwnd or self.before.cursor != self.after.cursor

    def describe(self) -> str:
        return (
            f"{self.path:<18} foreground {self.before.foreground_title!r}[{self.before.foreground_process}] -> "
            f"{self.after.foreground_title!r}[{self.after.foreground_process}] cursor {self.before.cursor} -> {self.after.cursor}"
        )


@dataclass(slots=True)
class IsolationGuard:
    """Snapshots the foreground window and cursor around every window call; UIAC itself must change neither."""

    inner: UiacClient
    records: list[CallRecord] = field(default_factory=list)

    def call(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        before = capture_desktop()
        payload = self.inner.call(path, body)
        time.sleep(SETTLE_AFTER_CALL_S)
        after = capture_desktop()
        self.records.append(CallRecord(path=path, before=before, after=after))
        return payload

    def ok(self, path: str, body: dict[str, Any]) -> dict[str, Any]:
        payload = self.call(path, body)
        assert payload["ok"] is True, f"{path} failed: {payload}"
        return payload

    def refused(self, path: str, body: dict[str, Any], code: str) -> dict[str, Any]:
        payload = self.call(path, body)
        assert payload["ok"] is False, f"{path} should have been refused with {code}: {payload}"
        assert payload["error"]["code"] == code, payload
        return payload


@pytest.fixture
def guard(uiac: UiacClient) -> Iterator[IsolationGuard]:
    client = IsolationGuard(inner=uiac)
    yield client
    for record in client.records:
        marker = " (user input during call: inconclusive)" if record.inconclusive else ""
        print(f"[window-guard] {record.describe()}{marker}")
    violations = [record for record in client.records if not record.inconclusive and record.moved_foreground_or_cursor]
    assert not violations, "A window call moved the foreground or the cursor: " + "; ".join(record.describe() for record in violations)


@pytest.fixture
def monitors(uiac: UiacClient) -> list[dict[str, Any]]:
    return uiac.ok("/monitors", {})["monitors"]


@pytest.fixture
def several_monitors(monitors: list[dict[str, Any]]) -> list[dict[str, Any]]:
    if len(monitors) < 2:
        pytest.skip(f"Only {len(monitors)} monitor connected; placing a window onto another monitor needs at least two.")
    return monitors


@pytest.fixture
def open_window(monitors: list[dict[str, Any]]) -> Iterator[Any]:
    opened: list[TestWindow] = []

    def open_on_first_monitor(maximized: bool = False) -> TestWindow:
        work = monitors[0]["work_area"]
        window = spawn_test_window(work["left"] + WINDOW_OFFSET_X, work["top"] + WINDOW_OFFSET_Y, maximized)
        opened.append(window)
        return window

    yield open_on_first_monitor
    for window in opened:
        close_test_window(window)


def spawn_test_window(left: int, top: int, maximized: bool) -> TestWindow:
    title = f"uiac-window-test-{uuid.uuid4().hex[:6]}"
    arguments = [sys.executable, str(WINDOW_APP), title, str(left), str(top), str(WINDOW_WIDTH), str(WINDOW_HEIGHT)]
    if maximized:
        arguments.append("--maximized")
    process = subprocess.Popen(arguments, stdout=subprocess.PIPE, text=True, creationflags=CREATE_NO_WINDOW)
    first_line = process.stdout.readline()
    if not first_line.strip():
        process.kill()
        pytest.fail(f"Test window process did not report a window handle (exit code {process.poll()}).")
    time.sleep(0.3)
    return TestWindow(process=process, hwnd=int(first_line))


def close_test_window(window: TestWindow) -> None:
    _user32.PostMessageW(window.hwnd, WM_CLOSE, 0, 0)
    try:
        window.process.wait(timeout=WINDOW_CLOSE_TIMEOUT_S)
    except subprocess.TimeoutExpired:
        window.process.kill()


def window_rect(hwnd: int) -> dict[str, int]:
    native = wintypes.RECT()
    _user32.GetWindowRect(hwnd, ctypes.byref(native))
    return {"left": native.left, "top": native.top, "right": native.right, "bottom": native.bottom}


def visible_frame(hwnd: int) -> dict[str, int]:
    native = wintypes.RECT()
    _dwmapi.DwmGetWindowAttribute(wintypes.HWND(hwnd), DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(native), ctypes.sizeof(native))
    return {"left": native.left, "top": native.top, "right": native.right, "bottom": native.bottom}


def placement(hwnd: int) -> _WindowPlacement:
    native = _WindowPlacement(length=ctypes.sizeof(_WindowPlacement))
    _user32.GetWindowPlacement(hwnd, ctypes.byref(native))
    return native


def normal_rect(hwnd: int) -> dict[str, int]:
    native = placement(hwnd).rcNormalPosition
    return {"left": native.left, "top": native.top, "right": native.right, "bottom": native.bottom}


def state_of(hwnd: int) -> str:
    if _user32.IsIconic(hwnd):
        return "minimized"
    if _user32.IsZoomed(hwnd):
        return "maximized"
    return "normal"


def is_inside(inner: dict[str, int], outer: dict[str, int]) -> bool:
    return (
        inner["left"] >= outer["left"]
        and inner["top"] >= outer["top"]
        and inner["right"] <= outer["right"]
        and inner["bottom"] <= outer["bottom"]
    )


def offset_in(rect: dict[str, int], work: dict[str, int]) -> tuple[int, int]:
    return rect["left"] - work["left"], rect["top"] - work["top"]


def size_of(rect: dict[str, int]) -> tuple[int, int]:
    return rect["right"] - rect["left"], rect["bottom"] - rect["top"]


def overhang(rect: dict[str, int], work: dict[str, int]) -> tuple[int, int, int, int]:
    return rect["left"] - work["left"], rect["top"] - work["top"], rect["right"] - work["right"], rect["bottom"] - work["bottom"]


def round_trip_targets(monitors: list[dict[str, Any]]) -> list[int]:
    targets: list[int] = []
    for monitor in monitors[1:]:
        targets.extend([monitor["index"], 1])
    return targets


def test_monitors_are_numbered_from_one_left_to_right(monitors: list[dict[str, Any]]) -> None:
    lefts = [monitor["rect"]["left"] for monitor in monitors]

    assert [monitor["index"] for monitor in monitors] == list(range(1, len(monitors) + 1))
    assert lefts == sorted(lefts)
    assert sum(monitor["primary"] for monitor in monitors) == 1
    assert all(is_inside(monitor["work_area"], monitor["rect"]) for monitor in monitors)
    assert all(monitor["dpi"] > 0 and monitor["scale_percent"] == round(monitor["dpi"] * 100 / 96) for monitor in monitors)


def test_place_normal_window_onto_each_monitor_and_back(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    start_offset = offset_in(visible_frame(window.hwnd), several_monitors[0]["work_area"])
    start_size = size_of(window_rect(window.hwnd))

    for target in round_trip_targets(several_monitors):
        work = several_monitors[target - 1]["work_area"]
        reply = guard.ok("/window/place", {"scope": window.scope, "monitor": target})

        assert reply["window"]["monitor"] == target
        assert state_of(window.hwnd) == "normal"
        assert is_inside(visible_frame(window.hwnd), work)
        assert offset_in(visible_frame(window.hwnd), work) == start_offset
        assert size_of(window_rect(window.hwnd)) == start_size


def test_place_maximized_window_onto_each_monitor_and_back(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window(maximized=True)
    start_overhang = overhang(window_rect(window.hwnd), several_monitors[0]["work_area"])
    assert state_of(window.hwnd) == "maximized"

    for target in round_trip_targets(several_monitors):
        monitor = several_monitors[target - 1]
        reply = guard.ok("/window/place", {"scope": window.scope, "monitor": target})

        assert reply["window"]["monitor"] == target
        assert state_of(window.hwnd) == "maximized"
        assert overhang(window_rect(window.hwnd), monitor["work_area"]) == start_overhang
        assert is_inside(normal_rect(window.hwnd), monitor["work_area"])


def test_maximized_window_placed_elsewhere_restores_onto_target(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window(maximized=True)
    target = several_monitors[1]
    guard.ok("/window/place", {"scope": window.scope, "monitor": target["index"]})

    guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})

    assert state_of(window.hwnd) == "normal"
    assert is_inside(window_rect(window.hwnd), target["work_area"])
    assert size_of(window_rect(window.hwnd)) == (WINDOW_WIDTH, WINDOW_HEIGHT)


def test_place_minimized_window_onto_each_monitor_and_back(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    start_offset = offset_in(window_rect(window.hwnd), several_monitors[0]["work_area"])
    guard.ok("/window/set-state", {"scope": window.scope, "state": "minimized"})

    for target in round_trip_targets(several_monitors):
        work = several_monitors[target - 1]["work_area"]
        reply = guard.ok("/window/place", {"scope": window.scope, "monitor": target})

        assert reply["window"]["state"] == "minimized"
        assert state_of(window.hwnd) == "minimized"
        assert offset_in(normal_rect(window.hwnd), work) == start_offset


def test_minimized_window_placed_elsewhere_restores_onto_target(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    target = several_monitors[1]
    guard.ok("/window/set-state", {"scope": window.scope, "state": "minimized"})
    guard.ok("/window/place", {"scope": window.scope, "monitor": target["index"]})

    guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})

    assert state_of(window.hwnd) == "normal"
    assert is_inside(visible_frame(window.hwnd), target["work_area"])
    assert size_of(window_rect(window.hwnd)) == (WINDOW_WIDTH, WINDOW_HEIGHT)


def test_minimized_maximized_window_keeps_restore_to_maximized_on_target(guard: IsolationGuard, several_monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window(maximized=True)
    target = several_monitors[1]
    guard.ok("/window/set-state", {"scope": window.scope, "state": "minimized"})

    guard.ok("/window/place", {"scope": window.scope, "monitor": target["index"]})

    assert state_of(window.hwnd) == "minimized"
    assert placement(window.hwnd).flags & WPF_RESTORETOMAXIMIZED
    assert is_inside(normal_rect(window.hwnd), target["work_area"])


def test_move_puts_window_at_exact_position(guard: IsolationGuard, monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    work = monitors[-1]["work_area"]
    x, y = work["left"] + 50, work["top"] + 60

    guard.ok("/window/move", {"scope": window.scope, "x": x, "y": y})

    rect = window_rect(window.hwnd)
    assert (rect["left"], rect["top"]) == (x, y)
    assert size_of(rect) == (WINDOW_WIDTH, WINDOW_HEIGHT)


def test_resize_keeps_position(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)

    guard.ok("/window/resize", {"scope": window.scope, "width": 510, "height": 340})

    after = window_rect(window.hwnd)
    assert size_of(after) == (510, 340)
    assert (after["left"], after["top"]) == (before["left"], before["top"])


def test_set_state_minimize_and_restore_returns_to_same_rect(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)

    minimized = guard.ok("/window/set-state", {"scope": window.scope, "state": "minimized"})
    assert state_of(window.hwnd) == "minimized"
    restored = guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})

    assert minimized["result"] == {"previous_state": "normal", "changed": True}
    assert restored["result"] == {"previous_state": "minimized", "changed": True}
    assert state_of(window.hwnd) == "normal"
    assert window_rect(window.hwnd) == before


def test_set_state_restores_maximized_window_to_normal(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window(maximized=True)

    guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})

    assert state_of(window.hwnd) == "normal"
    assert size_of(window_rect(window.hwnd)) == (WINDOW_WIDTH, WINDOW_HEIGHT)


def test_set_state_to_current_state_changes_nothing(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)

    reply = guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})

    assert reply["result"] == {"previous_state": "normal", "changed": False}
    assert window_rect(window.hwnd) == before


def test_set_state_maximizes_and_restores_window(guard: IsolationGuard, monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)
    work = monitors[0]["work_area"]

    maximized = guard.ok("/window/set-state", {"scope": window.scope, "state": "maximized"})
    assert maximized["result"] == {"previous_state": "normal", "changed": True}
    assert state_of(window.hwnd) == "maximized"
    max_rect = window_rect(window.hwnd)
    assert max_rect["right"] - max_rect["left"] >= work["right"] - work["left"]
    assert max_rect["bottom"] - max_rect["top"] >= work["bottom"] - work["top"]

    restored = guard.ok("/window/set-state", {"scope": window.scope, "state": "normal"})
    assert restored["result"] == {"previous_state": "maximized", "changed": True}
    assert state_of(window.hwnd) == "normal"
    assert window_rect(window.hwnd) == before


@pytest.mark.parametrize("start_maximized", [False, True])
def test_snap_fills_each_zone_with_the_visible_frame(guard: IsolationGuard, monitors: list[dict[str, Any]], open_window: Any, start_maximized: bool) -> None:
    window = open_window(maximized=start_maximized)
    targets = [(monitor["index"], zone) for monitor in monitors for zone in ("left", "right", "bottom-right", "full")]

    for monitor_index, zone in targets:
        reply = guard.ok("/window/snap", {"scope": window.scope, "monitor": monitor_index, "zone": zone})

        target_frame = reply["result"]["target_frame"]
        landed = visible_frame(window.hwnd)
        assert reply["result"]["landed"] is True, reply["result"]
        assert state_of(window.hwnd) == "normal"
        assert reply["window"]["monitor"] == monitor_index
        assert all(abs(landed[edge] - target_frame[edge]) <= 2 for edge in target_frame), (zone, landed, target_frame)
        assert is_inside(target_frame, monitors[monitor_index - 1]["work_area"])


def test_move_and_resize_refuse_a_maximized_window(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window(maximized=True)
    before = window_rect(window.hwnd)

    guard.refused("/window/move", {"scope": window.scope, "x": 10, "y": 10}, "INVALID_REQUEST")
    guard.refused("/window/resize", {"scope": window.scope, "width": 300, "height": 200}, "INVALID_REQUEST")

    assert state_of(window.hwnd) == "maximized"
    assert window_rect(window.hwnd) == before


def test_move_refuses_a_position_outside_every_monitor(guard: IsolationGuard, open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)

    guard.refused("/window/move", {"scope": window.scope, "x": -40000, "y": -40000}, "INVALID_REQUEST")

    assert window_rect(window.hwnd) == before


def test_place_refuses_an_unknown_monitor(guard: IsolationGuard, monitors: list[dict[str, Any]], open_window: Any) -> None:
    window = open_window()
    before = window_rect(window.hwnd)

    reply = guard.refused("/window/place", {"scope": window.scope, "monitor": len(monitors) + 1}, "INVALID_REQUEST")

    assert len(reply["error"]["details"]["monitors"]) == len(monitors)
    assert window_rect(window.hwnd) == before


@pytest.mark.parametrize("class_name", SHELL_TASKBAR_CLASSES)
def test_taskbar_is_not_movable(guard: IsolationGuard, class_name: str) -> None:
    hwnd = _user32.FindWindowW(class_name, None)
    if not hwnd:
        pytest.skip(f"No {class_name} window on this machine.")
    scope = {"hwnd": hwnd}
    before = window_rect(hwnd)

    guard.refused("/window/move", {"scope": scope, "x": 10, "y": 10}, "NOT_MOVABLE")
    guard.refused("/window/resize", {"scope": scope, "width": 300, "height": 200}, "NOT_MOVABLE")
    guard.refused("/window/set-state", {"scope": scope, "state": "minimized"}, "NOT_MOVABLE")
    guard.refused("/window/place", {"scope": scope, "monitor": 1}, "NOT_MOVABLE")

    assert window_rect(hwnd) == before
