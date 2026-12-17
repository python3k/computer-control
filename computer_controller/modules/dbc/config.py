from __future__ import annotations

import os
import tempfile
from dataclasses import dataclass
from pathlib import Path

from .backends import get_browser_backend


@dataclass(slots=True)
class ControllerSettings:
    host: str
    port: int
    auth_mode: str
    bearer_token: str | None
    default_browser_type: str
    default_browser_backend: str
    browser_executable: str
    attach_mode_default: str
    artifact_dir: Path
    user_data_root: Path
    chrome_attach_profile_dir: Path
    bind_localhost_only: bool

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        default_browser_backend = os.getenv("DBC_DEFAULT_BROWSER_BACKEND", os.getenv("DBC_DEFAULT_BROWSER_TYPE", "edge")).lower()
        backend = get_browser_backend(default_browser_backend)
        browser_executable = os.getenv("DBC_BROWSER_EXECUTABLE") or backend.detect_executable()
        artifact_dir = Path(
            os.getenv(
                "DBC_ARTIFACT_DIR",
                str(Path(tempfile.gettempdir()) / "desktop-browser-controller" / "artifacts"),
            )
        )
        user_data_root = Path(
            os.getenv(
                "DBC_USER_DATA_ROOT",
                str(Path(tempfile.gettempdir()) / "desktop-browser-controller" / "profiles"),
            )
        )
        chrome_attach_profile_dir = Path(
            os.getenv(
                "DBC_CHROME_ATTACH_PROFILE_DIR",
                str(Path(os.getenv("LOCALAPPDATA", tempfile.gettempdir())) / "desktop-browser-controller" / "chrome-attachable-profile"),
            )
        )
        artifact_dir.mkdir(parents=True, exist_ok=True)
        user_data_root.mkdir(parents=True, exist_ok=True)
        chrome_attach_profile_dir.mkdir(parents=True, exist_ok=True)
        return cls(
            host=os.getenv("DBC_HOST", "0.0.0.0"),
            port=int(os.getenv("DBC_PORT", "8000")),
            auth_mode=os.getenv("DBC_AUTH_MODE", "disabled").lower(),
            bearer_token=os.getenv("DBC_BEARER_TOKEN"),
            default_browser_type=default_browser_backend,
            default_browser_backend=default_browser_backend,
            browser_executable=browser_executable,
            attach_mode_default=os.getenv("DBC_ATTACH_MODE_DEFAULT", "attach").lower(),
            artifact_dir=artifact_dir,
            user_data_root=user_data_root,
            chrome_attach_profile_dir=chrome_attach_profile_dir,
            bind_localhost_only=os.getenv("DBC_BIND_LOCALHOST_ONLY", "true").lower() == "true",
        )
