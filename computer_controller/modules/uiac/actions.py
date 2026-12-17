from __future__ import annotations

import inspect
import time
from typing import Any, Callable

import uiautomation as auto

from .elements import describe, expand_state_name, read_value, require_pattern, toggle_state_name
from .errors import ControllerError

_NO_SETTLE_WAIT = 0
_STATE_SETTLE_TIMEOUT_S = 1.0
_STATE_SETTLE_POLL_S = 0.05
_TARGET_TOGGLE_STATES = {"on": auto.ToggleState.On, "off": auto.ToggleState.Off}

ALLOWED_PATTERN_METHODS: dict[str, frozenset[str]] = {
    "InvokePattern": frozenset({"Invoke"}),
    "TogglePattern": frozenset({"Toggle", "SetToggleState"}),
    "ValuePattern": frozenset({"SetValue"}),
    "RangeValuePattern": frozenset({"SetValue"}),
    "SelectionItemPattern": frozenset({"Select", "AddToSelection", "RemoveFromSelection"}),
    "SelectionPattern": frozenset({"GetSelection"}),
    "ExpandCollapsePattern": frozenset({"Expand", "Collapse"}),
    "ScrollItemPattern": frozenset({"ScrollIntoView"}),
    "ScrollPattern": frozenset({"Scroll", "SetScrollPercent"}),
    "WindowPattern": frozenset({"Close"}),
}


def invoke(control: auto.Control) -> dict[str, Any]:
    pattern = require_pattern(control, "InvokePattern")
    pattern.Invoke(waitTime=_NO_SETTLE_WAIT)
    return {"invoked": True}


def toggle(control: auto.Control, state: str | None) -> dict[str, Any]:
    pattern = require_pattern(control, "TogglePattern")
    if state is None:
        pattern.Toggle(waitTime=_NO_SETTLE_WAIT)
    else:
        pattern.SetToggleState(_TARGET_TOGGLE_STATES[state], waitTime=_NO_SETTLE_WAIT)
    return {"toggle_state": toggle_state_name(pattern)}


def set_value(control: auto.Control, value: str) -> dict[str, Any]:
    pattern = require_pattern(control, "ValuePattern")
    if pattern.IsReadOnly:
        raise ControllerError(
            "PATTERN_NOT_SUPPORTED",
            "Element's ValuePattern is read-only.",
            {"pattern": "ValuePattern", "read_only": True, "element": describe(control, None, include_patterns=False)},
        )
    pattern.SetValue(value, waitTime=_NO_SETTLE_WAIT)
    return {"value": read_value(control)}


def select(control: auto.Control) -> dict[str, Any]:
    pattern = require_pattern(control, "SelectionItemPattern")
    pattern.Select(waitTime=_NO_SETTLE_WAIT)
    return {"is_selected": bool(pattern.IsSelected)}


def expand(control: auto.Control) -> dict[str, Any]:
    pattern = require_pattern(control, "ExpandCollapsePattern")
    pattern.Expand(waitTime=_NO_SETTLE_WAIT)
    settled_state = _await_state(lambda: expand_state_name(pattern), {"expanded", "partially_expanded"})
    return {"expand_collapse_state": settled_state}


def collapse(control: auto.Control) -> dict[str, Any]:
    pattern = require_pattern(control, "ExpandCollapsePattern")
    pattern.Collapse(waitTime=_NO_SETTLE_WAIT)
    settled_state = _await_state(lambda: expand_state_name(pattern), {"collapsed"})
    return {"expand_collapse_state": settled_state}


def _await_state(read_state: Callable[[], str | None], targets: set[str]) -> str | None:
    deadline = time.monotonic() + _STATE_SETTLE_TIMEOUT_S
    state = read_state()
    while state not in targets and time.monotonic() < deadline:
        time.sleep(_STATE_SETTLE_POLL_S)
        state = read_state()
    return state


def scroll_into_view(control: auto.Control) -> dict[str, Any]:
    pattern = require_pattern(control, "ScrollItemPattern")
    pattern.ScrollIntoView(waitTime=_NO_SETTLE_WAIT)
    return {"scrolled_into_view": True}


def call_pattern(control: auto.Control, pattern_name: str, member_name: str, args: list[Any]) -> dict[str, Any]:
    pattern = require_pattern(control, pattern_name)
    pattern_class = type(pattern)
    class_member = getattr(pattern_class, member_name, None) if not member_name.startswith("_") else None
    if isinstance(class_member, property):
        property_value = getattr(pattern, member_name)
        return {"pattern": pattern_name, "member": member_name, "result": _jsonable(property_value)}
    if class_member is None or member_name not in ALLOWED_PATTERN_METHODS.get(pattern_name, frozenset()):
        raise ControllerError(
            "INVALID_REQUEST",
            f"{pattern_name}.{member_name} is not an allowed member; only property reads and pure pattern methods are permitted.",
            {
                "pattern": pattern_name,
                "allowed_methods": sorted(ALLOWED_PATTERN_METHODS.get(pattern_name, frozenset())),
                "readable_properties": sorted(name for name, value in vars(pattern_class).items() if isinstance(value, property)),
            },
        )
    member = getattr(pattern, member_name)
    keyword_args = _no_settle_wait_if_accepted(member)
    try:
        result = member(*args, **keyword_args)
    except TypeError as exc:
        raise ControllerError("INVALID_REQUEST", f"Bad arguments for {pattern_name}.{member_name}: {exc}", {"args": args}) from exc
    return {"pattern": pattern_name, "member": member_name, "result": _jsonable(result)}


def _no_settle_wait_if_accepted(member: Any) -> dict[str, Any]:
    parameters = inspect.signature(member).parameters
    if "waitTime" in parameters:
        return {"waitTime": _NO_SETTLE_WAIT}
    return {}


def _jsonable(value: Any) -> Any:
    if value is None or isinstance(value, (bool, int, float, str)):
        return value
    if isinstance(value, auto.Control):
        return describe(value, None, include_patterns=False)
    if isinstance(value, (list, tuple)):
        return [_jsonable(item) for item in value]
    return str(value)
