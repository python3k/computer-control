from __future__ import annotations

import time
from typing import Callable

WAIT_LIMIT_S = 5.0
POLL_S = 0.01


def wait_until(condition: Callable[[], bool], limit_s: float = WAIT_LIMIT_S) -> None:
    deadline = time.monotonic() + limit_s
    while not condition():
        if time.monotonic() > deadline:
            raise AssertionError(f"condition not met within {limit_s} s")
        time.sleep(POLL_S)
