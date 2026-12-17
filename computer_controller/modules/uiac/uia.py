from __future__ import annotations

import ctypes
from collections import Counter, deque
from typing import Any, Iterator

import uiautomation as auto

from .elements import control_type_of, describe, identity_of, process_name_of, rect_of
from .errors import ControllerError
from .models import Scope, Selector

_FIND_MAX_DEPTH = 64
_FIND_MAX_VISITED = 50_000
_AMBIGUITY_CANDIDATE_LIMIT = 10
_CRITERIA_FIELDS = ("name", "control_type", "automation_id", "class_name")
_INDEX_FIELD_SETS: tuple[tuple[str, ...], ...] = (
    ("automation_id", "control_type"),
    ("control_type",),
    ("control_type", "class_name"),
    ("name", "control_type"),
    ("name", "control_type", "class_name"),
)


def list_windows(title_contains: str | None = None, process: str | None = None) -> list[dict[str, Any]]:
    windows = []
    for window in _top_level_windows():
        summary = _window_summary(window)
        if title_contains and title_contains.lower() not in summary["title"].lower():
            continue
        if process and (summary["process"] or "").lower() != process.lower():
            continue
        windows.append(summary)
    return windows


def find_elements(selector: Selector, limit: int) -> list[dict[str, Any]]:
    criteria = _criteria_of(selector)
    root = _resolve_root(selector.scope)
    if not criteria:
        return [describe(root, _selector_payload(selector.scope, {}, None))]
    matches = _search(root, criteria, limit)
    return [
        describe(control, _selector_payload(selector.scope, criteria, index))
        for index, control in enumerate(matches)
    ]


def resolve_one(selector: Selector) -> auto.Control:
    criteria = _criteria_of(selector)
    root = _resolve_root(selector.scope)
    if not criteria:
        return root
    if selector.index is not None:
        matches = _search(root, criteria, selector.index + 1)
        if len(matches) <= selector.index:
            raise _element_not_found(selector, len(matches))
        return matches[selector.index]
    matches = _search(root, criteria, _AMBIGUITY_CANDIDATE_LIMIT)
    if not matches:
        raise _element_not_found(selector, 0)
    if len(matches) > 1:
        raise ControllerError(
            "AMBIGUOUS_MATCH",
            f"Selector matched {len(matches)}{'+' if len(matches) == _AMBIGUITY_CANDIDATE_LIMIT else ''} elements; add 'index' or narrow it.",
            {
                "candidates": [
                    describe(control, _selector_payload(selector.scope, criteria, index), include_patterns=False)
                    for index, control in enumerate(matches)
                ]
            },
        )
    return matches[0]


def dump_tree(scope: Scope | None, max_depth: int, max_nodes: int, include_patterns: bool) -> dict[str, Any]:
    root = _resolve_root(scope)
    seen_keys: Counter[tuple[Any, ...]] = Counter()
    root_node = _tree_node(root, scope, seen_keys, include_patterns)
    queue: deque[tuple[auto.Control, dict[str, Any], int]] = deque([(root, root_node, 0)])
    node_count = 1
    truncated = False
    while queue:
        control, node, depth = queue.popleft()
        if depth >= max_depth:
            if control.GetFirstChildControl() is not None:
                node["has_more_children"] = True
            continue
        node["children"] = []
        for child in _children(control):
            if node_count >= max_nodes:
                truncated = True
                node["has_more_children"] = True
                break
            child_node = _tree_node(child, scope, seen_keys, include_patterns)
            node["children"].append(child_node)
            queue.append((child, child_node, depth + 1))
            node_count += 1
    return {"root": root_node, "node_count": node_count, "truncated": truncated}


def _tree_node(
    control: auto.Control,
    scope: Scope | None,
    seen_keys: Counter[tuple[Any, ...]],
    include_patterns: bool,
) -> dict[str, Any]:
    identity = identity_of(control)
    criteria = _derived_criteria(identity)
    criteria_key = _criteria_key(tuple(criteria), criteria)
    index = seen_keys[criteria_key]
    for field_set in _INDEX_FIELD_SETS:
        seen_keys[_criteria_key(field_set, identity)] += 1
    return describe(control, _selector_payload(scope, criteria, index), include_patterns)


def _derived_criteria(identity: dict[str, Any]) -> dict[str, str]:
    if identity["automation_id"]:
        return {"automation_id": identity["automation_id"], "control_type": identity["control_type"]}
    criteria = {"name": identity["name"], "control_type": identity["control_type"], "class_name": identity["class_name"]}
    return {field: value for field, value in criteria.items() if value}


def _criteria_key(field_set: tuple[str, ...], values: dict[str, Any]) -> tuple[Any, ...]:
    normalized_values = tuple(_comparable(field, values.get(field)) for field in field_set)
    return (field_set, normalized_values)


def _comparable(field: str, value: Any) -> Any:
    if field == "control_type" and isinstance(value, str):
        return value.lower().removesuffix("control")
    return value


def _criteria_of(selector: Selector) -> dict[str, str]:
    criteria = {field: getattr(selector, field) for field in _CRITERIA_FIELDS}
    present = {field: value for field, value in criteria.items() if value is not None}
    if not present and not _narrows(selector.scope):
        raise ControllerError(
            "BAD_SELECTOR",
            "Selector needs at least one of name, control_type, automation_id, class_name, or a scope.",
            {"selector": selector.model_dump(exclude_none=True)},
        )
    return present


def _narrows(scope: Scope | None) -> bool:
    if scope is None:
        return False
    return any(value is not None for value in (scope.window_title, scope.process, scope.hwnd, scope.parent))


def _selector_payload(scope: Scope | None, criteria: dict[str, str], index: int | None) -> dict[str, Any]:
    payload: dict[str, Any] = {}
    if scope is not None:
        payload["scope"] = scope.model_dump(exclude_none=True)
    payload.update(criteria)
    if index is not None:
        payload["index"] = index
    return payload


def _search(root: auto.Control, criteria: dict[str, str], limit: int) -> list[auto.Control]:
    matches: list[auto.Control] = []
    for control in _walk_breadth_first(root):
        if _matches(control, criteria):
            matches.append(control)
            if len(matches) >= limit:
                break
    return matches


def _walk_breadth_first(root: auto.Control) -> Iterator[auto.Control]:
    queue: deque[tuple[auto.Control, int]] = deque([(root, 0)])
    visited = 0
    while queue and visited < _FIND_MAX_VISITED:
        control, depth = queue.popleft()
        visited += 1
        yield control
        if depth < _FIND_MAX_DEPTH:
            queue.extend((child, depth + 1) for child in _children(control))


def _children(control: auto.Control) -> Iterator[auto.Control]:
    child = control.GetFirstChildControl()
    while child is not None:
        yield child
        child = child.GetNextSiblingControl()


def _matches(control: auto.Control, criteria: dict[str, str]) -> bool:
    for field, expected in criteria.items():
        if field == "control_type":
            actual = control_type_of(control)
        elif field == "name":
            actual = control.Name
        elif field == "automation_id":
            actual = control.AutomationId
        else:
            actual = control.ClassName
        if _comparable(field, actual) != _comparable(field, expected):
            return False
    return True


def _resolve_root(scope: Scope | None) -> auto.Control:
    if scope is None:
        return auto.GetRootControl()
    if scope.parent is not None:
        parent_selector = scope.parent
        if parent_selector.scope is None:
            inherited_scope = Scope(window_title=scope.window_title, process=scope.process, hwnd=scope.hwnd)
            parent_selector = parent_selector.model_copy(update={"scope": inherited_scope})
        return resolve_one(parent_selector)
    if not _narrows(scope):
        return auto.GetRootControl()
    return _resolve_window(scope)


def _resolve_window(scope: Scope) -> auto.Control:
    if scope.hwnd is not None:
        is_window = ctypes.windll.user32.IsWindow(scope.hwnd)
        window = auto.ControlFromHandle(scope.hwnd) if is_window else None
        if window is None:
            raise ControllerError("WINDOW_NOT_FOUND", f"No window with hwnd {scope.hwnd}.", {"scope": scope.model_dump(exclude_none=True)})
        return window
    candidates = []
    for window in _top_level_windows():
        title = window.Name or ""
        if scope.window_title is not None and scope.window_title.lower() not in title.lower():
            continue
        if scope.process is not None and (process_name_of(window.ProcessId) or "").lower() != scope.process.lower():
            continue
        candidates.append(window)
    if not candidates:
        raise ControllerError("WINDOW_NOT_FOUND", "No top-level window matches the scope.", {"scope": scope.model_dump(exclude_none=True)})
    if len(candidates) > 1:
        raise ControllerError(
            "AMBIGUOUS_MATCH",
            f"Scope matched {len(candidates)} windows; narrow it with process or hwnd.",
            {"windows": [_window_summary(window) for window in candidates]},
        )
    return candidates[0]


def _top_level_windows() -> Iterator[auto.Control]:
    root = auto.GetRootControl()
    return _children(root)


def _window_summary(window: auto.Control) -> dict[str, Any]:
    return {
        "title": window.Name or "",
        "process": process_name_of(window.ProcessId),
        "process_id": window.ProcessId,
        "hwnd": window.NativeWindowHandle,
        "class_name": window.ClassName,
        "rect": rect_of(window),
    }


def _element_not_found(selector: Selector, match_count: int) -> ControllerError:
    return ControllerError(
        "ELEMENT_NOT_FOUND",
        "No element matches the selector." if match_count == 0 else f"Only {match_count} element(s) match; index {selector.index} is out of range.",
        {"selector": selector.model_dump(exclude_none=True), "match_count": match_count},
    )
