from __future__ import annotations

import threading
import time
from typing import Callable

from fastapi.testclient import TestClient


def wait_until(condition: Callable[[], bool], timeout_s: float = 5.0) -> bool:
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if condition():
            return True
        time.sleep(0.01)
    return condition()


def post_in_background(client: TestClient, path: str, body: dict | None = None) -> tuple[threading.Thread, dict]:
    reply: dict = {}

    def call() -> None:
        reply.update(client.post(path, json=body).json())

    thread = threading.Thread(target=call, daemon=True)
    thread.start()
    return thread, reply
