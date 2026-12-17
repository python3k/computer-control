from __future__ import annotations

from enum import Enum
from typing import Any

from pydantic import BaseModel, Field, model_validator


class ActionType(str, Enum):
    MOVE_MOUSE = "moveMouse"
    MOUSE_CLICK = "mouseClick"
    PRESS_AND_HOLD = "pressAndHold"
    DRAG = "drag"
    DRAG_PATH = "dragPath"
    SCROLL = "scroll"
    KEY_CHORD = "keyChord"
    TYPE_TEXT = "typeText"
    TAKE_SCREENSHOT = "takeScreenshot"


class MouseButton(str, Enum):
    LEFT = "left"
    RIGHT = "right"
    MIDDLE = "middle"


class ApprovalSpec(BaseModel):
    required: bool = True
    timeoutMs: int = Field(default=8000, ge=1000, le=60000)


class MotionSpec(BaseModel):
    durationMs: int = Field(default=450, ge=0, le=10000)
    steps: int = Field(default=20, ge=1, le=500)
    easing: str = Field(default="easeInOut")
    realMoves: bool = False


class SafetySpec(BaseModel):
    abortOnUserInput: bool = True


class PathPoint(BaseModel):
    x: int
    y: int
    pauseMs: int = Field(default=0, ge=0, le=10000)


class DragPathSpec(BaseModel):
    points: list[PathPoint] = Field(min_length=2, max_length=2000)
    button: MouseButton = MouseButton.LEFT
    holdButton: bool = True
    speedPxPerSec: float = Field(default=400.0, ge=10.0, le=5000.0)
    stepPx: float = Field(default=3.0, ge=1.0, le=50.0)


class ActionExecuteRequest(BaseModel):
    actionId: str = Field(min_length=1, max_length=128)
    actionType: ActionType
    screen: int = Field(default=1, ge=1)
    approval: ApprovalSpec = Field(default_factory=ApprovalSpec)
    payload: dict[str, Any] = Field(default_factory=dict)
    motion: MotionSpec = Field(default_factory=MotionSpec)
    safety: SafetySpec = Field(default_factory=SafetySpec)

    @model_validator(mode="after")
    def validate_payload(self) -> "ActionExecuteRequest":
        p = self.payload
        t = self.actionType
        if t == ActionType.MOVE_MOUSE:
            self._require(p, ["x", "y"])
        elif t == ActionType.MOUSE_CLICK:
            self._require(p, ["button"])
            p.setdefault("clickCount", 1)
            has_x = "x" in p
            has_y = "y" in p
            if has_x != has_y:
                raise ValueError("payload fields x and y must be provided together")
        elif t == ActionType.PRESS_AND_HOLD:
            self._require(p, ["button", "holdMs"])
        elif t == ActionType.DRAG:
            self._require(p, ["fromX", "fromY", "toX", "toY", "button"])
        elif t == ActionType.DRAG_PATH:
            self._require(p, ["points"])
            self.payload = DragPathSpec.model_validate(p).model_dump(mode="json")
        elif t == ActionType.SCROLL:
            self._normalize_scroll_payload(p)
        elif t == ActionType.KEY_CHORD:
            self._require(p, ["keys"])
            keys = p.get("keys")
            if not isinstance(keys, list) or not keys:
                raise ValueError("payload keys must be a non-empty list")
            if not all(isinstance(k, str) and k.strip() for k in keys):
                raise ValueError("payload keys must contain non-empty strings")
            p.setdefault("holdMs", 80)
        elif t == ActionType.TYPE_TEXT:
            self._require(p, ["text"])
            text = p.get("text")
            if not isinstance(text, str):
                raise ValueError("payload text must be a string")
        return self

    @staticmethod
    def _require(payload: dict[str, Any], keys: list[str]) -> None:
        missing = [k for k in keys if k not in payload]
        if missing:
            raise ValueError(f"payload missing required fields: {', '.join(missing)}")

    @staticmethod
    def _normalize_scroll_payload(payload: dict[str, Any]) -> None:
        has_delta_x = "deltaX" in payload
        has_delta_y = "deltaY" in payload
        has_direction = "direction" in payload
        has_amount = "amount" in payload
        has_x = "x" in payload
        has_y = "y" in payload

        if has_x != has_y:
            raise ValueError("payload fields x and y must be provided together")

        mode = str(payload.get("mode", "wheel"))
        if mode != "wheel":
            raise ValueError("scroll payload mode must be 'wheel'")
        payload["mode"] = mode

        if "modifiers" in payload:
            modifiers = payload["modifiers"]
            if not isinstance(modifiers, list) or not all(isinstance(k, str) and k.strip() for k in modifiers):
                raise ValueError("payload modifiers must be a list of key names")

        if has_direction or has_amount:
            if not (has_direction and has_amount):
                raise ValueError("payload fields direction and amount must be provided together")
            direction = str(payload["direction"])
            if direction not in {"vertical", "horizontal"}:
                raise ValueError("payload direction must be 'vertical' or 'horizontal'")
            amount = int(payload["amount"])
            payload["deltaX"] = amount if direction == "horizontal" else 0
            payload["deltaY"] = amount if direction == "vertical" else 0
            return

        if has_delta_x != has_delta_y:
            raise ValueError("payload fields deltaX and deltaY must be provided together")
        if not (has_delta_x and has_delta_y):
            raise ValueError("payload must provide either deltaX/deltaY or direction/amount")

        payload["deltaX"] = int(payload["deltaX"])
        payload["deltaY"] = int(payload["deltaY"])


class MouseMoveRequest(BaseModel):
    x: int
    y: int
    screen: int = Field(default=1, ge=1)
    motion: MotionSpec = Field(default_factory=MotionSpec)
    safety: SafetySpec = Field(default_factory=SafetySpec)


class DragPathRequest(DragPathSpec):
    screen: int = Field(default=1, ge=1)
    safety: SafetySpec = Field(default_factory=SafetySpec)


class KeyChordRequest(BaseModel):
    screen: int = Field(default=1, ge=1)
    keys: list[str] = Field(min_length=1)
    holdMs: int = Field(default=80, ge=0, le=60000)


class TypeTextRequest(BaseModel):
    screen: int = Field(default=1, ge=1)
    text: str = Field(max_length=4096)


class ScreenshotActionRequest(BaseModel):
    screen: int = Field(default=1, ge=1)
    region: dict[str, int] | None = None
    format: str = Field(default="png")
    maxWidth: int | None = Field(default=None, gt=0)
    persist: bool = True
    drawCursor: bool | None = None
    overlay: dict[str, Any] | None = None


class ActionExecuteResponse(BaseModel):
    actionId: str
    status: str
    code: str
    startedAt: str
    finishedAt: str
    details: dict[str, Any] = Field(default_factory=dict)


class ActionCapability(BaseModel):
    supported: bool
    maxDurationMs: int | None = None
    maxAbsDeltaY: int | None = None
    buttons: list[str] | None = None
    holdButtonOptional: bool | None = None


class CapabilitiesResponse(BaseModel):
    controllerVersion: str
    protocolVersion: str
    coordModes: list[str]
    actions: dict[str, ActionCapability]


class EnvResponse(BaseModel):
    status: str
    code: str
    coordFrameId: str
    identityConfidence: str
    virtualScreen: dict[str, int]
    monitors: list[dict[str, Any]]
    startedAt: str
    finishedAt: str
    timestamp: str


class FocusResponse(BaseModel):
    status: str
    code: str
    foregroundWindow: dict[str, Any]
    userIdleMs: int
    timestamp: str


class CursorResponse(BaseModel):
    status: str
    code: str
    cursor: dict[str, int]
    coordFrameId: str
    coordFrameType: str
    startedAt: str
    finishedAt: str
    timestamp: str
