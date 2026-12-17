from __future__ import annotations

import threading
from typing import Any

from fastapi.testclient import TestClient

SENTENCE = "Here the tip box covers the delete button"
PAUSE_AFTER_WORDS = 3


def say_in_background(client: TestClient, text: str) -> tuple[threading.Thread, dict[str, Any]]:
    reply: dict[str, Any] = {}

    def call_say() -> None:
        response = client.post("/say", json={"text": text})
        reply.update(response.json())

    thread = threading.Thread(target=call_say, daemon=True)
    thread.start()
    return thread, reply
