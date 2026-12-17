from __future__ import annotations

from dataclasses import dataclass
from typing import Any

from . import focus, win32
from .elements import process_name_of
from .errors import ControllerError
from .win32 import MonitorInfo, Rect, WindowPlacement

SHELL_WINDOW_CLASSES = frozenset({"Shell_TrayWnd", "Shell_SecondaryTrayWnd", "Progman", "WorkerW"})
WINDOW_STATES = ("normal", "maximized", "minimized")
SNAP_TOLERANCE_PX = 2
_ZONE_PARTS = {
    "left": ("first", "all"),
    "right": ("second", "all"),
    "top": ("all", "first"),
    "bottom": ("all", "second"),
    "top-left": ("first", "first"),
    "top-right": ("second", "first"),
    "bottom-left": ("first", "second"),
    "bottom-right": ("second", "second"),
    "full": ("all", "all"),
}
SNAP_ZONES = tuple(_ZONE_PARTS)


@dataclass(frozen=True, slots=True)
class FrameBorders:
    left: int
    top: int
    right: int
    bottom: int

    @classmethod
    def between(cls, window: Rect, frame: Rect) -> FrameBorders:
        return cls(
            max(0, frame.left - window.left),
            max(0, frame.top - window.top),
            max(0, window.right - frame.right),
            max(0, window.bottom - frame.bottom),
        )

    def around(self, frame: Rect) -> Rect:
        return Rect(frame.left - self.left, frame.top - self.top, frame.right + self.right, frame.bottom + self.bottom)


def list_monitors() -> list[MonitorInfo]:
    monitors = win32.enumerate_monitors()
    return sorted(monitors, key=lambda monitor: (monitor.rect.left, monitor.rect.top))


def monitors_payload() -> list[dict[str, Any]]:
    return [_monitor_payload(index, monitor) for index, monitor in enumerate(list_monitors(), start=1)]


def describe_window(hwnd: int) -> dict[str, Any]:
    monitors = list_monitors()
    process_id = win32.process_id_of(hwnd)
    return {
        "hwnd": hwnd,
        "title": win32.window_title(hwnd),
        "process": process_name_of(process_id),
        "class_name": win32.class_name(hwnd),
        "state": win32.window_state(hwnd),
        "rect": win32.window_rect(hwnd).to_payload(),
        "normal_rect": _normal_rect(hwnd, win32.read_placement(hwnd), monitors).to_payload(),
        "monitor": _index_of_handle(monitors, win32.monitor_handle_of_window(hwnd)),
    }


def window_at(x: int, y: int) -> dict[str, Any]:
    hwnd = win32.top_level_window_at(x, y)
    if not hwnd:
        raise ControllerError("WINDOW_NOT_FOUND", f"No window at {x},{y}.", {"point": {"x": x, "y": y}})
    return describe_window(hwnd)


def place(hwnd: int, monitor_index: int) -> dict[str, Any]:
    _require_movable(hwnd)
    monitors = list_monitors()
    target = _monitor_at(monitors, monitor_index)
    state = win32.window_state(hwnd)
    placement = win32.read_placement(hwnd)
    if state == "normal":
        _place_normal(hwnd, monitors, target)
    elif state == "maximized":
        _place_maximized(hwnd, placement, monitors, target)
    else:
        _place_minimized(hwnd, placement, monitors, target)
    return {"state": state, "target_monitor": monitor_index}


def move(hwnd: int, left: int, top: int) -> dict[str, Any]:
    _require_movable(hwnd)
    _require_state(hwnd, "normal", "move")
    moved = win32.window_rect(hwnd).moved_to(left, top)
    _require_on_some_monitor(moved)
    win32.set_window_pos(hwnd, left, top)
    return {"requested": {"x": left, "y": top}}


def resize(hwnd: int, width: int, height: int) -> dict[str, Any]:
    _require_movable(hwnd)
    _require_state(hwnd, "normal", "resize")
    current = win32.window_rect(hwnd)
    win32.set_window_pos(hwnd, current.left, current.top, width, height)
    return {"requested": {"width": width, "height": height}}


def set_state(hwnd: int, target_state: str) -> dict[str, Any]:
    _require_movable(hwnd)
    current_state = win32.window_state(hwnd)
    if current_state == target_state:
        return {"previous_state": current_state, "changed": False}
    placement = win32.read_placement(hwnd)
    if target_state == "maximized":
        _maximize_window(hwnd, placement)
        return {"previous_state": current_state, "changed": True}
    if target_state == "minimized":
        win32.set_placement(hwnd, placement, win32.SW_SHOWMINNOACTIVE)
    else:
        _show_normal(hwnd, placement)
    return {"previous_state": current_state, "changed": True}


def snap(hwnd: int, monitor_index: int, zone: str) -> dict[str, Any]:
    _require_movable(hwnd)
    target = _monitor_at(list_monitors(), monitor_index)
    target_frame = zone_rect(target.work_area, zone)
    previous_state = win32.window_state(hwnd)
    if previous_state != "normal":
        _show_normal(hwnd, win32.read_placement(hwnd))
    _fit_visible_frame(hwnd, target_frame)
    # Landing on a monitor with another DPI can change the border width (and the app may resize on WM_DPICHANGED).
    corrected =win32.visible_frame(hwnd) != target_frame
    if corrected:
        _fit_visible_frame(hwnd, target_frame)
    landed_frame = win32.visible_frame(hwnd)
    landed = frames_match(landed_frame, target_frame)
    result: dict[str, Any] = {
        "zone": zone,
        "target_monitor": monitor_index,
        "previous_state": previous_state,
        "target_frame": target_frame.to_payload(),
        "visible_frame": landed_frame.to_payload(),
        "landed": landed,
        "corrected": corrected,
    }
    if not landed:
        result["mismatch"] = f"The visible frame did not land within {SNAP_TOLERANCE_PX} px of the target; the app may enforce its own minimum or maximum size."
    return result


def zone_rect(work: Rect, zone: str) -> Rect:
    horizontal, vertical = _ZONE_PARTS[zone]
    left, right = _span(work.left, work.right, horizontal)
    top, bottom = _span(work.top, work.bottom, vertical)
    return Rect(left, top, right, bottom)


def frames_match(actual: Rect, target: Rect, tolerance: int = SNAP_TOLERANCE_PX) -> bool:
    differences = (actual.left - target.left, actual.top - target.top, actual.right - target.right, actual.bottom - target.bottom)
    return all(abs(difference) <= tolerance for difference in differences)


def activate(hwnd: int) -> dict[str, Any]:
    _require_movable(hwnd)
    return focus.bring_to_front(hwnd)


def _span(start: int, end: int, part: str) -> tuple[int, int]:
    middle = start + (end - start) // 2
    if part == "first":
        return start, middle
    if part == "second":
        return middle, end
    return start, end


def _show_normal(hwnd: int, placement: WindowPlacement) -> None:
    placement.flags &= ~win32.WPF_RESTORETOMAXIMIZED
    win32.set_placement(hwnd, placement, win32.SW_SHOWNOACTIVATE)


def _fit_visible_frame(hwnd: int, target_frame: Rect) -> None:
    window = win32.window_rect(hwnd)
    frame = win32.visible_frame(hwnd)
    destination = FrameBorders.between(window, frame).around(target_frame)
    win32.set_window_pos(hwnd, destination.left, destination.top, destination.width, destination.height)


def _maximize_window(hwnd: int, placement: WindowPlacement) -> None:
    monitors = list_monitors()
    monitor = _monitor_of_handle(monitors, win32.monitor_handle_of_window(hwnd))
    if win32.window_state(hwnd) == "minimized":
        win32.set_placement(hwnd, placement, win32.SW_SHOWNOACTIVATE)
    normal = win32.window_rect(hwnd)
    frame = win32.visible_frame(hwnd)
    left_border = max(0, frame.left - normal.left)
    top_border = max(0, frame.top - normal.top) or left_border
    right_border = max(0, normal.right - frame.right)
    bottom_border = max(0, normal.bottom - frame.bottom)
    work = monitor.work_area
    maximized = Rect(
        work.left - left_border,
        work.top - top_border,
        work.right + right_border,
        work.bottom + bottom_border,
    )
    win32.maximize_without_activate(hwnd, maximized)
    if win32.window_state(hwnd) != "maximized":
        win32.set_placement(hwnd, placement, win32.SW_SHOWMAXIMIZED)


def _place_normal(hwnd: int, monitors: list[MonitorInfo], target: MonitorInfo) -> None:
    frame = win32.visible_frame(hwnd)
    source = _monitor_of_handle(monitors, win32.monitor_handle_of_window(hwnd))
    relocated = relocate(frame, source.work_area, target.work_area)
    current = win32.window_rect(hwnd)
    destination = current.shifted(relocated.left - frame.left, relocated.top - frame.top)
    win32.set_window_pos(hwnd, destination.left, destination.top)


def _place_maximized(hwnd: int, placement: WindowPlacement, monitors: list[MonitorInfo], target: MonitorInfo) -> None:
    source = _monitor_of_handle(monitors, win32.monitor_handle_of_window(hwnd))
    _move_normal_rect(hwnd, placement, monitors, target, win32.SW_SHOWNA)
    maximized = win32.window_rect(hwnd)
    destination = _maximized_rect_on(maximized, source, target)
    win32.set_window_pos(hwnd, destination.left, destination.top, destination.width, destination.height)


def _place_minimized(hwnd: int, placement: WindowPlacement, monitors: list[MonitorInfo], target: MonitorInfo) -> None:
    _move_normal_rect(hwnd, placement, monitors, target, win32.SW_SHOWMINNOACTIVE)


def _move_normal_rect(hwnd: int, placement: WindowPlacement, monitors: list[MonitorInfo], target: MonitorInfo, show_command: int) -> None:
    normal = _normal_rect(hwnd, placement, monitors)
    source = _monitor_of_handle(monitors, win32.monitor_handle_of_rect(normal))
    relocated = relocate(normal, source.work_area, target.work_area)
    offset_x, offset_y = workspace_offset_for_monitor(hwnd, target)
    placement.rcNormalPosition = relocated.shifted(-offset_x, -offset_y).to_native()
    win32.set_placement(hwnd, placement, show_command)


def relocate(rect: Rect, source_work: Rect, target_work: Rect) -> Rect:
    left = target_work.left + rect.left - source_work.left
    top = target_work.top + rect.top - source_work.top
    left = max(target_work.left, min(left, target_work.right - rect.width))
    top = max(target_work.top, min(top, target_work.bottom - rect.height))
    return rect.moved_to(left, top)


def _maximized_rect_on(maximized: Rect, source: MonitorInfo, target: MonitorInfo) -> Rect:
    scale = target.dpi / source.dpi
    work = target.work_area
    return Rect(
        work.left + round((maximized.left - source.work_area.left) * scale),
        work.top + round((maximized.top - source.work_area.top) * scale),
        work.right + round((maximized.right - source.work_area.right) * scale),
        work.bottom + round((maximized.bottom - source.work_area.bottom) * scale),
    )


def _normal_rect(hwnd: int, placement: WindowPlacement, monitors: list[MonitorInfo]) -> Rect:
    raw = Rect.of(placement.rcNormalPosition)
    if not win32.uses_workspace_coordinates(hwnd):
        return raw
    # rcNormalPosition is in workspace coordinates of the monitor containing it;
    # evaluate both raw and current-window monitor so non-zero taskbar offsets resolve cleanly.
    monitor = _monitor_of_handle(monitors, win32.monitor_handle_of_rect(raw) or win32.monitor_handle_of_window(hwnd))
    offset_x, offset_y = workspace_offset_for_monitor(hwnd, monitor)
    shifted = raw.shifted(offset_x, offset_y)
    shifted_monitor = _monitor_of_handle(monitors, win32.monitor_handle_of_rect(shifted) or monitor.handle)
    if shifted_monitor.handle != monitor.handle:
        offset_x, offset_y = workspace_offset_for_monitor(hwnd, shifted_monitor)
        shifted = raw.shifted(offset_x, offset_y)
    return shifted


def workspace_offset_for_monitor(hwnd: int, monitor: MonitorInfo) -> tuple[int, int]:
    if not win32.uses_workspace_coordinates(hwnd):
        return 0, 0
    return monitor.work_area.left - monitor.rect.left, monitor.work_area.top - monitor.rect.top


def _require_movable(hwnd: int) -> None:
    if not win32.is_window(hwnd):
        raise ControllerError("WINDOW_NOT_FOUND", f"No window with hwnd {hwnd}.", {"hwnd": hwnd})
    if not win32.is_top_level(hwnd):
        raise ControllerError("INVALID_REQUEST", "The scope resolves to a child window; window operations need a top-level window.", {"hwnd": hwnd})
    window_class = win32.class_name(hwnd)
    if window_class in SHELL_WINDOW_CLASSES:
        raise ControllerError("NOT_MOVABLE", f"{window_class} is part of the Windows shell (taskbar or desktop) and is never moved.", {"hwnd": hwnd, "class_name": window_class})
    if not win32.is_visible(hwnd):
        raise ControllerError("NOT_MOVABLE", "The window is hidden; changing it could make it appear.", {"hwnd": hwnd, "class_name": window_class})
    if win32.is_cloaked(hwnd):
        raise ControllerError("NOT_MOVABLE", "The window is DWM-cloaked (background shell/UWP frame) and is not moved.", {"hwnd": hwnd, "class_name": window_class})
    _require_not_elevated(hwnd)
    if win32.is_hung(hwnd):
        raise ControllerError("TIMEOUT", "The window is not responding; a change would block until it recovers.", {"hwnd": hwnd})


def _require_not_elevated(hwnd: int) -> None:
    own_level = win32.integrity_level_of_process(None)
    window_level = win32.integrity_level_of_process(win32.process_id_of(hwnd))
    if own_level is None or window_level is None or window_level <= own_level:
        return
    raise ControllerError(
        "ACCESS_DENIED",
        "The window belongs to a process running at a higher integrity level (for example as administrator); Windows refuses changes from UIAC.",
        {"hwnd": hwnd, "window_integrity_level": window_level, "controller_integrity_level": own_level},
    )


def _require_state(hwnd: int, required_state: str, action: str) -> None:
    state = win32.window_state(hwnd)
    if state != required_state:
        raise ControllerError(
            "INVALID_REQUEST",
            f"{action} needs a {required_state} window, this one is {state}; use /window/set-state or /window/place.",
            {"hwnd": hwnd, "state": state},
        )


def _require_on_some_monitor(rect: Rect) -> None:
    if win32.monitor_handle_of_rect(rect, nearest=False) == 0:
        raise ControllerError("INVALID_REQUEST", "The window would end up outside every monitor.", {"rect": rect.to_payload(), "monitors": monitors_payload()})


def _monitor_at(monitors: list[MonitorInfo], monitor_index: int) -> MonitorInfo:
    if not 1 <= monitor_index <= len(monitors):
        raise ControllerError("INVALID_REQUEST", f"There is no monitor {monitor_index}; monitors are numbered 1 to {len(monitors)}.", {"monitors": monitors_payload()})
    return monitors[monitor_index - 1]


def _monitor_of_handle(monitors: list[MonitorInfo], handle: int) -> MonitorInfo:
    index = _index_of_handle(monitors, handle)
    return monitors[(index or 1) - 1]


def _index_of_handle(monitors: list[MonitorInfo], handle: int) -> int | None:
    for index, monitor in enumerate(monitors, start=1):
        if monitor.handle == handle:
            return index
    return None


def _monitor_payload(index: int, monitor: MonitorInfo) -> dict[str, Any]:
    return {
        "index": index,
        "device": monitor.device,
        "primary": monitor.primary,
        "rect": monitor.rect.to_payload(),
        "work_area": monitor.work_area.to_payload(),
        "dpi": monitor.dpi,
        "scale_percent": round(monitor.dpi * 100 / 96),
    }


def window_handle_of(control: Any) -> int:
    hwnd = control.NativeWindowHandle
    if not hwnd:
        raise ControllerError("INVALID_REQUEST", "The scope resolves to an element without a window handle; window operations need a top-level window.")
    return int(hwnd)
