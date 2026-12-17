from __future__ import annotations

from datetime import datetime
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, model_validator

SESSION_ID_PATTERN = r"^[A-Za-z0-9._~-]+$"


class TargetDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: Literal["selector", "text", "role", "label", "placeholder", "test_id"]
    value: str
    timeout_ms: int | None = None
    visibility: str | None = None
    index: int | None = None
    scope_selector: str | None = None
    must_be_visible: bool | None = None
    exact: bool | None = None
    role: str | None = None
    name: str | None = None


class WaitCondition(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "url_is",
        "url_contains",
        "title_is",
        "title_contains",
        "element_visible",
        "element_hidden",
        "text_present",
        "text_absent",
        "dom_stable",
    ]
    value: str | None = None
    target: TargetDescriptor | None = None
    timeout_ms: int | None = None


class SessionEnsureRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str | None = Field(default=None, pattern=SESSION_ID_PATTERN)
    session_label: str | None = None
    browser_type: Literal["edge", "chrome"] = "edge"
    headless: bool = False
    attach_policy: Literal["reuse_or_create", "reuse_only", "create_new"] = "reuse_or_create"
    tab_disposition: Literal["reuse_active_tab", "new_tab"] | None = None
    initial_url: str | None = None


class SessionInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    session_id: str
    session_label: str | None = None
    browser_type: str
    attached: bool
    active_tab_id: str | None
    created_at: datetime | None = None
    tab_count: int | None = None


class SessionEnsureResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session: SessionInfo


class ActivateResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session_id: str
    activated: bool
    active_tab_id: str | None


class OpenUrlRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str
    wait: WaitCondition | None = None


class ClickRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: TargetDescriptor
    precondition: WaitCondition | None = None
    postcondition: WaitCondition | None = None


class TypeRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: TargetDescriptor
    text: str
    clear_first: bool
    submit: bool


class PressKeyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    key: str
    modifiers: list[str] = Field(default_factory=list)


class ScrollTargetDescriptor(BaseModel):
    model_config = ConfigDict(extra="forbid")

    strategy: Literal["document", "selector"]
    value: str | None = None

    @model_validator(mode="after")
    def validate_value(self) -> "ScrollTargetDescriptor":
        if self.strategy == "selector" and not self.value:
            raise ValueError("value is required when strategy='selector'")
        if self.strategy == "document":
            self.value = None
        return self


class ScrollRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    target: ScrollTargetDescriptor
    direction: Literal["up", "down", "left", "right"] = "down"
    delta_px: int = Field(gt=0)


class WaitForRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    condition: WaitCondition


class SwitchTabRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tab_id: str


class DomSnapshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    scope_selector: str
    include_visible_text: bool
    include_interactables: bool
    max_nodes: int
    include_layout: bool = False


class ScreenshotRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    full_page: bool
    format: Literal["png"]


class ErrorBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    code: Literal[
        "SESSION_NOT_FOUND",
        "BROWSER_NOT_AVAILABLE",
        "TARGET_NOT_FOUND",
        "TARGET_AMBIGUOUS",
        "TARGET_NOT_INTERACTABLE",
        "NAVIGATION_TIMEOUT",
        "WAIT_TIMEOUT",
        "INVALID_REQUEST",
        "CONTROLLER_INTERNAL_ERROR",
    ]
    message: str
    retryable: bool
    details: dict[str, Any] | None = None
    next_action: str | None = None


class BrowserState(BaseModel):
    model_config = ConfigDict(extra="forbid")

    url: str | None = None
    title: str | None = None
    active_tab_id: str | None = None


class EvidenceBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    dom_snapshot_id: str | None = None
    screenshot_id: str | None = None
    movement_verified: bool | None = None


class TimingBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    started_at: datetime
    completed_at: datetime
    duration_ms: int


class ActionSuccessResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: Literal[True]
    session_id: str
    action: str
    result: dict[str, Any]
    browser_state: BrowserState
    evidence: EvidenceBody
    timing: TimingBody


class ActionFailureResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: Literal[False]
    session_id: str | None
    action: str
    error: ErrorBody
    browser_state: BrowserState
    timing: TimingBody


class UrlResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session_id: str
    url: str
    active_tab_id: str | None


class TitleResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session_id: str
    title: str
    active_tab_id: str | None


class TabInfo(BaseModel):
    model_config = ConfigDict(extra="forbid")

    tab_id: str
    title: str
    url: str
    active: bool


class TabsResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    tabs: list[TabInfo]


class NodeRect(BaseModel):
    model_config = ConfigDict(extra="forbid")

    x: float
    y: float
    width: float
    height: float


class ViewportLayout(BaseModel):
    model_config = ConfigDict(extra="forbid")

    width: float
    height: float
    scroll_x: float
    scroll_y: float
    device_pixel_ratio: float


class DomSnapshotNode(BaseModel):
    model_config = ConfigDict(extra="forbid")

    node_id: str
    role: str | None = None
    text: str | None = None
    selector_hint: str | None = None
    visible: bool
    enabled: bool
    rect: NodeRect | None = None


class DomSnapshotBody(BaseModel):
    model_config = ConfigDict(extra="forbid")

    snapshot_id: str
    url: str
    title: str
    nodes: list[DomSnapshotNode]
    truncated: bool = False
    viewport_physical_offset_x: int
    viewport_physical_offset_y: int
    viewport: ViewportLayout | None = None



class DomSnapshotResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    snapshot: DomSnapshotBody


class ConsoleEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    received_at: str
    tab_id: str | None = None
    source: str
    level: str
    text: str
    url: str | None = None
    line: int | None = None


class NetworkEntry(BaseModel):
    model_config = ConfigDict(extra="forbid")

    seq: int
    received_at: str
    tab_id: str | None = None
    url: str
    method: str | None = None
    resource_type: str | None = None
    status: int | None = None
    status_text: str | None = None
    error_text: str | None = None
    canceled: bool = False
    blocked_reason: str | None = None


class ConsoleEntriesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session_id: str
    listening: bool
    entries: list[ConsoleEntry]
    next_since: int
    dropped: int


class NetworkEntriesResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    session_id: str
    listening: bool
    entries: list[NetworkEntry]
    next_since: int
    dropped: int


class ScreenshotArtifact(BaseModel):
    model_config = ConfigDict(extra="forbid")

    screenshot_id: str
    path: str


class ScreenshotResponse(BaseModel):
    model_config = ConfigDict(extra="forbid")

    ok: bool
    artifact: ScreenshotArtifact


class ErrorResponse(BaseModel):
    ok: Literal[False]
    error: ErrorBody


class HealthResponse(BaseModel):
    ok: bool
    service: str
