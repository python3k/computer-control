"""Cross-module request/response and metadata contracts."""

from __future__ import annotations

from dataclasses import dataclass

from pydantic import BaseModel, Field, field_validator


class Region(BaseModel):
    x: int
    y: int
    w: int = Field(gt=0)
    h: int = Field(gt=0)


class OverlayPoint(BaseModel):
    x: int
    y: int
    label: str | None = None


class OverlayRect(BaseModel):
    x: int
    y: int
    w: int = Field(gt=0)
    h: int = Field(gt=0)
    label: str | None = None


class OverlayRequest(BaseModel):
    points: list[OverlayPoint] = Field(default_factory=list)
    rects: list[OverlayRect] = Field(default_factory=list)


class SnapshotRequest(BaseModel):
    screen: int = Field(default=1, ge=1)
    region: Region | None = None
    format: str = Field(default="png")
    maxWidth: int | None = Field(default=None, gt=0)
    persist: bool = True
    drawCursor: bool | None = None
    overlay: OverlayRequest | None = None

    @field_validator("format")
    @classmethod
    def validate_format(cls, value: str) -> str:
        if value.lower() != "png":
            raise ValueError("only png format is supported")
        return value.lower()


class SnapshotResponse(BaseModel):
    id: str
    path: str
    width: int
    height: int
    timestamp: str
    activeWindowTitle: str | None = None


@dataclass
class SnapshotMeta:
    snapshot_id: str
    created_at: str
    file_path: str
    file_size_bytes: int
    sha256: str
    width: int
    height: int
    provider: str = "python-mss"


class VirtualScreen(BaseModel):
    x: int
    y: int
    w: int
    h: int


class MonitorEnv(BaseModel):
    id: int
    stableDeviceId: str
    x: int
    y: int
    w: int
    h: int
    dpiScale: float
    isPrimary: bool


class EnvResponse(BaseModel):
    coordFrameId: str
    identityConfidence: str
    virtualScreen: VirtualScreen
    monitors: list[MonitorEnv]
    timestamp: str
