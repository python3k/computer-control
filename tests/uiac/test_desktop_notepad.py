from __future__ import annotations

import subprocess
import time
import uuid
from typing import Any

import pytest

from .desktop_support import GuardedUiacClient, UiacClient

pytestmark = pytest.mark.e2e

NOTEPAD_PROCESS = "Notepad.exe"
TARGET_PROCESS = NOTEPAD_PROCESS
EMPTY_TAB_NAME = "Untitled. Unmodified."


def document_selector(scope: dict[str, Any]) -> dict[str, Any]:
    return {"scope": scope, "control_type": "Document", "class_name": "RichEditD2DPT"}


def tab_list_selector(scope: dict[str, Any]) -> dict[str, Any]:
    return {"scope": scope, "automation_id": "TabListView"}


def read_selected_tabs(uiac: UiacClient | GuardedUiacClient, scope: dict[str, Any]) -> list[str]:
    return uiac.ok("/get", {"selector": tab_list_selector(scope)})["element"]["selection"]


def count_tabs(uiac: UiacClient | GuardedUiacClient, scope: dict[str, Any]) -> int:
    found = uiac.ok("/find", {"selector": {"scope": scope, "control_type": "TabItem"}, "all": True, "max_results": 500})
    return len(found["elements"])


@pytest.fixture
def fresh_notepad_tab(uiac: UiacClient, guarded: GuardedUiacClient):
    windows = uiac.ok("/windows", {"process": NOTEPAD_PROCESS})["windows"]
    opened_here = not windows
    if opened_here:
        subprocess.Popen(["notepad.exe"])
        uiac.ok("/wait", {"selector": {"scope": {"process": NOTEPAD_PROCESS}}, "condition": "exists", "timeout_ms": 15000})
        windows = uiac.ok("/windows", {"process": NOTEPAD_PROCESS})["windows"]
        time.sleep(1)
    scope = {"hwnd": windows[0]["hwnd"]}
    tabs_before = count_tabs(guarded, scope)

    guarded.ok("/invoke", {"selector": {"scope": scope, "automation_id": "AddButton", "control_type": "Button"}})
    guarded.ok("/wait", {"selector": document_selector(scope), "condition": "value_equals", "value": "", "timeout_ms": 5000})
    selected = read_selected_tabs(guarded, scope)
    tabs_after = count_tabs(guarded, scope)
    if selected != [EMPTY_TAB_NAME] or tabs_after != tabs_before + 1:
        pytest.fail(f"New empty tab not confirmed (selected={selected}, tabs {tabs_before}->{tabs_after}); refusing to write.")

    yield uiac, scope

    close_own_tab(guarded, scope)
    if opened_here:
        uiac.ok("/pattern", {"selector": {"scope": scope}, "pattern": "WindowPattern", "method": "Close"})


def close_own_tab(uiac: UiacClient | GuardedUiacClient, scope: dict[str, Any]) -> None:
    uiac.ok("/set-value", {"selector": document_selector(scope), "value": ""})
    uiac.ok("/wait", {"selector": {"scope": scope, "control_type": "TabItem", "name": EMPTY_TAB_NAME}, "condition": "exists"})
    close_button = {"scope": {**scope, "parent": tab_list_selector(scope)}, "automation_id": "CloseButton"}
    uiac.ok("/invoke", {"selector": close_button})
    save_prompt = uiac.call(
        "/wait",
        {"selector": {"scope": scope, "name": "Don't save", "control_type": "Button"}, "condition": "exists", "timeout_ms": 1000},
    )
    if save_prompt["ok"]:
        uiac.ok("/invoke", {"selector": {"scope": scope, "name": "Don't save", "control_type": "Button"}})


def test_expand_and_collapse_file_menu(fresh_notepad_tab, guarded: GuardedUiacClient) -> None:
    _, scope = fresh_notepad_tab
    uiac = guarded
    file_menu = {"scope": scope, "automation_id": "File", "control_type": "MenuItem"}

    expanded = uiac.ok("/expand", {"selector": file_menu})["result"]
    collapsed = uiac.ok("/collapse", {"selector": file_menu})["result"]

    assert expanded == {"expand_collapse_state": "expanded"}
    assert collapsed == {"expand_collapse_state": "collapsed"}


def test_set_value_writes_text_and_get_reads_it_back(fresh_notepad_tab, guarded: GuardedUiacClient) -> None:
    _, scope = fresh_notepad_tab
    uiac = guarded
    text = f"UIAC pixel-free test {uuid.uuid4().hex[:8]}"

    set_result = uiac.ok("/set-value", {"selector": document_selector(scope), "value": text})["result"]
    uiac.ok("/wait", {"selector": document_selector(scope), "condition": "value_equals", "value": text})
    state = uiac.ok("/get", {"selector": document_selector(scope)})["element"]

    assert set_result == {"value": text}
    assert state["value"] == text
    assert state["text"].rstrip("\r\n") == text
