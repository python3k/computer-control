from __future__ import annotations

import asyncio
import ctypes
import struct
from pathlib import Path
from time import monotonic
from typing import get_args

import httpx
import pytest

from computer_controller.api.uiac import UiacModule, read_uiac_config
from computer_controller.app import create_app as create_controller_app
from computer_controller.modules.uiac import win32, windowing
from computer_controller.modules.uiac.actions import ALLOWED_PATTERN_METHODS
from computer_controller.modules.uiac.errors import ControllerError
from computer_controller.modules.uiac.models import SnapZone
from computer_controller.modules.uiac.win32 import MonitorInfo, Rect
from computer_controller.modules.uiac.windowing import SNAP_ZONES, FrameBorders, frames_match, relocate, workspace_offset_for_monitor, zone_rect

from .conftest import TestClient, build_uiac_settings, create_app

NONEXISTENT_WINDOW_TITLE = "uiac-no-such-window-7c1f"
PACKAGE_DIR = Path(__file__).resolve().parents[2] / "computer_controller" / "modules" / "uiac"
APP_CAPTURE_DIR = Path(__file__).resolve().parents[2] / "runs" / "captures"


def test_health_reports_service_name(client: TestClient) -> None:
    response = client.get("/health")

    assert response.status_code == 200
    assert response.json() == {"ok": True, "service": "uia-controller"}


def test_default_timeout_is_five_seconds_when_unset() -> None:
    config = read_uiac_config({})

    assert config.default_timeout_ms == 5000


def test_default_timeout_is_read_from_uia_default_timeout_ms() -> None:
    config = read_uiac_config({"UIA_DEFAULT_TIMEOUT_MS": "750"})

    assert config.default_timeout_ms == 750


def test_malformed_body_returns_bad_selector_envelope(client: TestClient) -> None:
    response = client.post("/find", json={"selector": {"name": "x", "nonsense_field": 1}})

    assert response.status_code == 422
    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "BAD_SELECTOR"
    assert body["error"]["retryable"] is False


def test_selector_without_criteria_or_scope_is_bad_selector(client: TestClient) -> None:
    response = client.post("/invoke", json={"selector": {}})

    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "BAD_SELECTOR"


def test_unknown_window_returns_window_not_found(client: TestClient) -> None:
    response = client.post(
        "/get",
        json={"selector": {"scope": {"window_title": NONEXISTENT_WINDOW_TITLE}, "control_type": "Button"}, "timeout_ms": 0},
    )

    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "WINDOW_NOT_FOUND"
    assert body["error"]["retryable"] is True


def test_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/get", json={"selector": {"scope": {"hwnd": 1}}, "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_wait_not_exists_holds_for_absent_window(client: TestClient) -> None:
    response = client.post(
        "/wait",
        json={
            "selector": {"scope": {"window_title": NONEXISTENT_WINDOW_TITLE}, "control_type": "Button"},
            "condition": "not_exists",
            "timeout_ms": 1000,
        },
    )

    body = response.json()
    assert body["ok"] is True
    assert body["condition"] == "not_exists"


def test_wait_exists_times_out_for_absent_window(client: TestClient) -> None:
    response = client.post(
        "/wait",
        json={
            "selector": {"scope": {"window_title": NONEXISTENT_WINDOW_TITLE}, "control_type": "Button"},
            "condition": "exists",
            "timeout_ms": 300,
        },
    )

    body = response.json()
    assert body["ok"] is False
    assert body["error"]["code"] == "TIMEOUT"
    assert body["error"]["details"]["last_observation"] == {"lookup": "WINDOW_NOT_FOUND"}


def test_wait_value_equals_requires_value(client: TestClient) -> None:
    response = client.post(
        "/wait",
        json={"selector": {"scope": {"window_title": NONEXISTENT_WINDOW_TITLE}}, "condition": "value_equals"},
    )

    assert response.json()["error"]["code"] == "INVALID_REQUEST"


def test_windows_lists_top_level_windows(client: TestClient) -> None:
    response = client.post("/windows", json={})

    body = response.json()
    assert body["ok"] is True
    assert isinstance(body["windows"], list)
    assert all({"title", "process", "hwnd", "rect"} <= window.keys() for window in body["windows"])


def test_pattern_allow_list_excludes_focus_cursor_and_keyboard_members() -> None:
    forbidden_fragments = ("click", "focus", "sendkey", "cursor", "drag", "setactive", "topmost", "visualstate", "defaultaction")

    allowed = {f"{pattern}.{method}".lower() for pattern, methods in ALLOWED_PATTERN_METHODS.items() for method in methods}

    assert not [name for name in allowed if any(fragment in name for fragment in forbidden_fragments)]
    assert "LegacyIAccessiblePattern" not in ALLOWED_PATTERN_METHODS


def test_pattern_allow_list_has_no_window_moving_or_state_members() -> None:
    assert "TransformPattern" not in ALLOWED_PATTERN_METHODS
    assert ALLOWED_PATTERN_METHODS["WindowPattern"] == frozenset({"Close"})


def test_set_placement_refuses_disallowed_show_commands() -> None:
    disallowed_show_commands = (1, 2, 5, 9, 10)

    for show_command in disallowed_show_commands:
        with pytest.raises(ValueError, match="ALLOWED_SHOW_COMMANDS"):
            win32.set_placement(0, win32.WindowPlacement(), show_command)


def test_window_changes_only_go_through_the_two_win32_helpers() -> None:
    sources = {path.name: path.read_text(encoding="utf-8") for path in PACKAGE_DIR.glob("*.py")}

    set_window_pos_calls = {name: source.count("SetWindowPos(") for name, source in sources.items() if "SetWindowPos(" in source}
    set_placement_calls = {name: source.count("SetWindowPlacement(") for name, source in sources.items() if "SetWindowPlacement(" in source}

    assert set_window_pos_calls == {"win32.py": 1}
    assert set_placement_calls == {"win32.py": 1}
    assert win32.SWP_NOACTIVATE & win32._SWP_ALWAYS
    assert win32.NON_ACTIVATING_SHOW_COMMANDS == frozenset({win32.SW_SHOWNOACTIVATE, win32.SW_SHOWMINNOACTIVE, win32.SW_SHOWNA})
    assert win32.ALLOWED_SHOW_COMMANDS == win32.NON_ACTIVATING_SHOW_COMMANDS | frozenset({win32.SW_SHOWMAXIMIZED})


def test_workspace_offset_uses_given_monitor_taskbar_insets(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(win32, "uses_workspace_coordinates", lambda hwnd: True)
    target_monitor = MonitorInfo(
        handle=2,
        device="\\\\.\\DISPLAY2",
        primary=False,
        rect=Rect(1920, -253, 3840, 827),
        work_area=Rect(1980, -213, 3840, 827),
        dpi=96,
    )

    assert workspace_offset_for_monitor(100, target_monitor) == (60, 40)


def test_relocate_keeps_offset_from_work_area() -> None:
    source_work = Rect(0, 0, 1920, 1032)
    target_work = Rect(1920, -253, 3840, 779)

    relocated = relocate(Rect(120, 90, 540, 390), source_work, target_work)

    assert relocated == Rect(2040, -163, 2460, 137)


def test_relocate_clamps_into_target_work_area() -> None:
    source_work = Rect(0, 0, 2560, 1400)
    target_work = Rect(1920, -253, 3840, 779)

    relocated = relocate(Rect(2000, 1200, 2400, 1380), source_work, target_work)

    assert relocated == Rect(3440, 599, 3840, 779)


def test_relocate_pins_an_oversized_window_to_the_top_left() -> None:
    source_work = Rect(0, 0, 1920, 1032)
    target_work = Rect(1920, -253, 3840, 779)

    relocated = relocate(Rect(10, 10, 2010, 1110), source_work, target_work)

    assert relocated == Rect(1920, -253, 3920, 847)


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("left", Rect(0, 0, 960, 1032)),
        ("right", Rect(960, 0, 1920, 1032)),
        ("top", Rect(0, 0, 1920, 516)),
        ("bottom", Rect(0, 516, 1920, 1032)),
        ("top-left", Rect(0, 0, 960, 516)),
        ("top-right", Rect(960, 0, 1920, 516)),
        ("bottom-left", Rect(0, 516, 960, 1032)),
        ("bottom-right", Rect(960, 516, 1920, 1032)),
        ("full", Rect(0, 0, 1920, 1032)),
    ],
)
def test_zone_rect_divides_the_work_area(zone: str, expected: Rect) -> None:
    assert zone_rect(Rect(0, 0, 1920, 1032), zone) == expected


@pytest.mark.parametrize(
    ("zone", "expected"),
    [
        ("left", Rect(1980, -253, 2910, 827)),
        ("right", Rect(2910, -253, 3840, 827)),
        ("top", Rect(1980, -253, 3840, 287)),
        ("bottom", Rect(1980, 287, 3840, 827)),
        ("top-left", Rect(1980, -253, 2910, 287)),
        ("top-right", Rect(2910, -253, 3840, 287)),
        ("bottom-left", Rect(1980, 287, 2910, 827)),
        ("bottom-right", Rect(2910, 287, 3840, 827)),
        ("full", Rect(1980, -253, 3840, 827)),
    ],
)
def test_zone_rect_on_a_monitor_with_negative_top_and_a_taskbar_on_the_left(zone: str, expected: Rect) -> None:
    work_right_of_left_taskbar = Rect(1980, -253, 3840, 827)

    assert zone_rect(work_right_of_left_taskbar, zone) == expected


@pytest.mark.parametrize(
    ("first", "second", "shared_edge"),
    [("left", "right", "x"), ("top", "bottom", "y"), ("top-left", "top-right", "x"), ("top-left", "bottom-left", "y")],
)
def test_neighbouring_zones_share_an_edge_on_an_odd_sized_work_area(first: str, second: str, shared_edge: str) -> None:
    work = Rect(-1281, -7, 0, 1018)

    first_rect = zone_rect(work, first)
    second_rect = zone_rect(work, second)

    if shared_edge == "x":
        assert first_rect.right == second_rect.left
    else:
        assert first_rect.bottom == second_rect.top


def test_every_zone_lies_inside_the_work_area() -> None:
    work = Rect(-1920, 40, -60, 1080)

    for zone in SNAP_ZONES:
        rect = zone_rect(work, zone)
        assert work.left <= rect.left < rect.right <= work.right, zone
        assert work.top <= rect.top < rect.bottom <= work.bottom, zone


def test_frame_borders_wrap_the_visible_frame_in_the_invisible_resize_border() -> None:
    window = Rect(93, 90, 527, 397)
    frame = Rect(100, 90, 520, 390)

    borders = FrameBorders.between(window, frame)

    assert borders == FrameBorders(7, 0, 7, 7)
    assert borders.around(Rect(0, 0, 960, 1032)) == Rect(-7, 0, 967, 1039)


def test_frames_match_within_two_pixels() -> None:
    target = Rect(0, 0, 960, 1032)

    assert frames_match(Rect(2, -2, 958, 1034), target)
    assert not frames_match(Rect(3, 0, 960, 1032), target)


class _FakeWindow:
    def __init__(self, window: Rect, border: int, border_after_move: int) -> None:
        self.window = window
        self.border = border
        self.border_after_move = border_after_move
        self.moves: list[Rect] = []

    def visible_frame(self, hwnd: int) -> Rect:
        return Rect(self.window.left + self.border, self.window.top, self.window.right - self.border, self.window.bottom - self.border)

    def set_window_pos(self, hwnd: int, left: int, top: int, width: int | None = None, height: int | None = None, frame_changed: bool = False) -> None:
        self.window = Rect(left, top, left + width, top + height)
        self.moves.append(self.window)
        self.border = self.border_after_move


def _snap_with(monkeypatch: pytest.MonkeyPatch, fake: _FakeWindow, zone: str) -> dict:
    monitor = MonitorInfo(handle=1, device="\\\\.\\DISPLAY1", primary=True, rect=Rect(0, 0, 1920, 1080), work_area=Rect(0, 0, 1920, 1032), dpi=96)
    monkeypatch.setattr(windowing, "_require_movable", lambda hwnd: None)
    monkeypatch.setattr(windowing, "list_monitors", lambda: [monitor])
    monkeypatch.setattr(win32, "window_state", lambda hwnd: "normal")
    monkeypatch.setattr(win32, "window_rect", lambda hwnd: fake.window)
    monkeypatch.setattr(win32, "visible_frame", fake.visible_frame)
    monkeypatch.setattr(win32, "set_window_pos", fake.set_window_pos)
    return windowing.snap(100, 1, zone)


def test_snap_moves_once_when_the_border_stays_the_same(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWindow(Rect(200, 200, 614, 507), border=7, border_after_move=7)

    result = _snap_with(monkeypatch, fake, "left")

    assert fake.moves == [Rect(-7, 0, 967, 1039)]
    assert result["landed"] is True
    assert result["corrected"] is False
    assert result["target_frame"] == {"left": 0, "top": 0, "right": 960, "bottom": 1032}


def test_snap_corrects_once_when_the_border_changes_on_landing(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWindow(Rect(200, 200, 614, 507), border=7, border_after_move=11)

    result = _snap_with(monkeypatch, fake, "right")

    assert fake.moves == [Rect(953, 0, 1927, 1039), Rect(949, 0, 1931, 1043)]
    assert result["corrected"] is True
    assert result["landed"] is True
    assert result["visible_frame"] == {"left": 960, "top": 0, "right": 1920, "bottom": 1032}


def test_snap_reports_a_frame_that_did_not_land(monkeypatch: pytest.MonkeyPatch) -> None:
    fake = _FakeWindow(Rect(200, 200, 614, 507), border=7, border_after_move=7)
    original_set_window_pos = fake.set_window_pos

    def refuse_width_below_1000(hwnd: int, left: int, top: int, width: int | None = None, height: int | None = None, frame_changed: bool = False) -> None:
        original_set_window_pos(hwnd, left, top, max(width, 1000), height)

    fake.set_window_pos = refuse_width_below_1000

    result = _snap_with(monkeypatch, fake, "left")

    assert result["landed"] is False
    assert "mismatch" in result


def test_window_snap_on_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/window/snap", json={"scope": {"hwnd": 1}, "monitor": 1, "zone": "left", "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_window_snap_refuses_an_unknown_zone(client: TestClient) -> None:
    response = client.post("/window/snap", json={"scope": {"hwnd": 1}, "monitor": 1, "zone": "center"})

    assert response.json()["ok"] is False
    assert response.status_code == 422


def test_snap_zones_match_the_request_model() -> None:
    assert set(get_args(SnapZone)) == set(SNAP_ZONES)


def test_monitors_lists_numbered_monitors(client: TestClient) -> None:
    response = client.post("/monitors", json={})

    body = response.json()
    assert body["ok"] is True
    assert [monitor["index"] for monitor in body["monitors"]] == list(range(1, len(body["monitors"]) + 1))
    assert all({"device", "primary", "rect", "work_area", "dpi", "scale_percent"} <= monitor.keys() for monitor in body["monitors"])


def test_window_endpoints_need_a_scope(client: TestClient) -> None:
    response = client.post("/window/move", json={"x": 1, "y": 1})

    assert response.json()["error"]["code"] == "BAD_SELECTOR"


def test_window_move_on_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/window/move", json={"scope": {"hwnd": 1}, "x": 1, "y": 1, "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_window_activate_on_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/window/activate", json={"scope": {"hwnd": 1}, "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_focus_refused_is_retryable() -> None:
    assert ControllerError("FOCUS_REFUSED", "refused").retryable is True


def test_set_state_rejects_unknown_state(client: TestClient) -> None:
    response = client.post("/window/set-state", json={"scope": {"hwnd": 1}, "state": "fullscreen"})

    assert response.json()["error"]["code"] == "BAD_SELECTOR"


def taskbar_hwnd() -> int:
    hwnd = ctypes.windll.user32.FindWindowW("Shell_TrayWnd", None)
    if not hwnd:
        pytest.skip("No taskbar window on this desktop.")
    return int(hwnd)


def test_window_capture_writes_a_png_of_the_window(client: TestClient) -> None:
    response = client.post("/window/capture", json={"scope": {"hwnd": taskbar_hwnd()}, "timeout_ms": 0})

    body = response.json()
    assert body["ok"] is True, body
    result = body["result"]
    image = Path(result["path"])
    try:
        encoded = image.read_bytes()
        assert image.parent == APP_CAPTURE_DIR
        assert encoded[:8] == b"\x89PNG\r\n\x1a\n"
        assert struct.unpack(">II", encoded[16:24]) == (result["width"], result["height"])
        assert result["bytes"] == len(encoded)
    finally:
        image.unlink(missing_ok=True)


def test_window_capture_on_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/window/capture", json={"scope": {"hwnd": 1}, "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_capture_failed_is_retryable() -> None:
    assert ControllerError("CAPTURE_FAILED", "failed").retryable is True


def test_focus_on_stale_hwnd_returns_window_not_found(client: TestClient) -> None:
    response = client.post("/focus", json={"selector": {"scope": {"hwnd": 1}}, "timeout_ms": 0})

    assert response.json()["error"]["code"] == "WINDOW_NOT_FOUND"


def test_text_on_element_without_text_pattern_is_pattern_not_supported(client: TestClient) -> None:
    response = client.post("/text", json={"selector": {"scope": {"hwnd": taskbar_hwnd()}}, "timeout_ms": 0})

    error = response.json()["error"]
    assert error["code"] == "PATTERN_NOT_SUPPORTED"
    assert error["details"]["pattern"] == "TextPattern"


def test_text_rejects_zero_max_length(client: TestClient) -> None:
    response = client.post("/text", json={"selector": {"scope": {"hwnd": 1}}, "max_length": 0})

    assert response.json()["error"]["code"] == "BAD_SELECTOR"


def test_wait_change_reports_no_change_at_the_timeout(client: TestClient) -> None:
    response = client.post(
        "/wait-change",
        json={"selector": {"scope": {"hwnd": taskbar_hwnd()}}, "watch": "name", "timeout_ms": 600},
    )

    body = response.json()
    assert body["ok"] is True, body
    assert body["changed"] is False
    assert body["elapsed_ms"] >= 600
    assert body["observation"] == {"name": body["element"]["name"]}


def test_wait_change_returns_at_once_when_state_differs_from_since(client: TestClient) -> None:
    response = client.post(
        "/wait-change",
        json={"selector": {"scope": {"hwnd": taskbar_hwnd()}}, "watch": "name", "since": "not-a-fingerprint", "timeout_ms": 5000},
    )

    body = response.json()
    assert body["changed"] is True
    assert body["elapsed_ms"] < 2000
    assert body["fingerprint"] != "not-a-fingerprint"


def test_wait_change_on_value_without_value_pattern_is_pattern_not_supported(client: TestClient) -> None:
    response = client.post(
        "/wait-change",
        json={"selector": {"scope": {"hwnd": taskbar_hwnd()}}, "watch": "value", "timeout_ms": 0},
    )

    assert response.json()["error"]["code"] == "PATTERN_NOT_SUPPORTED"


def test_wait_change_leaves_the_worker_free_for_other_calls() -> None:
    settings = build_uiac_settings()
    module = UiacModule()
    app = create_controller_app(settings, [module])
    hwnd = taskbar_hwnd()

    async def run_both() -> tuple[float, float]:
        await module.start(settings)
        transport = httpx.ASGITransport(app=app)
        async with httpx.AsyncClient(transport=transport, base_url="http://uiac/uiac") as async_client:
            started = monotonic()

            async def timed_wait() -> float:
                await async_client.post("/wait-change", json={"selector": {"scope": {"hwnd": hwnd}}, "watch": "name", "timeout_ms": 2000})
                return monotonic() - started

            async def timed_windows() -> float:
                await asyncio.sleep(0.3)
                await async_client.post("/windows", json={})
                return monotonic() - started

            return await asyncio.gather(timed_wait(), timed_windows())

    try:
        wait_seconds, windows_seconds = asyncio.run(run_both())
    finally:
        asyncio.run(module.stop())

    assert wait_seconds >= 2.0
    assert windows_seconds < 1.5


@pytest.mark.parametrize("code", ["NOT_MOVABLE", "ACCESS_DENIED"])
def test_window_refusal_codes_are_not_retryable(code: str) -> None:
    assert ControllerError(code, "refused").retryable is False


def test_bearer_mode_rejects_missing_token() -> None:
    app = create_app(bearer_token="secret-token")
    with TestClient(app) as test_client:
        response = test_client.post("/windows", json={})

    assert response.status_code == 401


def test_bearer_mode_accepts_matching_token() -> None:
    app = create_app(bearer_token="secret-token")
    with TestClient(app) as test_client:
        response = test_client.post("/windows", json={}, headers={"Authorization": "Bearer secret-token"})

    assert response.json()["ok"] is True
