from __future__ import annotations

import subprocess
import time
from typing import Any

import pytest

from .desktop_support import GuardedUiacClient, UiacClient

pytestmark = pytest.mark.e2e

TARGET_PROCESS = "ApplicationFrameHost.exe"

CALCULATOR_SCOPE = {"window_title": "Calculator", "process": "ApplicationFrameHost.exe"}
RESULT_SELECTOR = {"scope": CALCULATOR_SCOPE, "automation_id": "CalculatorResults"}


def button(automation_id: str) -> dict[str, Any]:
    return {"scope": CALCULATOR_SCOPE, "automation_id": automation_id, "control_type": "Button"}


@pytest.fixture(scope="module")
def calculator(uiac: UiacClient) -> None:
    existing = uiac.ok("/windows", {"title_contains": "Calculator", "process": "ApplicationFrameHost.exe"})["windows"]
    opened_here = not existing
    if opened_here:
        subprocess.Popen(["calc.exe"])
    uiac.ok("/wait", {"selector": RESULT_SELECTOR, "condition": "exists", "timeout_ms": 15000})
    time.sleep(1)
    yield None
    if opened_here:
        uiac.ok(
            "/pattern",
            {"selector": {"scope": CALCULATOR_SCOPE}, "pattern": "WindowPattern", "method": "Close"},
        )
        uiac.ok("/wait", {"selector": {"scope": CALCULATOR_SCOPE}, "condition": "not_exists", "timeout_ms": 10000})


def press(uiac: GuardedUiacClient, *automation_ids: str) -> None:
    for automation_id in automation_ids:
        uiac.ok("/invoke", {"selector": button(automation_id)})


def clear_calculator(uiac: GuardedUiacClient) -> None:
    for automation_id in ("clearEntryButton", "clearButton"):
        payload = uiac.call("/invoke", {"selector": button(automation_id), "timeout_ms": 0})
        assert payload["ok"] or payload["error"]["code"] == "ELEMENT_NOT_FOUND", payload
    uiac.ok("/wait", {"selector": RESULT_SELECTOR, "condition": "value_equals", "field": "name", "value": "Display is 0"})


def test_invoke_buttons_computes_sum_without_pixels(calculator: None, guarded: GuardedUiacClient) -> None:
    clear_calculator(guarded)
    press(guarded, "num1Button", "num2Button", "plusButton", "num3Button", "num0Button", "equalButton")

    waited = guarded.ok(
        "/wait",
        {"selector": RESULT_SELECTOR, "condition": "value_equals", "field": "name", "value": "Display is 42", "timeout_ms": 5000},
    )
    state = guarded.ok("/get", {"selector": RESULT_SELECTOR})["element"]

    assert waited["element"]["name"] == "Display is 42"
    assert state["name"] == "Display is 42"


def test_find_by_name_returns_reusable_selector(calculator: None, guarded: GuardedUiacClient) -> None:
    found = guarded.ok("/find", {"selector": {"scope": CALCULATOR_SCOPE, "name": "Equals", "control_type": "Button"}})
    element = found["elements"][0]

    assert element["automation_id"] == "equalButton"
    assert "InvokePattern" in element["patterns"]
    assert guarded.ok("/find", {"selector": element["selector"]})["elements"][0]["automation_id"] == "equalButton"


def test_tree_selectors_resolve_back_to_their_node(calculator: None, guarded: GuardedUiacClient) -> None:
    tree = guarded.ok("/tree", {"scope": CALCULATOR_SCOPE, "max_depth": 8, "max_nodes": 400, "include_patterns": False})["tree"]
    digit_texts = [node for node in walk(tree["root"]) if node["control_type"] == "Text" and node["name"] == "7"]

    assert digit_texts, "expected the number-pad text '7' in the tree"
    resolved = guarded.ok("/find", {"selector": digit_texts[0]["selector"]})["elements"][0]
    assert resolved["rect"] == digit_texts[0]["rect"]


def test_toggle_flips_and_sets_state(calculator: None, guarded: GuardedUiacClient) -> None:
    toggle_selector = button("ftoeButton")
    first = guarded.ok("/toggle", {"selector": toggle_selector, "state": "on"})["result"]["toggle_state"]
    second = guarded.ok("/toggle", {"selector": toggle_selector})["result"]["toggle_state"]

    assert (first, second) == ("on", "off")


def test_select_switches_history_and_memory_tabs(calculator: None, guarded: GuardedUiacClient) -> None:
    memory_tab = {"scope": CALCULATOR_SCOPE, "automation_id": "MemoryLabel"}
    history_tab = {"scope": CALCULATOR_SCOPE, "automation_id": "HistoryLabel"}

    memory_result = guarded.ok("/select", {"selector": memory_tab})["result"]
    history_result = guarded.ok("/select", {"selector": history_tab})["result"]

    assert memory_result == {"is_selected": True}
    assert history_result == {"is_selected": True}


def test_scroll_into_view_uses_scroll_item_pattern(calculator: None, guarded: GuardedUiacClient) -> None:
    result = guarded.ok("/scroll-into-view", {"selector": button("num5Button")})["result"]

    assert result == {"scrolled_into_view": True}


def test_pattern_escape_hatch_reads_property(calculator: None, guarded: GuardedUiacClient) -> None:
    guarded.ok("/toggle", {"selector": button("ftoeButton"), "state": "off"})

    result = guarded.ok(
        "/pattern",
        {"selector": button("ftoeButton"), "pattern": "TogglePattern", "method": "ToggleState"},
    )["result"]

    assert result["result"] == 0


def test_ambiguous_selector_lists_candidates(calculator: None, guarded: GuardedUiacClient) -> None:
    payload = guarded.call("/find", {"selector": {"scope": CALCULATOR_SCOPE, "control_type": "Button"}, "timeout_ms": 0})

    assert payload["ok"] is False
    assert payload["error"]["code"] == "AMBIGUOUS_MATCH"
    assert [candidate["selector"]["index"] for candidate in payload["error"]["details"]["candidates"]][:3] == [0, 1, 2]


def test_unsupported_pattern_is_reported(calculator: None, guarded: GuardedUiacClient) -> None:
    payload = guarded.call("/toggle", {"selector": button("equalButton")})

    assert payload["ok"] is False
    assert payload["error"]["code"] == "PATTERN_NOT_SUPPORTED"
    assert "InvokePattern" in payload["error"]["details"]["supported_patterns"]


def test_missing_element_is_reported(calculator: None, guarded: GuardedUiacClient) -> None:
    payload = guarded.call("/invoke", {"selector": button("noSuchButton"), "timeout_ms": 200})

    assert payload["ok"] is False
    assert payload["error"]["code"] == "ELEMENT_NOT_FOUND"


def test_wait_times_out_when_value_never_matches(calculator: None, guarded: GuardedUiacClient) -> None:
    payload = guarded.call(
        "/wait",
        {"selector": RESULT_SELECTOR, "condition": "value_equals", "field": "name", "value": "Display is never", "timeout_ms": 300},
    )

    assert payload["ok"] is False
    assert payload["error"]["code"] == "TIMEOUT"


@pytest.mark.parametrize(
    ("pattern", "method"),
    [("WindowPattern", "SetWindowVisualState"), ("InvokePattern", "_InvokePattern__noexist"), ("TogglePattern", "__init__")],
)
def test_pattern_escape_hatch_refuses_members_outside_allow_list(
    calculator: None, guarded: GuardedUiacClient, pattern: str, method: str
) -> None:
    selector = {"scope": CALCULATOR_SCOPE} if pattern == "WindowPattern" else button("equalButton" if pattern == "InvokePattern" else "ftoeButton")

    payload = guarded.call("/pattern", {"selector": selector, "pattern": pattern, "method": method, "args": [2]})

    assert payload["ok"] is False
    assert payload["error"]["code"] == "INVALID_REQUEST"


def walk(node: dict[str, Any]):
    yield node
    for child in node.get("children", []):
        yield from walk(child)
