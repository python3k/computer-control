from __future__ import annotations

import threading
from dataclasses import dataclass, field
from pathlib import Path

HEARD_TEXT = "Hello there"


@dataclass
class FakeWhisperBehaviour:
    texts: tuple[str, ...] = (HEARD_TEXT,)
    load_error: str | None = None
    hold_load: bool = False
    hold_transcribing: bool = False
    transcribe_error: str | None = None


@dataclass
class FakePipeline:
    behaviour: FakeWhisperBehaviour
    release: threading.Event
    calls: list[list[float]] = field(default_factory=list)
    started: threading.Event = field(default_factory=threading.Event)
    finished: int = 0

    def generate(self, samples: list[float]) -> str:
        self.calls.append(samples)
        self.started.set()
        if self.behaviour.hold_transcribing:
            self.release.wait(10)
        if self.behaviour.transcribe_error is not None:
            self.finished += 1
            raise RuntimeError(self.behaviour.transcribe_error)
        texts = self.behaviour.texts
        text = texts[min(self.finished, len(texts) - 1)]
        self.finished += 1
        return text


class FakeWhisperLoader:
    """Stands in for loading Whisper: hands back a pipeline that answers scripted texts."""

    def __init__(self, behaviour: FakeWhisperBehaviour | None = None) -> None:
        self.behaviour = behaviour or FakeWhisperBehaviour()
        self.release = threading.Event()
        self.loads: list[tuple[Path, str]] = []
        self.pipeline: FakePipeline | None = None

    def __call__(self, model_dir: Path, device: str) -> FakePipeline:
        self.loads.append((model_dir, device))
        if self.behaviour.hold_load:
            self.release.wait(10)
        if self.behaviour.load_error is not None:
            raise RuntimeError(self.behaviour.load_error)
        self.pipeline = FakePipeline(self.behaviour, self.release)
        return self.pipeline
