from __future__ import annotations

import ctypes
import struct
import zlib
from ctypes import wintypes
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from typing import Any

from . import win32
from .errors import ControllerError

_user32 = ctypes.WinDLL("user32", use_last_error=True)
_gdi32 = ctypes.WinDLL("gdi32", use_last_error=True)

CAPTURE_DIR = Path(__file__).resolve().parents[1] / "runs" / "captures"

_PW_RENDERFULLCONTENT = 0x00000002
_BI_RGB = 0
_DIB_RGB_COLORS = 0
_PNG_SIGNATURE = b"\x89PNG\r\n\x1a\n"
_PNG_COLOR_TYPE_RGB = 2


class _BitmapInfoHeader(ctypes.Structure):
    _fields_ = [
        ("biSize", wintypes.DWORD),
        ("biWidth", wintypes.LONG),
        ("biHeight", wintypes.LONG),
        ("biPlanes", wintypes.WORD),
        ("biBitCount", wintypes.WORD),
        ("biCompression", wintypes.DWORD),
        ("biSizeImage", wintypes.DWORD),
        ("biXPelsPerMeter", wintypes.LONG),
        ("biYPelsPerMeter", wintypes.LONG),
        ("biClrUsed", wintypes.DWORD),
        ("biClrImportant", wintypes.DWORD),
    ]


_user32.GetDC.argtypes = [wintypes.HWND]
_user32.GetDC.restype = wintypes.HDC
_user32.ReleaseDC.argtypes = [wintypes.HWND, wintypes.HDC]
_user32.PrintWindow.argtypes = [wintypes.HWND, wintypes.HDC, wintypes.UINT]
_user32.PrintWindow.restype = wintypes.BOOL
_gdi32.CreateCompatibleDC.argtypes = [wintypes.HDC]
_gdi32.CreateCompatibleDC.restype = wintypes.HDC
_gdi32.CreateCompatibleBitmap.argtypes = [wintypes.HDC, ctypes.c_int, ctypes.c_int]
_gdi32.CreateCompatibleBitmap.restype = wintypes.HBITMAP
_gdi32.SelectObject.argtypes = [wintypes.HDC, wintypes.HGDIOBJ]
_gdi32.SelectObject.restype = wintypes.HGDIOBJ
_gdi32.GetDIBits.argtypes = [wintypes.HDC, wintypes.HBITMAP, wintypes.UINT, wintypes.UINT, ctypes.c_void_p, ctypes.c_void_p, wintypes.UINT]
_gdi32.GetDIBits.restype = ctypes.c_int
_gdi32.DeleteObject.argtypes = [wintypes.HGDIOBJ]
_gdi32.DeleteDC.argtypes = [wintypes.HDC]


@dataclass(frozen=True, slots=True)
class WindowPixels:
    hwnd: int
    width: int
    height: int
    rgb: bytes


def grab_window(hwnd: int) -> WindowPixels:
    _require_capturable(hwnd)
    window = win32.window_rect(hwnd)
    frame = win32.visible_frame(hwnd)
    bgra = _print_window(hwnd, window.width, window.height)
    crop = _intersection_within(window, frame)
    rgb = _cropped_rgb(bgra, window.width, crop)
    return WindowPixels(hwnd, crop.width, crop.height, rgb)


def save_png(pixels: WindowPixels) -> dict[str, Any]:
    encoded = encode_png(pixels.width, pixels.height, pixels.rgb)
    CAPTURE_DIR.mkdir(parents=True, exist_ok=True)
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S-%f")
    path = CAPTURE_DIR / f"window-{pixels.hwnd}-{stamp}.png"
    path.write_bytes(encoded)
    return {
        "path": str(path),
        "width": pixels.width,
        "height": pixels.height,
        "bytes": len(encoded),
        "uniform": is_uniform(pixels.rgb),
    }


def encode_png(width: int, height: int, rgb: bytes) -> bytes:
    stride = width * 3
    scanlines = b"".join(b"\x00" + rgb[row * stride:(row + 1) * stride] for row in range(height))
    header = struct.pack(">IIBBBBB", width, height, 8, _PNG_COLOR_TYPE_RGB, 0, 0, 0)
    compressed = zlib.compress(scanlines, 6)
    return _PNG_SIGNATURE + _png_chunk(b"IHDR", header) + _png_chunk(b"IDAT", compressed) + _png_chunk(b"IEND", b"")


def is_uniform(rgb: bytes) -> bool:
    first_pixel = rgb[:3]
    return rgb == first_pixel * (len(rgb) // 3)


def _png_chunk(kind: bytes, data: bytes) -> bytes:
    checksum = zlib.crc32(kind + data) & 0xFFFFFFFF
    return struct.pack(">I", len(data)) + kind + data + struct.pack(">I", checksum)


def _require_capturable(hwnd: int) -> None:
    if not win32.is_window(hwnd):
        raise ControllerError("WINDOW_NOT_FOUND", f"No window with hwnd {hwnd}.", {"hwnd": hwnd})
    if not win32.is_top_level(hwnd):
        raise ControllerError("INVALID_REQUEST", "The scope resolves to a child window; capture needs a top-level window.", {"hwnd": hwnd})
    if not win32.is_visible(hwnd) or win32.is_cloaked(hwnd):
        raise ControllerError("INVALID_REQUEST", "The window is hidden or cloaked, so it draws nothing to capture.", {"hwnd": hwnd})
    if win32.window_state(hwnd) == "minimized":
        raise ControllerError("INVALID_REQUEST", "The window is minimized, so it draws nothing to capture; set it to normal first.", {"hwnd": hwnd})


def _print_window(hwnd: int, width: int, height: int) -> bytes:
    if width <= 0 or height <= 0:
        raise ControllerError("CAPTURE_FAILED", "The window has no area to capture.", {"hwnd": hwnd, "width": width, "height": height})
    screen_dc = _user32.GetDC(None)
    memory_dc = _gdi32.CreateCompatibleDC(screen_dc)
    bitmap = _gdi32.CreateCompatibleBitmap(screen_dc, width, height)
    previous = _gdi32.SelectObject(memory_dc, bitmap)
    try:
        printed = _user32.PrintWindow(hwnd, memory_dc, _PW_RENDERFULLCONTENT)
        if not printed:
            raise ControllerError("CAPTURE_FAILED", "Windows could not draw the window into an image.", {"hwnd": hwnd, "win32_error": ctypes.get_last_error()})
        return _read_bitmap(memory_dc, bitmap, width, height)
    finally:
        _gdi32.SelectObject(memory_dc, previous)
        _gdi32.DeleteObject(bitmap)
        _gdi32.DeleteDC(memory_dc)
        _user32.ReleaseDC(None, screen_dc)


def _read_bitmap(memory_dc: int, bitmap: int, width: int, height: int) -> bytes:
    header = _BitmapInfoHeader()
    header.biSize = ctypes.sizeof(_BitmapInfoHeader)
    header.biWidth = width
    top_down_height = -height
    header.biHeight = top_down_height
    header.biPlanes = 1
    header.biBitCount = 32
    header.biCompression = _BI_RGB
    buffer = ctypes.create_string_buffer(width * height * 4)
    copied = _gdi32.GetDIBits(memory_dc, bitmap, 0, height, buffer, ctypes.byref(header), _DIB_RGB_COLORS)
    if copied != height:
        raise ControllerError("CAPTURE_FAILED", "Reading the captured image failed.", {"rows_copied": copied, "height": height})
    return buffer.raw


def _intersection_within(window: win32.Rect, frame: win32.Rect) -> win32.Rect:
    left = max(frame.left, window.left) - window.left
    top = max(frame.top, window.top) - window.top
    right = min(frame.right, window.right) - window.left
    bottom = min(frame.bottom, window.bottom) - window.top
    if right <= left or bottom <= top:
        return win32.Rect(0, 0, window.width, window.height)
    return win32.Rect(left, top, right, bottom)


def _cropped_rgb(bgra: bytes, full_width: int, crop: win32.Rect) -> bytes:
    rows = []
    for row in range(crop.top, crop.bottom):
        start = (row * full_width + crop.left) * 4
        end = (row * full_width + crop.right) * 4
        rows.append(bgra[start:end])
    cropped_bgra = b"".join(rows)
    rgb = bytearray(len(cropped_bgra) // 4 * 3)
    rgb[0::3] = cropped_bgra[2::4]
    rgb[1::3] = cropped_bgra[1::4]
    rgb[2::3] = cropped_bgra[0::4]
    return bytes(rgb)
