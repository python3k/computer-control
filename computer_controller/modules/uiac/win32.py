from __future__ import annotations

import ctypes
from ctypes import wintypes
from dataclasses import dataclass

from .errors import ControllerError

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
_advapi32 = ctypes.WinDLL("advapi32", use_last_error=True)
_dwmapi = ctypes.WinDLL("dwmapi")
_shcore = ctypes.WinDLL("shcore")

SW_SHOWMAXIMIZED = 3
SW_SHOWNOACTIVATE = 4
SW_SHOWMINNOACTIVE = 7
SW_SHOWNA = 8
NON_ACTIVATING_SHOW_COMMANDS = frozenset({SW_SHOWNOACTIVATE, SW_SHOWMINNOACTIVE, SW_SHOWNA})
ALLOWED_SHOW_COMMANDS = NON_ACTIVATING_SHOW_COMMANDS | frozenset({SW_SHOWMAXIMIZED})

SWP_NOSIZE = 0x0001
SWP_NOMOVE = 0x0002
SWP_NOZORDER = 0x0004
SWP_NOACTIVATE = 0x0010
SWP_FRAMECHANGED = 0x0020
SWP_NOOWNERZORDER = 0x0200
_SWP_ALWAYS = SWP_NOZORDER | SWP_NOACTIVATE | SWP_NOOWNERZORDER

WPF_RESTORETOMAXIMIZED = 0x0002

_GA_ROOT = 2
_GWL_STYLE = -16
_GWL_EXSTYLE = -20
_WS_MAXIMIZE = 0x01000000
_WS_EX_TOOLWINDOW = 0x00000080
_MONITOR_DEFAULTTONULL = 0
_MONITOR_DEFAULTTONEAREST = 2
_MDT_EFFECTIVE_DPI = 0
_DWMWA_EXTENDED_FRAME_BOUNDS = 9
_DWMWA_CLOAKED = 14
_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_TOKEN_QUERY = 0x0008
_TOKEN_INTEGRITY_LEVEL = 25
_ERROR_ACCESS_DENIED = 5
_ERROR_INVALID_WINDOW_HANDLE = 1400
_DEFAULT_DPI = 96


@dataclass(frozen=True, slots=True)
class Rect:
    left: int
    top: int
    right: int
    bottom: int

    @property
    def width(self) -> int:
        return self.right - self.left

    @property
    def height(self) -> int:
        return self.bottom - self.top

    def moved_to(self, left: int, top: int) -> Rect:
        return Rect(left, top, left + self.width, top + self.height)

    def shifted(self, dx: int, dy: int) -> Rect:
        return Rect(self.left + dx, self.top + dy, self.right + dx, self.bottom + dy)

    def to_payload(self) -> dict[str, int]:
        return {"left": self.left, "top": self.top, "right": self.right, "bottom": self.bottom}

    def to_native(self) -> wintypes.RECT:
        return wintypes.RECT(self.left, self.top, self.right, self.bottom)

    @classmethod
    def of(cls, native: wintypes.RECT) -> Rect:
        return cls(native.left, native.top, native.right, native.bottom)


class WindowPlacement(ctypes.Structure):
    _fields_ = [
        ("length", wintypes.UINT),
        ("flags", wintypes.UINT),
        ("showCmd", wintypes.UINT),
        ("ptMinPosition", wintypes.POINT),
        ("ptMaxPosition", wintypes.POINT),
        ("rcNormalPosition", wintypes.RECT),
    ]


class _MonitorInfoEx(ctypes.Structure):
    _fields_ = [
        ("cbSize", wintypes.DWORD),
        ("rcMonitor", wintypes.RECT),
        ("rcWork", wintypes.RECT),
        ("dwFlags", wintypes.DWORD),
        ("szDevice", wintypes.WCHAR * 32),
    ]


_MonitorEnumProc = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HMONITOR, wintypes.HDC, ctypes.POINTER(wintypes.RECT), wintypes.LPARAM)

_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]
_user32.SetWindowPos.restype = wintypes.BOOL
_user32.SetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WindowPlacement)]
_user32.SetWindowPlacement.restype = wintypes.BOOL
_user32.GetWindowPlacement.argtypes = [wintypes.HWND, ctypes.POINTER(WindowPlacement)]
_user32.GetWindowPlacement.restype = wintypes.BOOL
_user32.GetWindowRect.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.RECT)]
_user32.IsWindow.argtypes = [wintypes.HWND]
_user32.IsWindowVisible.argtypes = [wintypes.HWND]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.IsZoomed.argtypes = [wintypes.HWND]
_user32.IsHungAppWindow.argtypes = [wintypes.HWND]
_user32.GetAncestor.argtypes = [wintypes.HWND, wintypes.UINT]
_user32.GetAncestor.restype = wintypes.HWND
_user32.GetClassNameW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowTextW.argtypes = [wintypes.HWND, wintypes.LPWSTR, ctypes.c_int]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.GetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetWindowLongPtrW.argtypes = [wintypes.HWND, ctypes.c_int, ctypes.c_ssize_t]
_user32.SetWindowLongPtrW.restype = ctypes.c_ssize_t
_user32.SetProcessDpiAwarenessContext.argtypes = [ctypes.c_void_p]
_user32.SetProcessDpiAwarenessContext.restype = wintypes.BOOL
_user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
_user32.MonitorFromWindow.restype = wintypes.HMONITOR
_user32.MonitorFromRect.argtypes = [ctypes.POINTER(wintypes.RECT), wintypes.DWORD]
_user32.MonitorFromRect.restype = wintypes.HMONITOR
_user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(_MonitorInfoEx)]
_user32.EnumDisplayMonitors.argtypes = [wintypes.HDC, ctypes.POINTER(wintypes.RECT), _MonitorEnumProc, wintypes.LPARAM]
_shcore.GetDpiForMonitor.argtypes = [wintypes.HMONITOR, ctypes.c_int, ctypes.POINTER(wintypes.UINT), ctypes.POINTER(wintypes.UINT)]
_dwmapi.DwmGetWindowAttribute.argtypes = [wintypes.HWND, wintypes.DWORD, ctypes.c_void_p, wintypes.DWORD]
_kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
_kernel32.OpenProcess.restype = wintypes.HANDLE
_kernel32.CloseHandle.argtypes = [wintypes.HANDLE]
_kernel32.GetCurrentProcess.restype = wintypes.HANDLE
_advapi32.OpenProcessToken.argtypes = [wintypes.HANDLE, wintypes.DWORD, ctypes.POINTER(wintypes.HANDLE)]
_advapi32.GetTokenInformation.argtypes = [wintypes.HANDLE, ctypes.c_int, ctypes.c_void_p, wintypes.DWORD, ctypes.POINTER(wintypes.DWORD)]
_advapi32.GetSidSubAuthorityCount.argtypes = [ctypes.c_void_p]
_advapi32.GetSidSubAuthorityCount.restype = ctypes.POINTER(ctypes.c_ubyte)
_advapi32.GetSidSubAuthority.argtypes = [ctypes.c_void_p, wintypes.DWORD]
_advapi32.GetSidSubAuthority.restype = ctypes.POINTER(wintypes.DWORD)


def enable_per_monitor_dpi_awareness() -> None:
    _user32.SetProcessDpiAwarenessContext(_PER_MONITOR_AWARE_V2)


def set_window_pos(hwnd: int, left: int, top: int, width: int | None = None, height: int | None = None, frame_changed: bool = False) -> None:
    flags = _SWP_ALWAYS | (SWP_FRAMECHANGED if frame_changed else 0)
    if width is None or height is None:
        flags |= SWP_NOSIZE
        width, height = 0, 0
    succeeded = _user32.SetWindowPos(hwnd, None, left, top, width, height, flags)
    if not succeeded:
        raise _win32_failure("SetWindowPos", hwnd)


def maximize_without_activate(hwnd: int, maximized_rect: Rect) -> None:
    style = _user32.GetWindowLongPtrW(hwnd, _GWL_STYLE)
    _user32.SetWindowLongPtrW(hwnd, _GWL_STYLE, style | _WS_MAXIMIZE)
    set_window_pos(
        hwnd,
        maximized_rect.left,
        maximized_rect.top,
        maximized_rect.width,
        maximized_rect.height,
        frame_changed=True,
    )


def set_placement(hwnd: int, placement: WindowPlacement, show_command: int) -> None:
    if show_command not in ALLOWED_SHOW_COMMANDS:
        raise ValueError(f"Show command {show_command} is not in ALLOWED_SHOW_COMMANDS.")
    placement.length = ctypes.sizeof(WindowPlacement)
    placement.showCmd = show_command
    succeeded = _user32.SetWindowPlacement(hwnd, ctypes.byref(placement))
    if not succeeded:
        raise _win32_failure("SetWindowPlacement", hwnd)


def read_placement(hwnd: int) -> WindowPlacement:
    placement = WindowPlacement(length=ctypes.sizeof(WindowPlacement))
    if not _user32.GetWindowPlacement(hwnd, ctypes.byref(placement)):
        raise _win32_failure("GetWindowPlacement", hwnd)
    return placement


def window_rect(hwnd: int) -> Rect:
    native = wintypes.RECT()
    if not _user32.GetWindowRect(hwnd, ctypes.byref(native)):
        raise _win32_failure("GetWindowRect", hwnd)
    return Rect.of(native)


def visible_frame(hwnd: int) -> Rect:
    native = wintypes.RECT()
    result = _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_EXTENDED_FRAME_BOUNDS, ctypes.byref(native), ctypes.sizeof(native))
    if result != 0:
        return window_rect(hwnd)
    return Rect.of(native)


def is_window(hwnd: int) -> bool:
    return bool(_user32.IsWindow(hwnd))


def top_level_window_at(x: int, y: int) -> int:
    hwnd = _user32.WindowFromPoint(wintypes.POINT(x, y))
    if not hwnd:
        return 0
    return int(_user32.GetAncestor(hwnd, _GA_ROOT) or 0)


def is_top_level(hwnd: int) -> bool:
    return _user32.GetAncestor(hwnd, _GA_ROOT) == hwnd


def is_visible(hwnd: int) -> bool:
    return bool(_user32.IsWindowVisible(hwnd))


def is_cloaked(hwnd: int) -> bool:
    cloaked = wintypes.DWORD(0)
    result = _dwmapi.DwmGetWindowAttribute(hwnd, _DWMWA_CLOAKED, ctypes.byref(cloaked), ctypes.sizeof(cloaked))
    return result == 0 and bool(cloaked.value)


def is_hung(hwnd: int) -> bool:
    return bool(_user32.IsHungAppWindow(hwnd))


def window_state(hwnd: int) -> str:
    if _user32.IsIconic(hwnd):
        return "minimized"
    if _user32.IsZoomed(hwnd):
        return "maximized"
    return "normal"


def class_name(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(256)
    _user32.GetClassNameW(hwnd, buffer, len(buffer))
    return buffer.value


def window_title(hwnd: int) -> str:
    buffer = ctypes.create_unicode_buffer(512)
    _user32.GetWindowTextW(hwnd, buffer, len(buffer))
    return buffer.value


def process_id_of(hwnd: int) -> int:
    process_id = wintypes.DWORD()
    _user32.GetWindowThreadProcessId(hwnd, ctypes.byref(process_id))
    return process_id.value


def uses_workspace_coordinates(hwnd: int) -> bool:
    extended_style = _user32.GetWindowLongPtrW(hwnd, _GWL_EXSTYLE)
    return not extended_style & _WS_EX_TOOLWINDOW


def monitor_handle_of_window(hwnd: int) -> int:
    return _user32.MonitorFromWindow(hwnd, _MONITOR_DEFAULTTONEAREST) or 0


def monitor_handle_of_rect(rect: Rect, nearest: bool = True) -> int:
    native = rect.to_native()
    fallback = _MONITOR_DEFAULTTONEAREST if nearest else _MONITOR_DEFAULTTONULL
    return _user32.MonitorFromRect(ctypes.byref(native), fallback) or 0


@dataclass(frozen=True, slots=True)
class MonitorInfo:
    handle: int
    device: str
    primary: bool
    rect: Rect
    work_area: Rect
    dpi: int


def enumerate_monitors() -> list[MonitorInfo]:
    handles: list[int] = []

    def collect(handle: int, device_context: int, clip: object, data: int) -> bool:
        handles.append(handle)
        return True

    callback = _MonitorEnumProc(collect)
    _user32.EnumDisplayMonitors(None, None, callback, 0)
    return [monitor_info(handle) for handle in handles]


def monitor_info(handle: int) -> MonitorInfo:
    info = _MonitorInfoEx(cbSize=ctypes.sizeof(_MonitorInfoEx))
    _user32.GetMonitorInfoW(handle, ctypes.byref(info))
    dpi_x = wintypes.UINT(_DEFAULT_DPI)
    dpi_y = wintypes.UINT(_DEFAULT_DPI)
    _shcore.GetDpiForMonitor(handle, _MDT_EFFECTIVE_DPI, ctypes.byref(dpi_x), ctypes.byref(dpi_y))
    return MonitorInfo(
        handle=handle,
        device=info.szDevice,
        primary=bool(info.dwFlags & 1),
        rect=Rect.of(info.rcMonitor),
        work_area=Rect.of(info.rcWork),
        dpi=dpi_x.value,
    )


def integrity_level_of_process(process_id: int | None) -> int | None:
    if process_id is None:
        return _integrity_level_of_handle(_kernel32.GetCurrentProcess())
    handle = _kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
    if not handle:
        return None
    try:
        return _integrity_level_of_handle(handle)
    finally:
        _kernel32.CloseHandle(handle)


def _integrity_level_of_handle(process_handle: int) -> int | None:
    token = wintypes.HANDLE()
    if not _advapi32.OpenProcessToken(process_handle, _TOKEN_QUERY, ctypes.byref(token)):
        return None
    try:
        size = wintypes.DWORD()
        _advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, None, 0, ctypes.byref(size))
        buffer = ctypes.create_string_buffer(size.value)
        if not _advapi32.GetTokenInformation(token, _TOKEN_INTEGRITY_LEVEL, buffer, size, ctypes.byref(size)):
            return None
        sid = ctypes.cast(buffer, ctypes.POINTER(ctypes.c_void_p))[0]
        sub_authority_count = _advapi32.GetSidSubAuthorityCount(sid)[0]
        return _advapi32.GetSidSubAuthority(sid, sub_authority_count - 1)[0]
    finally:
        _kernel32.CloseHandle(token)


def _win32_failure(function_name: str, hwnd: int) -> ControllerError:
    error_code = ctypes.get_last_error()
    details = {"hwnd": hwnd, "function": function_name, "win32_error": error_code}
    if error_code == _ERROR_ACCESS_DENIED:
        return ControllerError("ACCESS_DENIED", f"{function_name} was refused for this window (access denied, likely an elevated process).", details)
    if error_code == _ERROR_INVALID_WINDOW_HANDLE:
        return ControllerError("WINDOW_NOT_FOUND", f"Window {hwnd} disappeared while it was being changed.", details)
    return ControllerError("CONTROLLER_INTERNAL_ERROR", f"{function_name} failed with Windows error {error_code}.", details)
