from __future__ import annotations

import ctypes
import hashlib
import math
import time
from ctypes import wintypes
from dataclasses import dataclass


@dataclass
class Point:
    x: int
    y: int


@dataclass
class ScrollDispatch:
    mode: str
    dispatched: bool
    x: int
    y: int
    delta_x: int
    delta_y: int
    steps_moved: int
    coordinate_mode: str


class ControllerError(RuntimeError):
    def __init__(self, code: str, message: str):
        super().__init__(message)
        self.code = code


class DesktopExecutor:
    MOUSEEVENTF_MOVE = 0x0001
    MOUSEEVENTF_ABSOLUTE = 0x8000
    MOUSEEVENTF_VIRTUALDESK = 0x4000
    MOUSEEVENTF_WHEEL = 0x0800
    MOUSEEVENTF_HWHEEL = 0x1000
    SM_XVIRTUALSCREEN = 76
    SM_YVIRTUALSCREEN = 77
    SM_CXVIRTUALSCREEN = 78
    SM_CYVIRTUALSCREEN = 79

    def __init__(self) -> None:
        self._user32 = ctypes.windll.user32

    def list_screens(self) -> list[dict[str, int | bool | str]]:
        screens = self._enumerate_monitors()
        if not screens:
            width = self._user32.GetSystemMetrics(0)
            height = self._user32.GetSystemMetrics(1)
            screens = [{
                "left": 0,
                "top": 0,
                "right": width - 1,
                "bottom": height - 1,
                "width": width,
                "height": height,
                "isPrimary": True,
                "device": "PRIMARY",
            }]

        primary = [m for m in screens if bool(m.get("isPrimary"))]
        others = [m for m in screens if not bool(m.get("isPrimary"))]
        others.sort(key=lambda m: (int(m["top"]), int(m["left"]), int(m["width"]), int(m["height"]), str(m.get("device", ""))))
        ordered = primary[:1] + others + primary[1:]

        result: list[dict[str, int | bool | str]] = []
        for idx, m in enumerate(ordered, start=1):
            result.append({
                "screen": idx,
                "left": int(m["left"]),
                "top": int(m["top"]),
                "right": int(m["right"]),
                "bottom": int(m["bottom"]),
                "width": int(m["width"]),
                "height": int(m["height"]),
                "isPrimary": bool(m.get("isPrimary", False)),
                "device": str(m.get("device", "")),
            })
        return result

    def get_environment_profile(self) -> dict[str, object]:
        screens = self.list_screens()
        if not screens:
            raise ControllerError("ACTION_EXECUTION_FAILED", "no monitors detected")

        left = min(int(m["left"]) for m in screens)
        top = min(int(m["top"]) for m in screens)
        right = max(int(m["right"]) for m in screens)
        bottom = max(int(m["bottom"]) for m in screens)
        virtual_screen = {
            "x": left,
            "y": top,
            "w": right - left + 1,
            "h": bottom - top + 1,
        }

        monitors: list[dict[str, object]] = []
        identity_confidence = "high"
        for m in screens:
            ordinal = int(m["screen"])
            device = str(m.get("device", "")).strip()
            stable_device_id = device if device else f"unknown-{ordinal}"
            if not device:
                identity_confidence = "low"

            dpi_scale = self._monitor_dpi_scale(device)
            monitors.append({
                "id": ordinal,
                "stableDeviceId": stable_device_id,
                "x": int(m["left"]),
                "y": int(m["top"]),
                "w": int(m["width"]),
                "h": int(m["height"]),
                "dpiScale": dpi_scale,
                "isPrimary": bool(m.get("isPrimary", False)),
            })

        coord_frame_id = self.build_coord_frame_id(virtual_screen, monitors)
        return {
            "coordFrameId": coord_frame_id,
            "identityConfidence": identity_confidence,
            "virtualScreen": virtual_screen,
            "monitors": monitors,
        }

    def move_mouse_canonical(self, x: int, y: int, motion: dict, abort_on_user_input: bool) -> tuple[int, Point]:
        env = self.get_environment_profile()
        virtual = env["virtualScreen"]
        bounds = {
            "left": int(virtual["x"]),
            "top": int(virtual["y"]),
            "right": int(virtual["x"]) + int(virtual["w"]) - 1,
            "bottom": int(virtual["y"]) + int(virtual["h"]) - 1,
        }
        start = self.get_cursor()
        target = self._clamp(Point(int(x), int(y)), bounds)
        steps = self._interpolate_move(start, target, motion, bounds, abort_on_user_input)
        return steps, target

    @staticmethod
    def build_coord_frame_id(virtual_screen: dict[str, int], monitors: list[dict[str, object]]) -> str:
        sorted_monitors = sorted(
            monitors,
            key=lambda m: (
                int(m["x"]),
                int(m["y"]),
                int(m["w"]),
                int(m["h"]),
                str(m["stableDeviceId"]),
            ),
        )
        monitor_segments = []
        for monitor in sorted_monitors:
            dpi = DesktopExecutor._normalize_dpi_scale(monitor.get("dpiScale", 1.0))
            monitor_segments.append(
                f"{monitor['stableDeviceId']}:{int(monitor['x'])}:{int(monitor['y'])}:{int(monitor['w'])}:{int(monitor['h'])}:{dpi}:{str(bool(monitor.get('isPrimary', False))).lower()}"
            )
        monitors_canonical = ",".join(monitor_segments)
        canonical = (
            f"{int(virtual_screen['x'])}|{int(virtual_screen['y'])}|{int(virtual_screen['w'])}|{int(virtual_screen['h'])}"
            f"|{len(sorted_monitors)}|{monitors_canonical}"
        )
        return f"vdesk-{hashlib.sha256(canonical.encode('utf-8')).hexdigest()}"

    def resolve_screen(self, screen: int) -> dict[str, int | bool | str]:
        screens = self.list_screens()
        if screen < 1 or screen > len(screens):
            raise ControllerError("ACTION_INVALID_SCREEN", f"invalid screen={screen}; valid range is 1..{len(screens)}")
        return screens[screen - 1]

    def resolve_target_point(self, x: int, y: int, bounds: dict[str, int | bool | str]) -> tuple[Point, str]:
        left = int(bounds["left"])
        top = int(bounds["top"])
        right = int(bounds["right"])
        bottom = int(bounds["bottom"])
        width = int(bounds["width"])
        height = int(bounds["height"])

        if left <= x <= right and top <= y <= bottom:
            mode = "absolute"
            candidate = Point(x, y)
        elif 0 <= x < width and 0 <= y < height:
            mode = "screen_relative"
            candidate = Point(left + x, top + y)
        else:
            mode = "absolute_clamped"
            candidate = Point(x, y)

        return self._clamp(candidate, {"left": left, "top": top, "right": right, "bottom": bottom}), mode

    def move_mouse(self, x: int, y: int, motion: dict, bounds: dict[str, int | bool | str], abort_on_user_input: bool) -> tuple[int, Point, str]:
        start = self.get_cursor()
        target, mode = self.resolve_target_point(x, y, bounds)
        steps = self._interpolate_move(start, target, motion, {
            "left": int(bounds["left"]),
            "top": int(bounds["top"]),
            "right": int(bounds["right"]),
            "bottom": int(bounds["bottom"]),
        }, abort_on_user_input)
        return steps, target, mode

    def click(self, button: str, click_count: int) -> None:
        mapping = {
            "left": (0x0002, 0x0004),
            "right": (0x0008, 0x0010),
            "middle": (0x0020, 0x0040),
        }
        if button not in mapping:
            raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported button: {button}")
        down, up = mapping[button]
        for _ in range(max(1, int(click_count))):
            self._mouse_event(down)
            self._mouse_event(up)

    def press_and_hold(self, button: str, hold_ms: int) -> None:
        mapping = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
        if button not in mapping:
            raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported button: {button}")
        down, up = mapping[button]
        self._mouse_event(down)
        time.sleep(max(0, hold_ms) / 1000.0)
        self._mouse_event(up)

    def drag(self, from_x: int, from_y: int, to_x: int, to_y: int, button: str, motion: dict, bounds: dict[str, int | bool | str], abort_on_user_input: bool) -> int:
        mapping = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
        if button not in mapping:
            raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported button: {button}")
        down, up = mapping[button]
        steps1, _, _ = self.move_mouse(from_x, from_y, motion, bounds, abort_on_user_input)
        self._mouse_event(down)
        try:
            steps2, _, _ = self.move_mouse(to_x, to_y, motion, bounds, abort_on_user_input)
        finally:
            self._mouse_event(up)
        return steps1 + steps2

    def drag_path(
        self,
        points: list[dict],
        button: str,
        speed_px_per_sec: float,
        step_px: float,
        bounds: dict[str, int | bool | str],
        abort_on_user_input: bool,
        hold_button: bool = True,
    ) -> int:
        mapping = {"left": (0x0002, 0x0004), "right": (0x0008, 0x0010), "middle": (0x0020, 0x0040)}
        if button not in mapping:
            raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported button: {button}")
        if len(points) < 2:
            raise ControllerError("ACTION_EXECUTION_FAILED", "a drag path needs at least two points")
        down, up = mapping[button]
        path = [(self.resolve_target_point(int(p["x"]), int(p["y"]), bounds)[0], int(p.get("pauseMs", 0))) for p in points]
        start = path[0][0]
        approach_steps, _, _ = self.move_mouse(start.x, start.y, {"durationMs": 0, "steps": 1, "easing": "linear"}, bounds, False)
        self._move_pointer_absolute(start.x, start.y)
        if hold_button:
            self._mouse_event(down)
        steps = approach_steps
        try:
            self._pause(path[0][1])
            for (begin, _), (end, pause_ms) in zip(path, path[1:]):
                steps += self._glide_pointer(begin, end, speed_px_per_sec, step_px, abort_on_user_input)
                self._pause(pause_ms)
        finally:
            if hold_button:
                self._mouse_event(up)
        return steps

    def _glide_pointer(self, begin: Point, end: Point, speed_px_per_sec: float, step_px: float, abort_on_user_input: bool) -> int:
        distance = math.hypot(end.x - begin.x, end.y - begin.y)
        steps = max(1, int(distance / max(1.0, step_px)))
        delay_s = distance / steps / max(1.0, speed_px_per_sec)
        for i in range(1, steps + 1):
            t = i / steps
            x = round(begin.x + (end.x - begin.x) * t)
            y = round(begin.y + (end.y - begin.y) * t)
            self._move_pointer_absolute(x, y)
            if abort_on_user_input:
                now = self.get_cursor()
                if abs(now.x - x) > 3 or abs(now.y - y) > 3:
                    raise ControllerError("ACTION_INTERRUPTED_BY_USER", "user input detected during motion")
            time.sleep(delay_s)
        return steps

    @staticmethod
    def _pause(pause_ms: int) -> None:
        if pause_ms > 0:
            time.sleep(pause_ms / 1000.0)

    def scroll(
        self,
        delta_x: int,
        delta_y: int,
        *,
        x: int | None = None,
        y: int | None = None,
        motion: dict | None = None,
        bounds: dict[str, int | bool | str] | None = None,
        abort_on_user_input: bool = False,
        modifiers: list[str] | None = None,
    ) -> ScrollDispatch:
        modifier_codes = [self._resolve_vk_code(k) for k in (modifiers or [])]
        steps_moved = 0
        coordinate_mode = "current_pointer"
        target = self.get_cursor()

        if x is not None or y is not None:
            if x is None or y is None:
                raise ControllerError("ACTION_EXECUTION_FAILED", "scroll target coordinates must include both x and y")
            if bounds is None:
                raise ControllerError("ACTION_EXECUTION_FAILED", "screen bounds required for targeted scroll")
            steps_moved, target, coordinate_mode = self.move_mouse(
                int(x),
                int(y),
                motion or {},
                bounds,
                abort_on_user_input,
            )

        for code in modifier_codes:
            self._key_event(code, key_up=False)
        try:
            if delta_y:
                self._mouse_event(self.MOUSEEVENTF_WHEEL, data=int(delta_y))
            if delta_x:
                self._mouse_event(self.MOUSEEVENTF_HWHEEL, data=int(delta_x))
        finally:
            for code in reversed(modifier_codes):
                self._key_event(code, key_up=True)

        return ScrollDispatch(
            mode="wheel",
            dispatched=bool(delta_x or delta_y),
            x=int(target.x),
            y=int(target.y),
            delta_x=int(delta_x),
            delta_y=int(delta_y),
            steps_moved=int(steps_moved),
            coordinate_mode=coordinate_mode,
        )

    def key_chord(self, keys: list[str], hold_ms: int = 80) -> None:
        if not keys:
            raise ControllerError("ACTION_EXECUTION_FAILED", "keys cannot be empty")
        codes = [self._resolve_vk_code(k) for k in keys]
        # Press modifiers/chord keys in order, then release in reverse order.
        for code in codes:
            self._key_event(code, key_up=False)
        if hold_ms > 0:
            time.sleep(max(0, int(hold_ms)) / 1000.0)
        for code in reversed(codes):
            self._key_event(code, key_up=True)

    def type_text(self, text: str) -> None:
        if not isinstance(text, str):
            raise ControllerError("ACTION_EXECUTION_FAILED", "text must be a string")
        for ch in text:
            if ch == "\n":
                self._tap_vk(0x0D)
                continue
            if ch == "\t":
                self._tap_vk(0x09)
                continue
            self._type_character(ch)

    def get_cursor(self) -> Point:
        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        p = POINT()
        if not self._user32.GetCursorPos(ctypes.byref(p)):
            raise ControllerError("ACTION_EXECUTION_FAILED", "GetCursorPos failed")
        return Point(int(p.x), int(p.y))

    def get_foreground_window(self) -> dict[str, object]:
        hwnd = int(self._user32.GetForegroundWindow() or 0)
        if not hwnd:
            return {"hwnd": None, "title": None, "className": None, "processId": None}
        title = ctypes.create_unicode_buffer(512)
        self._user32.GetWindowTextW(hwnd, title, 512)
        class_name = ctypes.create_unicode_buffer(256)
        self._user32.GetClassNameW(hwnd, class_name, 256)
        process_id = wintypes.DWORD(0)
        self._user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
        return {"hwnd": hwnd, "title": title.value, "className": class_name.value, "processId": int(process_id.value)}

    def get_user_idle_ms(self) -> int:
        now = int(ctypes.windll.kernel32.GetTickCount()) & 0xFFFFFFFF
        return (now - self.get_last_input_tick()) & 0xFFFFFFFF

    def get_last_input_tick(self) -> int:
        class LASTINPUTINFO(ctypes.Structure):
            _fields_ = [("cbSize", ctypes.c_uint), ("dwTime", ctypes.c_uint)]

        info = LASTINPUTINFO()
        info.cbSize = ctypes.sizeof(LASTINPUTINFO)
        if not self._user32.GetLastInputInfo(ctypes.byref(info)):
            raise ControllerError("ACTION_EXECUTION_FAILED", "GetLastInputInfo failed")
        return int(info.dwTime)

    def _interpolate_move(self, start: Point, end: Point, motion: dict, bounds: dict[str, int], abort_on_user_input: bool) -> int:
        duration_ms = int(motion.get("durationMs", 450))
        steps = max(1, int(motion.get("steps", 20)))
        easing = motion.get("easing", "easeInOut")
        place_pointer = self._move_pointer_absolute if motion.get("realMoves") else self._set_cursor
        for i in range(1, steps + 1):
            t = i / steps
            e = self._ease(t, easing)
            x = round(start.x + (end.x - start.x) * e)
            y = round(start.y + (end.y - start.y) * e)
            p = self._clamp(Point(x, y), bounds)
            place_pointer(p.x, p.y)
            if abort_on_user_input:
                now = self.get_cursor()
                if abs(now.x - p.x) > 3 or abs(now.y - p.y) > 3:
                    raise ControllerError("ACTION_INTERRUPTED_BY_USER", "user input detected during motion")
            if duration_ms > 0:
                time.sleep((duration_ms / steps) / 1000.0)
        return steps

    def _ease(self, t: float, easing: str) -> float:
        if easing == "linear":
            return t
        return 0.5 - 0.5 * math.cos(math.pi * t)

    @staticmethod
    def _normalize_dpi_scale(value: object) -> str:
        try:
            dpi = float(value)
        except Exception:
            dpi = 1.0
        return f"{dpi:.3f}"

    def _clamp(self, p: Point, bounds: dict[str, int]) -> Point:
        return Point(
            min(max(int(p.x), int(bounds["left"])), int(bounds["right"])),
            min(max(int(p.y), int(bounds["top"])), int(bounds["bottom"])),
        )

    def _set_cursor(self, x: int, y: int) -> None:
        if not self._user32.SetCursorPos(int(x), int(y)):
            raise ControllerError("ACTION_EXECUTION_FAILED", "SetCursorPos failed")

    def _move_pointer_absolute(self, x: int, y: int) -> None:
        # A real pointer move through the input stack: apps that read pointer input ignore SetCursorPos jumps
        # while a button is held, so a drag path built from jumps draws only press-to-release.
        left = self._user32.GetSystemMetrics(self.SM_XVIRTUALSCREEN)
        top = self._user32.GetSystemMetrics(self.SM_YVIRTUALSCREEN)
        width = self._user32.GetSystemMetrics(self.SM_CXVIRTUALSCREEN)
        height = self._user32.GetSystemMetrics(self.SM_CYVIRTUALSCREEN)
        dx = round((int(x) - left) * 65535 / max(1, width - 1))
        dy = round((int(y) - top) * 65535 / max(1, height - 1))
        self._mouse_event(
            self.MOUSEEVENTF_MOVE | self.MOUSEEVENTF_ABSOLUTE | self.MOUSEEVENTF_VIRTUALDESK, dx=dx, dy=dy
        )

    def _mouse_event(self, flags: int, data: int = 0, dx: int = 0, dy: int = 0) -> None:
        # Use canonical SendInput layout (INPUT + union) for reliable mouse events.
        ULONG_PTR = wintypes.WPARAM

        class MOUSEINPUT(ctypes.Structure):
            _fields_ = [
                ("dx", wintypes.LONG),
                ("dy", wintypes.LONG),
                ("mouseData", wintypes.DWORD),
                ("dwFlags", wintypes.DWORD),
                ("time", wintypes.DWORD),
                ("dwExtraInfo", ULONG_PTR),
            ]

        class INPUT_UNION(ctypes.Union):
            _fields_ = [("mi", MOUSEINPUT)]

        class INPUT(ctypes.Structure):
            _anonymous_ = ("u",)
            _fields_ = [
                ("type", wintypes.DWORD),
                ("u", INPUT_UNION),
            ]

        mouse_input = MOUSEINPUT(
            dx=int(dx),
            dy=int(dy),
            mouseData=int(data),
            dwFlags=int(flags),
            time=0,
            dwExtraInfo=0,
        )
        inp = INPUT(type=0, mi=mouse_input)  # INPUT_MOUSE

        sent = self._user32.SendInput(1, ctypes.byref(inp), ctypes.sizeof(INPUT))
        if sent != 1:
            raise ControllerError("ACTION_EXECUTION_FAILED", "SendInput(mouse) failed")

    def _key_event(self, vk_code: int, *, key_up: bool) -> None:
        KEYEVENTF_KEYUP = 0x0002
        flags = KEYEVENTF_KEYUP if key_up else 0
        self._user32.keybd_event(int(vk_code), 0, int(flags), 0)

    def _tap_vk(self, vk_code: int) -> None:
        self._key_event(vk_code, key_up=False)
        self._key_event(vk_code, key_up=True)

    def _type_character(self, ch: str) -> None:
        scan = int(self._user32.VkKeyScanW(ord(ch)))
        if scan == -1:
            raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported text character: {ch!r}")
        vk_code = scan & 0xFF
        shift_state = (scan >> 8) & 0xFF

        modifiers: list[int] = []
        if shift_state & 1:
            modifiers.append(0x10)
        if shift_state & 2:
            modifiers.append(0x11)
        if shift_state & 4:
            modifiers.append(0x12)

        for modifier in modifiers:
            self._key_event(modifier, key_up=False)
        try:
            self._tap_vk(vk_code)
        finally:
            for modifier in reversed(modifiers):
                self._key_event(modifier, key_up=True)

    def _resolve_vk_code(self, key: str) -> int:
        normalized = (key or "").strip().lower()
        if not normalized:
            raise ControllerError("ACTION_EXECUTION_FAILED", "invalid key name")
        vk_map = {
            "alt": 0x12,
            "leftalt": 0xA4,
            "rightalt": 0xA5,
            "ctrl": 0x11,
            "control": 0x11,
            "shift": 0x10,
            "win": 0x5B,
            "cmd": 0x5B,
            "left": 0x25,
            "up": 0x26,
            "right": 0x27,
            "down": 0x28,
            "enter": 0x0D,
            "esc": 0x1B,
            "escape": 0x1B,
            "tab": 0x09,
            "backspace": 0x08,
            "space": 0x20,
            "home": 0x24,
            "end": 0x23,
            "pageup": 0x21,
            "pagedown": 0x22,
            **{f"f{number}": 0x6F + number for number in range(1, 13)},
            "numlock": 0x90,
            "delete": 0x2E,
            "del": 0x2E,
            **{f"numpad{digit}": 0x60 + digit for digit in range(10)},
            "+": 0x6B,
            "plus": 0x6B,
            "numpadadd": 0x6B,
            "-": 0x6D,
            "minus": 0x6D,
            "numpadsubtract": 0x6D,
            "*": 0x6A,
            "multiply": 0x6A,
            "numpadmultiply": 0x6A,
            "/": 0x6F,
            "divide": 0x6F,
            "numpaddivide": 0x6F,
        }
        if normalized in vk_map:
            return vk_map[normalized]
        if len(normalized) == 1 and normalized.isalpha():
            return ord(normalized.upper())
        if len(normalized) == 1 and normalized.isdigit():
            return ord(normalized)
        raise ControllerError("ACTION_EXECUTION_FAILED", f"unsupported key: {key}")


    def _enumerate_monitors(self) -> list[dict[str, int | bool | str]]:
        user32 = self._user32

        class RECT(ctypes.Structure):
            _fields_ = [("left", ctypes.c_long), ("top", ctypes.c_long), ("right", ctypes.c_long), ("bottom", ctypes.c_long)]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        monitors: list[dict[str, int | bool | str]] = []
        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        def _callback(hmonitor, _hdc, _lprect, _lparam):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            ok = user32.GetMonitorInfoW(hmonitor, ctypes.byref(info))
            if not ok:
                return True
            left = int(info.rcMonitor.left)
            top = int(info.rcMonitor.top)
            right = int(info.rcMonitor.right) - 1
            bottom = int(info.rcMonitor.bottom) - 1
            width = max(1, right - left + 1)
            height = max(1, bottom - top + 1)
            monitors.append({
                "left": left,
                "top": top,
                "right": right,
                "bottom": bottom,
                "width": width,
                "height": height,
                "isPrimary": bool(info.dwFlags & 1),
                "device": str(info.szDevice),
            })
            return True

        cb = monitor_enum_proc(_callback)
        user32.EnumDisplayMonitors(0, 0, cb, 0)
        return monitors

    def _monitor_dpi_scale(self, device_name: str) -> float:
        dpi = self._dpi_scale_from_system()
        if dpi is None:
            return 1.0
        return round(max(0.1, dpi), 3)

    def _dpi_scale_from_system(self) -> float | None:
        try:
            get_dpi_for_system = getattr(self._user32, "GetDpiForSystem", None)
            if get_dpi_for_system is None:
                return None
            dpi = int(get_dpi_for_system())
            if dpi <= 0:
                return None
            return float(dpi) / 96.0
        except Exception:
            return None
