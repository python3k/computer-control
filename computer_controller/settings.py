from __future__ import annotations

import os
from dataclasses import dataclass
from pathlib import Path

_LOCALHOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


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
        return cls(
            host=os.getenv("COMPUTER_CONTROLLER_HOST", "127.0.0.1"),
            port=int(os.getenv("COMPUTER_CONTROLLER_PORT", "8890")),
            auth_mode=os.getenv("COMPUTER_CONTROLLER_AUTH_MODE", default_auth_mode).lower(),
            bearer_token=bearer_token,
            log_dir=Path(os.getenv("COMPUTER_CONTROLLER_LOG_DIR", "logs")),
        )

    def require_allowed_bind(self) -> None:
        if self.host not in _LOCALHOST_NAMES:
            raise ValueError(f"Refusing to bind to {self.host!r}: only {sorted(_LOCALHOST_NAMES)} are allowed.")


# Provisional: modules whose original read their own variables (DC's DESKTOP_CONTROLLER_*) get them here until the user settles module settings (HUMAN.md).
def read_environment_with_prefix(prefix: str) -> dict[str, str]:
    return {name: value for name, value in os.environ.items() if name.startswith(prefix)}
