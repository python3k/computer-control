from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .look_loop import SHORTEST_EVERY_S

DEFAULT_IMAGE_ROOT = Path(tempfile.gettempdir()) / "camera-control"


@dataclass(slots=True, frozen=True)
class ControllerSettings:
    host: str
    port: int
    device_name: str
    image_root: Path
    settle_ms: int
    snapshot_timeout_s: float
    clip_extra_s: float
    frames_timeout_s: float
    watchdog_margin_s: float
    worker_restart_delay_s: float
    worker_restart_max_delay_s: float
    worker_stable_after_s: float
    camera_key: str
    look_interval_s: float
    look_max_looks: int
    look_idle_s: float

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        return cls(
            host=os.getenv("CC_HOST", "127.0.0.1"),
            # Provisional: 8886 is the next free port after VC's 8885, checked free on 2026-12-01; no other source.
            port=int(os.getenv("CC_PORT", "8886")),
            # Provisional: the one colour camera the evaluation saw on this machine (CC_DESIGN.md, facts).
            device_name=os.getenv("CC_DEVICE_NAME", "Integrated Webcam"),
            image_root=Path(os.getenv("CC_IMAGE_DIR", str(DEFAULT_IMAGE_ROOT))),
            # Provisional (Q48_SETTLE_AFTER_LOW_LAG_PREPARE): the ardu value, not measured on this camera.
            settle_ms=int(os.getenv("CC_SETTLE_MS", "600")),
            snapshot_timeout_s=float(os.getenv("CC_SNAPSHOT_TIMEOUT_S", "15")),
            clip_extra_s=float(os.getenv("CC_CLIP_EXTRA_S", "15")),
            frames_timeout_s=float(os.getenv("CC_FRAMES_TIMEOUT_S", "15")),
            # Provisional: room for the worker to report its own TIMEOUT before CC kills it.
            watchdog_margin_s=float(os.getenv("CC_WATCHDOG_MARGIN_S", "5")),
            worker_restart_delay_s=float(os.getenv("CC_WORKER_RESTART_DELAY_S", "1.0")),
            worker_restart_max_delay_s=float(os.getenv("CC_WORKER_RESTART_MAX_DELAY_S", "30.0")),
            worker_stable_after_s=float(os.getenv("CC_WORKER_STABLE_AFTER_S", "60.0")),
            # Provisional name and default (CC9_CAMERA_KEY_SCROLL_LOCK_FOR_NOW): Fn+S on this laptop, to confirm live.
            camera_key=os.getenv("CC_CAMERA_KEY", "scrolllock"),
            look_interval_s=_look_interval_s(),
            # Provisional: the planner's recorded cost cap (about 18k vision tokens at 640 px), not measured live.
            look_max_looks=int(os.getenv("CC_LOOK_MAX_LOOKS", "60")),
            look_idle_s=float(os.getenv("CC_LOOK_IDLE_S", "60")),
        )


def _look_interval_s() -> float:
    interval_s = float(os.getenv("CC_LOOK_INTERVAL_S", "5"))
    if interval_s < SHORTEST_EVERY_S:
        raise ValueError(f"CC_LOOK_INTERVAL_S must be at least {SHORTEST_EVERY_S:g}, not {interval_s:g}")
    return interval_s
