from __future__ import annotations

import json
import os
from collections.abc import Mapping
from dataclasses import dataclass, field
from pathlib import Path

DEFAULT_PORT = 8890
CONFIG_FILE = Path(__file__).resolve().parent.parent / "computer-controller.json"
_LOCALHOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})
KEYS_SECTION = "keys"
KEY_PURPOSES = ("microphone", "camera")
SHIFT_QUALIFIER = "shift+"


@dataclass(slots=True, frozen=True)
class ConfiguredKey:
    purpose: str
    key: str
    with_shift: bool
    config_file: Path

    def setting_name(self) -> str:
        return _setting_name(self.config_file, self.purpose)


def _setting_name(config_file: Path, purpose: str) -> str:
    return f"{config_file}: '{KEYS_SECTION}.{purpose}'"


def _read_config(config_file: Path) -> object:
    if not config_file.is_file():
        return None
    text = config_file.read_text(encoding="utf-8")
    try:
        return json.loads(text)
    except json.JSONDecodeError as error:
        raise ValueError(f"{config_file} is not valid JSON: {error}") from error


def read_configured_keys(config_file: Path) -> dict[str, ConfiguredKey]:
    config = _read_config(config_file)
    if not isinstance(config, dict) or KEYS_SECTION not in config:
        return {}
    section = config[KEYS_SECTION]
    if not isinstance(section, dict):
        raise ValueError(f"{config_file}: '{KEYS_SECTION}' must be an object such as {{'microphone': '0xDE'}}, got {section!r}")
    keys = {}
    for purpose, value in section.items():
        keys[purpose] = _read_key(config_file, purpose, value)
    return keys


def _read_key(config_file: Path, purpose: str, value: object) -> ConfiguredKey:
    setting = _setting_name(config_file, purpose)
    if purpose not in KEY_PURPOSES:
        raise ValueError(f"{setting} is not a known key; known keys are {', '.join(KEY_PURPOSES)}")
    if not isinstance(value, str):
        raise ValueError(f"{setting} must be a key name or virtual-key code such as '0xDE', optionally with 'shift+', got {value!r}")
    text = value.strip().replace(" ", "")
    with_shift = text.lower().startswith(SHIFT_QUALIFIER)
    key = text[len(SHIFT_QUALIFIER):] if with_shift else text
    if not key:
        raise ValueError(f"{setting} names no key, got {value!r}")
    return ConfiguredKey(purpose=purpose, key=key, with_shift=with_shift, config_file=config_file)


def read_configured_port(config_file: Path) -> int:
    config = _read_config(config_file)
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
    keys: dict[str, ConfiguredKey] = field(default_factory=dict)

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        bearer_token = os.getenv("COMPUTER_CONTROLLER_TOKEN") or None
        default_auth_mode = "bearer" if bearer_token else "disabled"
        port = read_configured_port(CONFIG_FILE)
        keys = read_configured_keys(CONFIG_FILE)
        return cls(
            host=os.getenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1"),
            port=port,
            auth_mode=default_auth_mode,
            bearer_token=bearer_token,
            log_dir=Path(os.getenv("COMPUTER_CONTROLLER_LOG_DIR", "logs")),
            keys=keys,
        )

    def require_allowed_bind(self) -> None:
        if self.host not in _LOCALHOST_NAMES:
            raise ValueError(f"Refusing to bind to {self.host!r}: only {sorted(_LOCALHOST_NAMES)} are allowed.")


def read_environment_with_prefix(prefix: str) -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(prefix)}


def hand_over_to_copied_code(values: Mapping[str, str]) -> None:
    os.environ.update(values)
