from __future__ import annotations

import hashlib
import json
from typing import Any, Iterator

from .elements import control_type_of, read_document, require_pattern

_MAX_WATCHED_TEXT_LENGTH = 100_000


def observe(control: Any, watched: str, max_nodes: int) -> dict[str, Any]:
    if watched == "name":
        state: dict[str, Any] = {"name": control.Name}
    elif watched == "value":
        value_pattern = require_pattern(control, "ValuePattern")
        state = {"value": value_pattern.Value}
    elif watched == "text":
        document = read_document(control, _MAX_WATCHED_TEXT_LENGTH)
        state = {"text": document["text"], "truncated": document["truncated"]}
    else:
        subtree = _subtree_state(control, max_nodes)
        fingerprint = fingerprint_of(subtree)
        nodes = subtree.pop("nodes")
        return {"fingerprint": fingerprint, "state": {**subtree, "node_count": len(nodes)}}
    return {"fingerprint": fingerprint_of(state), "state": state}


def fingerprint_of(state: dict[str, Any]) -> str:
    serialized = json.dumps(state, sort_keys=True, ensure_ascii=False)
    digest = hashlib.sha1(serialized.encode("utf-8"))
    return digest.hexdigest()[:16]


def _subtree_state(root: Any, max_nodes: int) -> dict[str, Any]:
    nodes = []
    truncated = False
    for depth, control in _walk_depth_first(root):
        if len(nodes) >= max_nodes:
            truncated = True
            break
        nodes.append((depth, control_type_of(control), control.AutomationId, control.Name))
    texts = [name for _, _, _, name in nodes if name]
    return {"nodes": nodes, "texts": texts, "truncated": truncated}


def _walk_depth_first(root: Any) -> Iterator[tuple[int, Any]]:
    stack = [(0, root)]
    while stack:
        depth, control = stack.pop()
        yield depth, control
        children = list(_children(control))
        stack.extend((depth + 1, child) for child in reversed(children))


def _children(control: Any) -> Iterator[Any]:
    child = control.GetFirstChildControl()
    while child is not None:
        yield child
        child = child.GetNextSiblingControl()
