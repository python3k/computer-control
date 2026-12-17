"""Desktop capture primitives based on MSS."""

from __future__ import annotations

import hashlib
import re
import os
import platform
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from .models import EnvResponse, MonitorEnv, OverlayRequest, Region, VirtualScreen

try:
    import mss  # type: ignore[import-not-found]
    import mss.tools as mss_tools  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - runtime import guard
    mss = None
    mss_tools = None

try:
    from PIL import Image, ImageDraw  # type: ignore[import-not-found]
except Exception:  # pragma: no cover - runtime import guard
    Image = None
    ImageDraw = None

WINDOWS_RESERVED_BASENAMES = {
    "CON",
    "PRN",
    "AUX",
    "NUL",
    "COM1",
    "COM2",
    "COM3",
    "COM4",
    "COM5",
    "COM6",
    "COM7",
    "COM8",
    "COM9",
    "LPT1",
    "LPT2",
    "LPT3",
    "LPT4",
    "LPT5",
    "LPT6",
    "LPT7",
    "LPT8",
    "LPT9",
}


def _timestamp_iso_utc() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def _cursor_overlay_enabled() -> bool:
    # VI Phase 1 diagnostics default-off unless requested by env/request.
    return os.getenv("SNAPSHOTTER_DRAW_CURSOR", "0").strip().lower() not in {"0", "false", "no"}


def _resolve_draw_cursor(requested: bool | None) -> bool:
    if requested is not None:
        return requested
    return _cursor_overlay_enabled()


def _get_cursor_pos() -> tuple[int, int] | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import ctypes

        class POINT(ctypes.Structure):
            _fields_ = [("x", ctypes.c_long), ("y", ctypes.c_long)]

        p = POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(p)) == 0:
            return None
        return int(p.x), int(p.y)
    except Exception:
        return None


def _overlay_cursor_marker(
    rgb: bytes, width: int, height: int, target_left: int, target_top: int
) -> bytes:
    cursor = _get_cursor_pos()
    if cursor is None:
        return rgb
    cx = cursor[0] - int(target_left)
    cy = cursor[1] - int(target_top)
    if cx < 0 or cy < 0 or cx >= width or cy >= height:
        return rgb

    data = bytearray(rgb)
    # Draw a compact high-contrast crosshair around cursor location.
    # White border with red core improves visibility on light and dark backgrounds.
    for dy in range(-8, 9):
        y = cy + dy
        if 0 <= y < height:
            for dx in (-1, 0, 1):
                x = cx + dx
                if 0 <= x < width:
                    i = (y * width + x) * 3
                    data[i] = 255
                    data[i + 1] = 0
                    data[i + 2] = 0
            for dx in (-2, 2):
                x = cx + dx
                if 0 <= x < width:
                    i = (y * width + x) * 3
                    data[i] = 255
                    data[i + 1] = 255
                    data[i + 2] = 255
    for dx in range(-8, 9):
        x = cx + dx
        if 0 <= x < width:
            for dy in (-1, 0, 1):
                y = cy + dy
                if 0 <= y < height:
                    i = (y * width + x) * 3
                    data[i] = 255
                    data[i + 1] = 0
                    data[i + 2] = 0
            for dy in (-2, 2):
                y = cy + dy
                if 0 <= y < height:
                    i = (y * width + x) * 3
                    data[i] = 255
                    data[i + 1] = 255
                    data[i + 2] = 255
    return bytes(data)


def _overlay_debug_primitives(
    rgb: bytes,
    width: int,
    height: int,
    target_left: int,
    target_top: int,
    overlay: OverlayRequest,
) -> bytes:
    if Image is None or ImageDraw is None:
        raise RuntimeError("pillow is required for overlay rendering")

    image = Image.frombytes("RGB", (width, height), rgb)
    draw = ImageDraw.Draw(image)

    for point in overlay.points:
        px = point.x - int(target_left)
        py = point.y - int(target_top)
        draw.line((px - 8, py, px + 8, py), fill=(255, 235, 59), width=2)
        draw.line((px, py - 8, px, py + 8), fill=(255, 235, 59), width=2)
        if point.label:
            draw.text((px + 10, py + 2), point.label, fill=(255, 235, 59))

    for rect in overlay.rects:
        left = rect.x - int(target_left)
        top = rect.y - int(target_top)
        right = left + rect.w
        bottom = top + rect.h
        draw.rectangle((left, top, right, bottom), outline=(0, 255, 255), width=2)
        if rect.label:
            draw.text((left + 2, max(0, top - 14)), rect.label, fill=(0, 255, 255))

    return image.tobytes()


def _normalize_dpi_scale(value: Any) -> float:
    try:
        return round(float(value), 3)
    except Exception:
        return 1.0


def _system_dpi_scale() -> float | None:
    if platform.system().lower() != "windows":
        return None
    try:
        import ctypes

        get_dpi_for_system = getattr(ctypes.windll.user32, "GetDpiForSystem", None)
        if get_dpi_for_system is None:
            return None
        dpi = int(get_dpi_for_system())
        if dpi <= 0:
            return None
        return _normalize_dpi_scale(float(dpi) / 96.0)
    except Exception:
        return None


def _extract_dpi_scale(raw_monitor: dict[str, Any], fallback_scale: float | None = None) -> float:
    for key in ("dpiScale", "dpi_scale", "scale"):
        if key in raw_monitor:
            return _normalize_dpi_scale(raw_monitor.get(key))
    if fallback_scale is not None:
        return _normalize_dpi_scale(fallback_scale)
    return 1.0


def _windows_monitor_identity_map() -> dict[tuple[int, int, int, int], tuple[str, bool]]:
    if platform.system().lower() != "windows":
        return {}
    try:
        import ctypes
        from ctypes import wintypes

        class RECT(ctypes.Structure):
            _fields_ = [
                ("left", wintypes.LONG),
                ("top", wintypes.LONG),
                ("right", wintypes.LONG),
                ("bottom", wintypes.LONG),
            ]

        class MONITORINFOEXW(ctypes.Structure):
            _fields_ = [
                ("cbSize", wintypes.DWORD),
                ("rcMonitor", RECT),
                ("rcWork", RECT),
                ("dwFlags", wintypes.DWORD),
                ("szDevice", wintypes.WCHAR * 32),
            ]

        class DISPLAY_DEVICEW(ctypes.Structure):
            _fields_ = [
                ("cb", wintypes.DWORD),
                ("DeviceName", wintypes.WCHAR * 32),
                ("DeviceString", wintypes.WCHAR * 128),
                ("StateFlags", wintypes.DWORD),
                ("DeviceID", wintypes.WCHAR * 128),
                ("DeviceKey", wintypes.WCHAR * 128),
            ]

        mapping: dict[tuple[int, int, int, int], tuple[str, bool]] = {}
        user32 = ctypes.windll.user32

        monitor_enum_proc = ctypes.WINFUNCTYPE(
            wintypes.BOOL,
            wintypes.HMONITOR,
            wintypes.HDC,
            ctypes.POINTER(RECT),
            wintypes.LPARAM,
        )

        def _callback(h_monitor, _hdc, _rc_monitor, _lparam):
            info = MONITORINFOEXW()
            info.cbSize = ctypes.sizeof(MONITORINFOEXW)
            if not user32.GetMonitorInfoW(h_monitor, ctypes.byref(info)):
                return True

            dd = DISPLAY_DEVICEW()
            dd.cb = ctypes.sizeof(DISPLAY_DEVICEW)
            device_name = info.szDevice
            stable_id = device_name
            if user32.EnumDisplayDevicesW(device_name, 0, ctypes.byref(dd), 0):
                stable_id = dd.DeviceName or device_name
            stable_id = re.sub(r"\\Monitor\d+$", "", str(stable_id), flags=re.IGNORECASE)

            key = (
                int(info.rcMonitor.left),
                int(info.rcMonitor.top),
                int(info.rcMonitor.right - info.rcMonitor.left),
                int(info.rcMonitor.bottom - info.rcMonitor.top),
            )
            mapping[key] = (str(stable_id).strip(), bool(info.dwFlags & 1))
            return True

        user32.EnumDisplayMonitors(0, 0, monitor_enum_proc(_callback), 0)
        return mapping
    except Exception:
        return {}


def _extract_stable_device_id(
    raw_monitor: dict[str, Any],
    ordinal: int,
    windows_identity_map: dict[tuple[int, int, int, int], tuple[str, bool]],
    geometry_key: tuple[int, int, int, int],
) -> str:
    for key in (
        "stableDeviceId",
        "stable_device_id",
        "deviceId",
        "device_id",
        "device",
        "name",
        "display",
    ):
        value = raw_monitor.get(key)
        if isinstance(value, str) and value.strip():
            return value.strip()

    windows_meta = windows_identity_map.get(geometry_key)
    if windows_meta and windows_meta[0]:
        return windows_meta[0]

    return f"unknown-{ordinal}"


def _build_virtual_screen(raw_monitors: list[dict[str, Any]]) -> VirtualScreen:
    if raw_monitors and all(k in raw_monitors[0] for k in ("left", "top", "width", "height")):
        return VirtualScreen(
            x=int(raw_monitors[0]["left"]),
            y=int(raw_monitors[0]["top"]),
            w=int(raw_monitors[0]["width"]),
            h=int(raw_monitors[0]["height"]),
        )

    displays = raw_monitors[1:]
    if not displays:
        return VirtualScreen(x=0, y=0, w=0, h=0)

    min_x = min(int(m["left"]) for m in displays)
    min_y = min(int(m["top"]) for m in displays)
    max_x = max(int(m["left"]) + int(m["width"]) for m in displays)
    max_y = max(int(m["top"]) + int(m["height"]) for m in displays)
    return VirtualScreen(x=min_x, y=min_y, w=max_x - min_x, h=max_y - min_y)


def derive_coord_frame_id(virtual_screen: VirtualScreen, monitors: list[MonitorEnv]) -> str:
    sorted_monitors = sorted(
        monitors,
        key=lambda m: (m.x, m.y, m.w, m.h, m.stableDeviceId),
    )
    monitors_canonical = ",".join(
        f"{m.stableDeviceId}:{m.x}:{m.y}:{m.w}:{m.h}:{m.dpiScale:.3f}:{str(m.isPrimary).lower()}"
        for m in sorted_monitors
    )
    canonical = (
        f"{virtual_screen.x}|{virtual_screen.y}|{virtual_screen.w}|{virtual_screen.h}|"
        f"{len(monitors)}|{monitors_canonical}"
    )
    digest = hashlib.sha256(canonical.encode("utf-8")).hexdigest()
    return f"vdesk-{digest}"


def get_environment_profile() -> EnvResponse:
    if mss is None:
        raise RuntimeError("mss is not installed")

    with mss.mss() as sct:
        raw_monitors: list[dict[str, Any]] = sct.monitors

    virtual_screen = _build_virtual_screen(raw_monitors)
    windows_identity_map = _windows_monitor_identity_map()
    fallback_dpi_scale = _system_dpi_scale()
    monitors: list[MonitorEnv] = []

    for ordinal, raw in enumerate(raw_monitors[1:], start=1):
        x = int(raw["left"])
        y = int(raw["top"])
        w = int(raw["width"])
        h = int(raw["height"])
        key = (x, y, w, h)
        stable_device_id = _extract_stable_device_id(raw, ordinal, windows_identity_map, key)
        windows_meta = windows_identity_map.get(key)
        is_primary = bool(windows_meta[1]) if windows_meta is not None else (ordinal == 1)
        monitors.append(
            MonitorEnv(
                id=ordinal,
                stableDeviceId=stable_device_id,
                x=x,
                y=y,
                w=w,
                h=h,
                dpiScale=_extract_dpi_scale(raw, fallback_scale=fallback_dpi_scale),
                isPrimary=is_primary,
            )
        )

    identity_confidence = (
        "low" if any(m.stableDeviceId.startswith("unknown-") for m in monitors) else "high"
    )

    return EnvResponse(
        coordFrameId=derive_coord_frame_id(virtual_screen, monitors),
        identityConfidence=identity_confidence,
        virtualScreen=virtual_screen,
        monitors=monitors,
        timestamp=_timestamp_iso_utc(),
    )


def default_filename() -> str:
    timestamp = datetime.now().strftime("%Y-%m-%d_%H-%M-%S.%f")[:-3]
    return f"desktop_{timestamp}.png"


def ensure_outdir(outdir: Path) -> None:
    if outdir.exists() and not outdir.is_dir():
        raise SystemExit(f"ERROR: outdir exists but is not a directory: {outdir}")
    outdir.mkdir(parents=True, exist_ok=True)


def normalize_filename(name: str) -> str:
    import re

    filename = (name.strip() or default_filename()).strip()
    if not filename.lower().endswith(".png"):
        filename = f"{filename}.png"

    if Path(filename).name != filename or Path(filename).is_absolute():
        raise SystemExit("ERROR: --name must be a plain filename, not a path.")
    if filename in {".", ".."}:
        raise SystemExit("ERROR: invalid --name.")
    if re.search(r"[<>:\"/\\|?*\x00-\x1f]", filename):
        raise SystemExit("ERROR: --name contains characters invalid on common filesystems.")
    if filename.rstrip(" .") != filename:
        raise SystemExit("ERROR: --name cannot end with a space or dot.")
    if os.name == "nt" and Path(filename).stem.upper() in WINDOWS_RESERVED_BASENAMES:
        raise SystemExit("ERROR: --name uses a reserved Windows filename.")
    return filename


def build_outpath(outdir: Path, filename: str) -> Path:
    outpath = (outdir / filename).resolve()
    try:
        outpath.relative_to(outdir)
    except ValueError as exc:
        raise SystemExit("ERROR: --name escapes --outdir; choose a plain filename.") from exc
    return outpath


def _resize_if_needed(
    rgb: bytes, size: tuple[int, int], max_width: int | None
) -> tuple[bytes, tuple[int, int]]:
    width, height = size
    if max_width is None or width <= max_width:
        return rgb, size
    if Image is None:
        raise RuntimeError("pillow is required for maxWidth resizing")

    image = Image.frombytes("RGB", size, rgb)
    resized_height = int((height * max_width) / width)
    resized = image.resize((max_width, resized_height))
    return resized.tobytes(), (max_width, resized_height)


def _require_region_on_virtual_desktop(region: Region, virtual: dict[str, Any]) -> None:
    left, top = int(virtual["left"]), int(virtual["top"])
    right, bottom = left + int(virtual["width"]), top + int(virtual["height"])
    if region.x < left or region.y < top or region.x + region.w > right or region.y + region.h > bottom:
        raise ValueError(
            f"region {region.x},{region.y},{region.w},{region.h} lies outside the virtual desktop "
            f"{left},{top} to {right},{bottom}"
        )


def capture_png_bytes(
    monitor_index: int = 1,
    region: Region | None = None,
    max_width: int | None = None,
    draw_cursor: bool | None = None,
    overlay: OverlayRequest | None = None,
) -> tuple[bytes, int, int]:
    if mss is None or mss_tools is None:
        raise RuntimeError("mss is not installed")
    try:
        with mss.mss() as sct:
            monitors: list[dict[str, Any]] = sct.monitors
            # mss monitor 0 is the virtual union of all monitors.
            # API contract uses 1=primary, 2=second, 3=third...
            display_count = len(monitors) - 1
            if monitor_index < 1 or monitor_index > display_count:
                raise ValueError(
                    f"invalid screen index {monitor_index}; valid range is 1..{display_count}"
                )
            resolved_monitor = monitors[monitor_index]
            if region is not None:
                _require_region_on_virtual_desktop(region, monitors[0])
            target = (
                {
                    "left": region.x,
                    "top": region.y,
                    "width": region.w,
                    "height": region.h,
                }
                if region is not None
                else resolved_monitor
            )
            shot = sct.grab(target)
            rgb_raw = shot.rgb
            if _resolve_draw_cursor(draw_cursor):
                rgb_raw = _overlay_cursor_marker(
                    rgb_raw,
                    int(shot.size[0]),
                    int(shot.size[1]),
                    int(target["left"]),
                    int(target["top"]),
                )
            if overlay and (overlay.points or overlay.rects):
                rgb_raw = _overlay_debug_primitives(
                    rgb_raw,
                    int(shot.size[0]),
                    int(shot.size[1]),
                    int(target["left"]),
                    int(target["top"]),
                    overlay,
                )
            rgb, size = _resize_if_needed(rgb_raw, shot.size, max_width)
            png_bytes = mss_tools.to_png(rgb, size)
            return png_bytes, size[0], size[1]
    except Exception:
        raise


def capture_png_file(outpath: Path, monitor_index: int = 0) -> None:
    if mss is None or mss_tools is None:
        raise SystemExit(
            "ERROR: mss is not available. Install dependencies with: python -m pip install mss"
        )
    try:
        with mss.mss() as sct:
            monitors = sct.monitors
            if monitor_index < 0 or monitor_index >= len(monitors):
                raise SystemExit(
                    f"ERROR: invalid --monitor {monitor_index}. "
                    f"Valid range is 0..{len(monitors)-1} (0=all)."
                )
            shot = sct.grab(monitors[monitor_index])
            mss_tools.to_png(shot.rgb, shot.size, output=str(outpath))
    except SystemExit:
        raise
    except Exception as exc:
        raise SystemExit(f"ERROR: screenshot capture failed: {exc}") from exc
