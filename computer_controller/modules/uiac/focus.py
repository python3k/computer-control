from __future__ import annotations

import ctypes
import time
from ctypes import wintypes
from typing import Any

from .elements import identity_of
from .errors import ControllerError

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

_SW_RESTORE = 9
_FOCUS_READ_ATTEMPTS = 10
_FOCUS_READ_INTERVAL_S = 0.05

_user32.GetForegroundWindow.restype = wintypes.HWND
_user32.SetForegroundWindow.argtypes = [wintypes.HWND]
_user32.SetForegroundWindow.restype = wintypes.BOOL
_user32.BringWindowToTop.argtypes = [wintypes.HWND]
_user32.BringWindowToTop.restype = wintypes.BOOL
_user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
_user32.IsIconic.argtypes = [wintypes.HWND]
_user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
_user32.GetWindowThreadProcessId.restype = wintypes.DWORD
_user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]
_user32.AttachThreadInput.restype = wintypes.BOOL
_kernel32.GetCurrentThreadId.restype = wintypes.DWORD


def foreground_window() -> int:
    return int(_user32.GetForegroundWindow() or 0)


def bring_to_front(hwnd: int) -> dict[str, Any]:
    previous = foreground_window()
    if previous == hwnd:
        return {"in_front": True, "changed": False}
    if _user32.IsIconic(hwnd):
        _user32.ShowWindow(hwnd, _SW_RESTORE)
    _activate_sharing_input_with(previous, hwnd)
    in_front = foreground_window() == hwnd
    if not in_front:
        raise ControllerError(
            "FOCUS_REFUSED",
            "Windows did not bring the window to the front (its foreground lock can refuse a background process).",
            {"hwnd": hwnd, "foreground_hwnd": foreground_window()},
        )
    return {"in_front": True, "changed": True, "previous_foreground_hwnd": previous}


def focus_element(control: Any) -> dict[str, Any]:
    if not control.IsKeyboardFocusable:
        raise ControllerError("INVALID_REQUEST", "The element cannot take keyboard focus.", {"element": identity_of(control)})
    accepted = control.SetFocus()
    has_focus = _read_keyboard_focus(control)
    return {"has_keyboard_focus": has_focus, "accepted": accepted}


def _read_keyboard_focus(control: Any) -> bool:
    for _ in range(_FOCUS_READ_ATTEMPTS):
        if control.HasKeyboardFocus:
            return True
        time.sleep(_FOCUS_READ_INTERVAL_S)
    return bool(control.HasKeyboardFocus)


def _activate_sharing_input_with(foreground: int, hwnd: int) -> None:
    # Windows lets only the thread that owns the foreground input change it; sharing that input for the
    # duration of the call is the documented way for another process to hand the foreground over.
    own_thread = _kernel32.GetCurrentThreadId()
    foreground_thread = _user32.GetWindowThreadProcessId(foreground, None) if foreground else 0
    shares_input = foreground_thread != 0 and foreground_thread != own_thread
    attached = shares_input and bool(_user32.AttachThreadInput(own_thread, foreground_thread, True))
    try:
        _user32.BringWindowToTop(hwnd)
        _user32.SetForegroundWindow(hwnd)
    finally:
        if attached:
            _user32.AttachThreadInput(own_thread, foreground_thread, False)
