from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import numpy as np

SOUNDS_LIKE_SPEECH = 1.0
SOUNDS_LIKE_NOISE = 0.0


@dataclass
class FakeSpeechScorerBehaviour:
    score: float = SOUNDS_LIKE_SPEECH
    load_error: str | None = None
    score_error: str | None = None


@dataclass
class FakeSpeechScorer:
    behaviour: FakeSpeechScorerBehaviour
    chunk_sizes: list[int] = field(default_factory=list)
    resets: int = 0

    def score(self, chunk: np.ndarray) -> float:
        self.chunk_sizes.append(chunk.size)
        if self.behaviour.score_error is not None:
            raise RuntimeError(self.behaviour.score_error)
        return self.behaviour.score

    def reset(self) -> None:
        self.resets += 1


class FakeSpeechScorerLoader:
    """Stands in for loading the speech detector: hands back a scorer that gives every chunk the same score."""

    def __init__(self, behaviour: FakeSpeechScorerBehaviour | None = None) -> None:
        self.behaviour = behaviour or FakeSpeechScorerBehaviour()
        self.loads: list[Path] = []
        self.scorer: FakeSpeechScorer | None = None

    def __call__(self, model_dir: Path) -> FakeSpeechScorer:
        self.loads.append(model_dir)
        if self.behaviour.load_error is not None:
            raise RuntimeError(self.behaviour.load_error)
        self.scorer = FakeSpeechScorer(self.behaviour)
        return self.scorer
