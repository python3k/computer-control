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
VOICE_SECTION = "voice"
END_OF_TURN_PAUSE_ENTRY = "end_of_turn_pause_s"
SPEECH_TO_TEXT_MODEL_ENTRY = "speech_to_text_model"
AUTO_MUTE_AFTER_ENTRY = "auto_mute_after_s"
DEFAULT_AUTO_MUTE_AFTER_S = 3600.0
_FOLDER_NAME_FORBIDDEN = frozenset("/\\:")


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


def _read_voice_section(config_file: Path) -> dict[str, object]:
    config = _read_config(config_file)
    if not isinstance(config, dict) or VOICE_SECTION not in config:
        return {}
    section = config[VOICE_SECTION]
    if not isinstance(section, dict):
        raise ValueError(f"{config_file}: '{VOICE_SECTION}' must be an object such as {{'{END_OF_TURN_PAUSE_ENTRY}': 1.0}}, got {section!r}")
    return section


def read_configured_speech_to_text_model(config_file: Path) -> str | None:
    section = _read_voice_section(config_file)
    if SPEECH_TO_TEXT_MODEL_ENTRY not in section:
        return None
    name = section[SPEECH_TO_TEXT_MODEL_ENTRY]
    if not isinstance(name, str) or not _is_plain_folder_name(name):
        raise ValueError(f"{config_file}: '{VOICE_SECTION}.{SPEECH_TO_TEXT_MODEL_ENTRY}' must be a plain folder name such as 'base', got {name!r}")
    return name


def _is_plain_folder_name(name: str) -> bool:
    if not name.strip() or name in (".", ".."):
        return False
    return not any(character in _FOLDER_NAME_FORBIDDEN for character in name)


def read_configured_auto_mute_after_s(config_file: Path) -> float:
    section = _read_voice_section(config_file)
    if AUTO_MUTE_AFTER_ENTRY not in section:
        return DEFAULT_AUTO_MUTE_AFTER_S
    after_s = section[AUTO_MUTE_AFTER_ENTRY]
    if isinstance(after_s, bool) or not isinstance(after_s, (int, float)) or not after_s > 0:
        raise ValueError(f"{config_file}: '{VOICE_SECTION}.{AUTO_MUTE_AFTER_ENTRY}' must be a number of seconds above 0, got {after_s!r}")
    return float(after_s)


def read_configured_end_of_turn_pause(config_file: Path) -> float | None:
    section = _read_voice_section(config_file)
    if END_OF_TURN_PAUSE_ENTRY not in section:
        return None
    pause_s = section[END_OF_TURN_PAUSE_ENTRY]
    if isinstance(pause_s, bool) or not isinstance(pause_s, (int, float)) or not pause_s > 0:
        raise ValueError(f"{config_file}: '{VOICE_SECTION}.{END_OF_TURN_PAUSE_ENTRY}' must be a number of seconds above 0, got {pause_s!r}")
    return float(pause_s)


@dataclass(slots=True, frozen=True)
class ControllerSettings:
    host: str
    port: int
    auth_mode: str
    bearer_token: str | None
    log_dir: Path
    keys: dict[str, ConfiguredKey] = field(default_factory=dict)
    end_of_turn_pause_s: float | None = None
    speech_to_text_model: str | None = None
    auto_mute_after_s: float = DEFAULT_AUTO_MUTE_AFTER_S

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        bearer_token = os.getenv("COMPUTER_CONTROLLER_TOKEN") or None
        default_auth_mode = "bearer" if bearer_token else "disabled"
        port = read_configured_port(CONFIG_FILE)
        keys = read_configured_keys(CONFIG_FILE)
        end_of_turn_pause_s = read_configured_end_of_turn_pause(CONFIG_FILE)
        speech_to_text_model = read_configured_speech_to_text_model(CONFIG_FILE)
        auto_mute_after_s = read_configured_auto_mute_after_s(CONFIG_FILE)
        return cls(
            host=os.getenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1"),
            port=port,
            auth_mode=default_auth_mode,
            bearer_token=bearer_token,
            log_dir=Path(os.getenv("COMPUTER_CONTROLLER_LOG_DIR", "logs")),
            keys=keys,
            end_of_turn_pause_s=end_of_turn_pause_s,
            speech_to_text_model=speech_to_text_model,
            auto_mute_after_s=auto_mute_after_s,
        )

    def require_allowed_bind(self) -> None:
        if self.host not in _LOCALHOST_NAMES:
            raise ValueError(f"Refusing to bind to {self.host!r}: only {sorted(_LOCALHOST_NAMES)} are allowed.")


def read_environment_with_prefix(prefix: str) -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(prefix)}


def hand_over_to_copied_code(values: Mapping[str, str]) -> None:
    os.environ.update(values)
