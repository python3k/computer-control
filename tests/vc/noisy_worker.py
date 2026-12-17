from __future__ import annotations

import json
import sys

out = sys.stdout.buffer


def emit(event: dict) -> None:
    out.write(json.dumps(event).encode("utf-8") + b"\n")
    out.flush()


out.write(b"42\n")
out.write(b"\xff\xfe\x80 not utf-8\n")
out.flush()
emit({"event": "ready", "id": None})
for line in sys.stdin:
    command = line.rstrip("\r\n")
    if not command.startswith("speak "):
        continue
    _, utterance_id, text = command.split(" ", 2)
    emit({"event": "started", "id": utterance_id})
    for number, word in enumerate(text.split(), start=1):
        emit({"event": "word", "id": utterance_id, "text": word, "audio_ms": number * 100, "char_position": 0})
    emit({"event": "done", "id": utterance_id})
