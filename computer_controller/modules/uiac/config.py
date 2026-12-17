from __future__ import annotations

import os
from dataclasses import dataclass

_LOCALHOST_NAMES = frozenset({"127.0.0.1", "localhost", "::1"})


@dataclass(slots=True, frozen=True)
class ControllerSettings:
    host: str
    port: int
    bind_localhost_only: bool
    auth_mode: str
    bearer_token: str | None
    default_timeout_ms: int

    @classmethod
    def from_env(cls) -> "ControllerSettings":
        return cls(
            host=os.getenv("UIA_HOST", "127.0.0.1"),
            port=int(os.getenv("UIA_PORT", "8879")),
            bind_localhost_only=os.getenv("UIA_BIND_LOCALHOST_ONLY", "true").lower() == "true",
            auth_mode=os.getenv("UIA_AUTH_MODE", "disabled").lower(),
            bearer_token=os.getenv("UIA_BEARER_TOKEN"),
            default_timeout_ms=int(os.getenv("UIA_DEFAULT_TIMEOUT_MS", "5000")),
        )

    def require_allowed_bind(self, host: str | None = None) -> None:
        bind_host = host if host is not None else self.host
        if self.bind_localhost_only and bind_host not in _LOCALHOST_NAMES:
            raise ValueError(
                f"Refusing to bind to {bind_host!r}: UIA_BIND_LOCALHOST_ONLY=true allows only "
                f"{sorted(_LOCALHOST_NAMES)}."
            )
