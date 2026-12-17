from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path

DEFAULT_PORT = 8890
CONFIG_FILE = Path(__file__).resolve().parent.parent / "computer-controller.json"
_LOCALHOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


def read_configured_port(config_file: Path) -> int:
    if not config_file.is_file():
        return DEFAULT_PORT
    text = config_file.read_text(encoding="utf-8")
    try:
        config = json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{config_file} is not valid JSON: {error}") from error
    if not isinstance(config, dict) or "port" not in config:
        return DEFAULT_PORT
    port = config["port"]
    if isinstance(port, bool) or not isinstance(port, int) or not 1 <= port <= 65535:
        raise ValueError(f"{config_file}: 'port' must be a whole number from 1 to 65535, got {port!r}")
    return port


@dataclass(slots=True, frozen=True)
class ControllerSettings:
    host: str
    port: int
    auth_mode: str
    bearer_token: str | None
    log_dir: Path

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        bearer_token = os.getenv("COMPUTER_CONTROLLER_TOKEN") or None
        default_auth_mode = "bearer" if bearer_token else "disabled"
        port = read_configured_port(CONFIG_FILE)
        return cls(
            host=os.getenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1"),
            port=port,
            auth_mode=default_auth_mode,
            bearer_token=bearer_token,
            log_dir=Path(os.getenv("COMPUTER_CONTROLLER_LOG_DIR", "logs")),
        )

    def require_allowed_bind(self) -> None:
        if self.host not in _LOCALHOST_NAMES:
            raise ValueError(f"Refusing to bind to {self.host!r}: only {sorted(_LOCALHOST_NAMES)} are allowed.")


def read_environment_with_prefix(prefix: str) -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(prefix)}


def hand_over_to_copied_code(values: Mapping[str, str]) -> None:
    os.environ.update(values)
