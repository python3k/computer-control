from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, StrictBool

from .look_loop import LONGEST_EVERY_S, MOST_LOOKS_ASKED, SHORTEST_EVERY_S


class ToggleRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    on: StrictBool


class SnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    max_edge_px: int = Field(default=1280, ge=64, le=4096)


class ClipRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seconds: int = Field(ge=1, le=10)
    # Provisional: 5 frames has no source; the AI sees only the frames, so 0 would hand it nothing to look at.
    frames: int = Field(default=5, ge=0, le=20)
    max_edge_px: int = Field(default=1280, ge=64, le=4096)


class LookStartRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    interval_s: float | None = Field(default=None, ge=SHORTEST_EVERY_S, le=LONGEST_EVERY_S)
    max_looks: int | None = Field(default=None, ge=1, le=MOST_LOOKS_ASKED)
    max_edge_px: int = Field(default=640, ge=64, le=4096)


class HealthResponse(BaseModel):
    status: str
    service: str
