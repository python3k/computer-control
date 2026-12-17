from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class Scope(BaseModel):
    model_config = ConfigDict(extra="forbid")

    window_title: str | None = None
    process: str | None = None
    hwnd: int | None = None
    parent: Selector | None = None


class Selector(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    name: str | None = None
    control_type: str | None = None
    automation_id: str | None = None
    class_name: str | None = None
    index: int | None = Field(default=None, ge=0)


Scope.model_rebuild()


class SelectorRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    selector: Selector
    timeout_ms: int | None = Field(default=None, ge=0)


class WindowsRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    title_contains: str | None = None
    process: str | None = None


class TreeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope | None = None
    max_depth: int = Field(default=3, ge=0, le=50)
    max_nodes: int = Field(default=500, ge=1, le=20000)
    include_patterns: bool = True


class FindRequest(SelectorRequest):
    all: bool = False
    max_results: int = Field(default=50, ge=1, le=1000)


class ToggleRequest(SelectorRequest):
    state: Literal["on", "off"] | None = None


class SetValueRequest(SelectorRequest):
    value: str


class PatternRequest(SelectorRequest):
    pattern: str
    method: str
    args: list[Any] = Field(default_factory=list)


WaitCondition = Literal["exists", "not_exists", "enabled", "visible", "value_equals"]


class WaitRequest(SelectorRequest):
    condition: WaitCondition
    value: str | None = None
    field: Literal["value", "name", "text"] = "value"
    poll_interval_ms: int = Field(default=100, ge=10, le=5000)


WatchedAspect = Literal["subtree", "name", "value", "text"]


class WaitChangeRequest(SelectorRequest):
    timeout_ms: int | None = Field(default=None, ge=0, le=300_000)
    watch: WatchedAspect = "subtree"
    since: str | None = None
    poll_interval_ms: int = Field(default=250, ge=50, le=5000)
    max_nodes: int = Field(default=200, ge=1, le=5000)


class TextRequest(SelectorRequest):
    max_length: int = Field(default=100_000, ge=1, le=5_000_000)


class WindowRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope: Scope
    timeout_ms: int | None = Field(default=None, ge=0)


class PlaceRequest(WindowRequest):
    monitor: int = Field(ge=1)


class WindowAtRequest(BaseModel):
    x: int
    y: int


class MoveRequest(WindowRequest):
    x: int
    y: int


class ResizeRequest(WindowRequest):
    width: int = Field(ge=1)
    height: int = Field(ge=1)


class SetStateRequest(WindowRequest):
    state: Literal["normal", "maximized", "minimized"]


SnapZone = Literal["left", "right", "top", "bottom", "top-left", "top-right", "bottom-left", "bottom-right", "full"]


class SnapRequest(WindowRequest):
    monitor: int = Field(ge=1)
    zone: SnapZone


class HealthResponse(BaseModel):
    ok: bool
    service: str
