from __future__ import annotations

import ctypes
from ctypes import wintypes
from typing import Any

import comtypes
import uiautomation as auto

from .errors import ControllerError

_UIA_E_ELEMENTNOTAVAILABLE = -2147220991
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_MAX_TEXT_LENGTH = 100_000

LISTED_PATTERNS: tuple[str, ...] = (
    "InvokePattern",
    "TogglePattern",
    "ValuePattern",
    "SelectionItemPattern",
    "ExpandCollapsePattern",
    "ScrollItemPattern",
    "RangeValuePattern",
    "SelectionPattern",
    "ScrollPattern",
    "TextPattern",
    "WindowPattern",
)

PATTERN_IDS_BY_NAME: dict[str, int] = {name: pattern_id for pattern_id, name in auto.PatternIdNames.items()}

_TOGGLE_STATE_NAMES = {auto.ToggleState.Off: "off", auto.ToggleState.On: "on", auto.ToggleState.Indeterminate: "indeterminate"}
_EXPAND_STATE_NAMES = {
    auto.ExpandCollapseState.Collapsed: "collapsed",
    auto.ExpandCollapseState.Expanded: "expanded",
    auto.ExpandCollapseState.PartiallyExpanded: "partially_expanded",
    auto.ExpandCollapseState.LeafNode: "leaf",
}


def control_type_of(control: auto.Control) -> str:
    type_name = control.ControlTypeName
    return type_name.removesuffix("Control")


def rect_of(control: auto.Control) -> dict[str, int]:
    rect = control.BoundingRectangle
    return {"left": rect.left, "top": rect.top, "right": rect.right, "bottom": rect.bottom}


def get_pattern(control: auto.Control, pattern_name: str) -> Any | None:
    pattern_id = PATTERN_IDS_BY_NAME.get(pattern_name)
    if pattern_id is None:
        raise ControllerError(
            "INVALID_REQUEST",
            f"Unknown control pattern {pattern_name!r}.",
            {"known_patterns": sorted(PATTERN_IDS_BY_NAME)},
        )
    return control.GetPattern(pattern_id)


def require_pattern(control: auto.Control, pattern_name: str) -> Any:
    pattern = get_pattern(control, pattern_name)
    if pattern is None:
        raise ControllerError(
            "PATTERN_NOT_SUPPORTED",
            f"Element does not support {pattern_name}.",
            {"pattern": pattern_name, "element": identity_of(control), "supported_patterns": supported_patterns(control)},
        )
    return pattern


def supported_patterns(control: auto.Control) -> list[str]:
    return [name for name in LISTED_PATTERNS if get_pattern(control, name) is not None]


def identity_of(control: auto.Control) -> dict[str, Any]:
    return {
        "name": control.Name,
        "control_type": control_type_of(control),
        "automation_id": control.AutomationId,
        "class_name": control.ClassName,
    }


def describe(control: auto.Control, selector: dict[str, Any] | None, include_patterns: bool = True) -> dict[str, Any]:
    node = identity_of(control)
    node["rect"] = rect_of(control)
    node["enabled"] = bool(control.IsEnabled)
    node["visible"] = not control.IsOffscreen
    if include_patterns:
        node["patterns"] = supported_patterns(control)
    if selector is not None:
        node["selector"] = selector
    return node


def read_state(control: auto.Control) -> dict[str, Any]:
    state = identity_of(control)
    state["enabled"] = bool(control.IsEnabled)
    state["visible"] = not control.IsOffscreen
    state["rect"] = rect_of(control)
    state["patterns"] = supported_patterns(control)
    state["value"] = read_value(control)
    state["text"] = read_text(control)
    toggle = get_pattern(control, "TogglePattern")
    state["toggle_state"] = _TOGGLE_STATE_NAMES.get(toggle.ToggleState) if toggle else None
    selection_item = get_pattern(control, "SelectionItemPattern")
    state["is_selected"] = bool(selection_item.IsSelected) if selection_item else None
    expand = get_pattern(control, "ExpandCollapsePattern")
    state["expand_collapse_state"] = _EXPAND_STATE_NAMES.get(expand.ExpandCollapseState) if expand else None
    range_value = get_pattern(control, "RangeValuePattern")
    state["range_value"] = range_value.Value if range_value else None
    selection = get_pattern(control, "SelectionPattern")
    state["selection"] = [item.Name for item in selection.GetSelection()] if selection else None
    return state


def read_value(control: auto.Control) -> str | None:
    value_pattern = get_pattern(control, "ValuePattern")
    if value_pattern is None:
        return None
    return value_pattern.Value


def read_text(control: auto.Control) -> str | None:
    text_pattern = get_pattern(control, "TextPattern")
    if text_pattern is None:
        return None
    document = text_pattern.DocumentRange
    return document.GetText(_MAX_TEXT_LENGTH)


def read_document(control: auto.Control, max_length: int) -> dict[str, Any]:
    text_pattern = require_pattern(control, "TextPattern")
    document = text_pattern.DocumentRange
    text = document.GetText(max_length + 1)
    truncated = len(text) > max_length
    kept = text[:max_length]
    return {"text": kept, "length": len(kept), "truncated": truncated}


def toggle_state_name(toggle_pattern: Any) -> str | None:
    return _TOGGLE_STATE_NAMES.get(toggle_pattern.ToggleState)


def expand_state_name(expand_pattern: Any) -> str | None:
    return _EXPAND_STATE_NAMES.get(expand_pattern.ExpandCollapseState)


def process_name_of(process_id: int) -> str | None:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, process_id)
    if not handle:
        return None
    try:
        buffer = ctypes.create_unicode_buffer(1024)
        size = wintypes.DWORD(len(buffer))
        succeeded = kernel32.QueryFullProcessImageNameW(handle, 0, buffer, ctypes.byref(size))
        if not succeeded:
            return None
        return buffer.value.rsplit("\\", 1)[-1]
    finally:
        kernel32.CloseHandle(handle)


def translate_com_error(exc: comtypes.COMError) -> ControllerError:
    if exc.hresult == _UIA_E_ELEMENTNOTAVAILABLE:
        return ControllerError("ELEMENT_NOT_FOUND", "Element disappeared while it was being used.", {"hresult": exc.hresult})
    return ControllerError("UIA_UNAVAILABLE", f"UI Automation call failed: {exc}", {"hresult": exc.hresult})
