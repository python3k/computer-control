"""A plain top-level window in its own process, shown without activation, for the window-management tests.

Usage: python window_app.py TITLE LEFT TOP WIDTH HEIGHT [--maximized]
Prints the window handle on the first line of stdout, then runs until the window is closed (WM_CLOSE).
"""
from __future__ import annotations

import ctypes
import sys
from ctypes import wintypes

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_kernel32 = ctypes.WinDLL("kernel32")

_PER_MONITOR_AWARE_V2 = ctypes.c_void_p(-4)
_WS_OVERLAPPEDWINDOW = 0x00CF0000
_WS_MAXIMIZE = 0x01000000
_SW_SHOWNOACTIVATE = 4
_SW_SHOWNA = 8
_WM_DESTROY = 0x0002
_WM_DPICHANGED = 0x02E0
_SWP_NOZORDER_NOACTIVATE = 0x0014
_COLOR_WINDOW_BRUSH = 6

_WindowProc = ctypes.WINFUNCTYPE(ctypes.c_ssize_t, wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM)


class _WindowClass(ctypes.Structure):
    _fields_ = [
        ("style", wintypes.UINT),
        ("lpfnWndProc", _WindowProc),
        ("cbClsExtra", ctypes.c_int),
        ("cbWndExtra", ctypes.c_int),
        ("hInstance", wintypes.HINSTANCE),
        ("hIcon", wintypes.HICON),
        ("hCursor", wintypes.HANDLE),
        ("hbrBackground", wintypes.HBRUSH),
        ("lpszMenuName", wintypes.LPCWSTR),
        ("lpszClassName", wintypes.LPCWSTR),
    ]


_user32.DefWindowProcW.argtypes = [wintypes.HWND, wintypes.UINT, wintypes.WPARAM, wintypes.LPARAM]
_user32.DefWindowProcW.restype = ctypes.c_ssize_t
_user32.CreateWindowExW.argtypes = [
    wintypes.DWORD, wintypes.LPCWSTR, wintypes.LPCWSTR, wintypes.DWORD,
    ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int,
    wintypes.HWND, wintypes.HMENU, wintypes.HINSTANCE, wintypes.LPVOID,
]
_user32.CreateWindowExW.restype = wintypes.HWND
_user32.SetWindowPos.argtypes = [wintypes.HWND, wintypes.HWND, ctypes.c_int, ctypes.c_int, ctypes.c_int, ctypes.c_int, wintypes.UINT]


def _window_procedure(hwnd: int, message: int, wparam: int, lparam: int) -> int:
    if message == _WM_DESTROY:
        _user32.PostQuitMessage(0)
        return 0
    if message == _WM_DPICHANGED:
        suggested = ctypes.cast(lparam, ctypes.POINTER(wintypes.RECT)).contents
        _user32.SetWindowPos(hwnd, None, suggested.left, suggested.top, suggested.right - suggested.left, suggested.bottom - suggested.top, _SWP_NOZORDER_NOACTIVATE)
        return 0
    return _user32.DefWindowProcW(hwnd, message, wparam, lparam)


def main() -> None:
    title = sys.argv[1]
    left, top, width, height = (int(value) for value in sys.argv[2:6])
    maximized = "--maximized" in sys.argv[6:]
    _user32.SetProcessDpiAwarenessContext(_PER_MONITOR_AWARE_V2)
    procedure = _WindowProc(_window_procedure)
    instance = _kernel32.GetModuleHandleW(None)
    window_class = _WindowClass(lpfnWndProc=procedure, hInstance=instance, lpszClassName="UiacTestWindow", hbrBackground=_COLOR_WINDOW_BRUSH)
    _user32.RegisterClassW(ctypes.byref(window_class))
    style = _WS_OVERLAPPEDWINDOW | (_WS_MAXIMIZE if maximized else 0)
    hwnd = _user32.CreateWindowExW(0, "UiacTestWindow", title, style, left, top, width, height, None, None, instance, None)
    _user32.ShowWindow(hwnd, _SW_SHOWNA if maximized else _SW_SHOWNOACTIVATE)
    print(hwnd, flush=True)
    message = wintypes.MSG()
    while _user32.GetMessageW(ctypes.byref(message), None, 0, 0) > 0:
        _user32.TranslateMessage(ctypes.byref(message))
        _user32.DispatchMessageW(ctypes.byref(message))


if __name__ == "__main__":
    main()
