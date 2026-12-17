from __future__ import annotations

import subprocess
from dataclasses import dataclass
from pathlib import Path


@dataclass(frozen=True, slots=True)
class BrowserBackend:
    name: str
    default_debug_port: int
    executable_candidates: tuple[Path, ...]
    process_image: str
    needs_dedicated_profile: bool = False

    def detect_executable(self) -> str:
        for candidate in self.executable_candidates:
            if candidate.exists():
                return str(candidate)
        raise FileNotFoundError(f"Unable to locate a supported {self.name} executable.")

    def build_attach_launch_command(
        self,
        *,
        executable: str,
        debugging_port: int,
        initial_url: str,
        user_data_dir: Path | None = None,
    ) -> list[str]:
        command = [
            executable,
            f"--remote-debugging-port={debugging_port}",
            "--new-window",
            initial_url,
        ]
        if self.needs_dedicated_profile and user_data_dir is not None:
            command.insert(2, f"--user-data-dir={user_data_dir}")
        return command

    def build_isolated_launch_command(
        self,
        *,
        executable: str,
        debugging_port: int,
        user_data_dir: Path,
        initial_url: str,
    ) -> list[str]:
        return [
            executable,
            f"--remote-debugging-port={debugging_port}",
            "--new-window",
            "--no-first-run",
            "--no-default-browser-check",
            f"--user-data-dir={user_data_dir}",
            initial_url,
        ]

    def terminate_process_tree(self, pid: int) -> None:
        subprocess.run(
            ["taskkill", "/PID", str(pid), "/T", "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )

    def kill_all_processes(self) -> None:
        subprocess.run(
            ["taskkill", "/IM", self.process_image, "/F"],
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
            check=False,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )


CHROMIUM_EDGE = BrowserBackend(
    name="edge",
    default_debug_port=9334,
    process_image="msedge.exe",
    executable_candidates=(
        Path(r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe"),
        Path(r"C:\Program Files\Microsoft\Edge\Application\msedge.exe"),
    ),
)

CHROMIUM_CHROME = BrowserBackend(
    name="chrome",
    default_debug_port=9333,
    process_image="chrome.exe",
    executable_candidates=(
        Path(r"C:\Program Files\Google\Chrome\Application\chrome.exe"),
        Path(r"C:\Program Files (x86)\Google\Chrome\Application\chrome.exe"),
    ),
    needs_dedicated_profile=True,
)

BACKENDS: dict[str, BrowserBackend] = {
    CHROMIUM_EDGE.name: CHROMIUM_EDGE,
    CHROMIUM_CHROME.name: CHROMIUM_CHROME,
}


def get_browser_backend(name: str) -> BrowserBackend:
    normalized = (name or "").strip().lower()
    backend = BACKENDS.get(normalized)
    if backend is None:
        supported = ", ".join(sorted(BACKENDS))
        raise ValueError(f"Unsupported browser backend '{name}'. Supported backends: {supported}.")
    return backend
