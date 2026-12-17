from __future__ import annotations

import asyncio
from pathlib import Path

import pytest

from computer_controller.modules.dbc.backends import CHROMIUM_CHROME
from computer_controller.modules.dbc.browser import DOM_SNAPSHOT_HELPER, BrowserSession
from computer_controller.modules.dbc.config import ControllerSettings
from computer_controller.modules.dbc.models import BrowserState, DomSnapshotBody, DomSnapshotNode, DomSnapshotRequest


def build_settings() -> ControllerSettings:
    return ControllerSettings(
        host="127.0.0.1",
        port=8000,
        auth_mode="disabled",
        bearer_token=None,
        default_browser_type="edge",
        default_browser_backend="edge",
        browser_executable=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        attach_mode_default="attach",
        artifact_dir=Path("artifacts"),
        user_data_root=Path("profiles"),
        chrome_attach_profile_dir=Path("chrome-attachable-profile"),
        bind_localhost_only=True,
    )


def make_session() -> BrowserSession:
    return BrowserSession(
        settings=build_settings(),
        session_id="sess-snap",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-snap",
    )


def make_request(**kwargs) -> DomSnapshotRequest:
    defaults = dict(
        scope_selector="body",
        include_visible_text=True,
        include_interactables=True,
        max_nodes=400,
    )
    defaults.update(kwargs)
    return DomSnapshotRequest(**defaults)


def fake_browser_state(url: str = "https://example.com", title: str = "Example"):
    async def _state(self) -> BrowserState:
        return BrowserState(url=url, title=title, active_tab_id="tab-snap")
    return _state


def fake_viewport_offsets(x: int = 0, y: int = 80):
    async def _offsets(self) -> dict:
        return {"x": x, "y": y}
    return _offsets


def test_dom_snapshot_truncated_true_when_budget_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python layer surfaces truncated=True when the JS main-loop budget is exhausted."""
    session = make_session()
    nodes = [
        {"node_id": f"n{i}", "role": None, "text": f"node {i}", "selector_hint": "div", "visible": True, "enabled": True}
        for i in range(1, 401)
    ]

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": nodes, "truncated": True}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert result["truncated"] is True
    assert len(result["nodes"]) == 400


def test_dom_snapshot_truncated_false_when_budget_not_exhausted(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python layer surfaces truncated=False when traversal completes within budget."""
    session = make_session()
    nodes = [
        {"node_id": "n1", "role": "link", "text": "Home", "selector_hint": "a[href='/']", "visible": True, "enabled": True},
        {"node_id": "n2", "role": "button", "text": "Login", "selector_hint": "button", "visible": True, "enabled": True},
    ]

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": nodes, "truncated": False}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert result["truncated"] is False
    assert len(result["nodes"]) == 2


def test_dom_snapshot_implied_roles_passed_through_for_native_elements(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    impliedRole() in the JS helper returns the ARIA-implied role for native elements that
    carry no explicit role= attribute. The Python layer must pass these through unmodified.

    Mappings exercised (JS impliedRole logic):
      input (default / type=text)  -> "textbox"
      input[type=search]           -> "searchbox"
      input[type=checkbox]         -> "checkbox"
      input[type=radio]            -> "radio"
      input[type=submit]           -> "button"
      button                       -> "button"
      a                            -> "link"
      select                       -> "combobox"
      textarea                     -> "textbox"
    """
    session = make_session()
    nodes = [
        {"node_id": "n1", "role": "textbox",   "text": None,     "selector_hint": "input[name='q']",          "visible": True, "enabled": True},
        {"node_id": "n2", "role": "searchbox",  "text": None,     "selector_hint": "input[name='search']",     "visible": True, "enabled": True},
        {"node_id": "n3", "role": "checkbox",   "text": None,     "selector_hint": "input[name='agree']",      "visible": True, "enabled": True},
        {"node_id": "n4", "role": "radio",      "text": None,     "selector_hint": "input[name='choice']",     "visible": True, "enabled": True},
        {"node_id": "n5", "role": "button",     "text": "Submit", "selector_hint": "input[type='submit']",     "visible": True, "enabled": True},
        {"node_id": "n6", "role": "button",     "text": "Cancel", "selector_hint": "button",                  "visible": True, "enabled": True},
        {"node_id": "n7", "role": "link",       "text": "Home",   "selector_hint": "a[href='/']",             "visible": True, "enabled": True},
        {"node_id": "n8", "role": "combobox",   "text": None,     "selector_hint": "select[name='country']",  "visible": True, "enabled": True},
        {"node_id": "n9", "role": "textbox",    "text": None,     "selector_hint": "textarea[name='msg']",    "visible": True, "enabled": True},
    ]

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": nodes, "truncated": False}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    roles = [n["role"] for n in result["nodes"]]
    assert roles == ["textbox", "searchbox", "checkbox", "radio", "button", "button", "link", "combobox", "textbox"]


def test_dom_snapshot_aria_hidden_subtrees_excluded(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The TreeWalker uses NodeFilter.FILTER_REJECT on any element whose aria-hidden="true",
    skipping it and its entire subtree. This prevents ad containers, consent popups, and
    decorative overlays from consuming the 400-node budget before real content is reached.

    This test verifies the Python layer handles a result set where aria-hidden subtrees have
    already been excluded by the JS filter — simulating a page with many hidden containers
    (e.g. Yahoo Finance) where only the meaningful interactive nodes survive.
    """
    session = make_session()
    # Simulates a page where 200+ aria-hidden nodes (ad wrappers, consent overlays) were
    # rejected by the TreeWalker filter; only the 3 visible content nodes remain.
    visible_nodes = [
        {"node_id": "n1", "role": "textbox", "text": None,       "selector_hint": "input[name='symbol']", "visible": True, "enabled": True},
        {"node_id": "n2", "role": "button",  "text": "Search",   "selector_hint": "button#search-btn",   "visible": True, "enabled": True},
        {"node_id": "n3", "role": "link",    "text": "Markets",  "selector_hint": "a[href='/markets']",   "visible": True, "enabled": True},
    ]

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": visible_nodes, "truncated": False}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state(url="https://finance.yahoo.com", title="Yahoo Finance"))
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert len(result["nodes"]) == 3
    assert result["nodes"][0]["role"] == "textbox"
    assert result["nodes"][1]["role"] == "button"
    assert result["nodes"][2]["role"] == "link"
    assert result["truncated"] is False


def test_dom_snapshot_prioritized_packing_surfaces_primary_nodes_within_budget(monkeypatch: pytest.MonkeyPatch) -> None:
    """
    The JS helper now packs snapshot nodes in priority order rather than raw DOM order:
    visible interactables and semantic/leaf content first, visible generic content second,
    invisible interactables last.

    This test verifies the Python layer preserves a result where the high-value nodes fit
    inside the requested budget and lower-priority content is deferred out of the snapshot.
    """
    session = make_session()
    prioritized_nodes = [
        {"node_id": "n1", "role": "textbox", "text": None, "selector_hint": "input[name='symbol']", "visible": True, "enabled": True},
        {"node_id": "n2", "role": None, "text": "NVDA", "selector_hint": "#quote-heading", "visible": True, "enabled": True},
        {"node_id": "n3", "role": None, "text": "118.42", "selector_hint": "#quote-price", "visible": True, "enabled": True},
    ]

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": prioritized_nodes, "truncated": True}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert result["truncated"] is True
    assert [node["selector_hint"] for node in result["nodes"]] == ["input[name='symbol']", "#quote-heading", "#quote-price"]


def test_dom_snapshot_includes_url_title_and_viewport_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    """Python layer populates response metadata from browser state and viewport geometry."""
    session = make_session()

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": [], "truncated": False}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state(url="https://finance.yahoo.com/quote/NVDA", title="NVDA Stock"))
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets(x=0, y=112))

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert result["url"] == "https://finance.yahoo.com/quote/NVDA"
    assert result["title"] == "NVDA Stock"
    assert result["viewport_physical_offset_x"] == 0
    assert result["viewport_physical_offset_y"] == 112
    assert result["snapshot_id"].startswith("dom_")


def test_dom_snapshot_handles_bare_array_result(monkeypatch: pytest.MonkeyPatch) -> None:
    """Backwards-compat: if JS returns a bare array instead of {nodes, truncated}, Python handles it gracefully."""
    session = make_session()
    nodes = [{"node_id": "n1", "role": "button", "text": "Go", "selector_hint": "button", "visible": True, "enabled": True}]

    async def fake_evaluate(self, expression: str, arg=None):
        return nodes  # bare list, not wrapped in {nodes, truncated}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert result["nodes"] == nodes
    assert result["truncated"] is False


# --- DomSnapshotBody model tests ---

def test_dom_snapshot_body_accepts_truncated_true() -> None:
    """DomSnapshotBody must accept truncated=True — regression guard for the
    extra='forbid' validation error that broke dbc_get_dom_snapshot in production."""
    body = DomSnapshotBody(
        snapshot_id="dom_abc123",
        url="https://finance.yahoo.com",
        title="Yahoo Finance",
        nodes=[DomSnapshotNode(node_id="n1", role="textbox", text=None, selector_hint="input", visible=True, enabled=True)],
        truncated=True,
        viewport_physical_offset_x=0,
        viewport_physical_offset_y=80,
    )
    assert body.truncated is True


def test_dom_snapshot_body_truncated_defaults_to_false() -> None:
    """truncated defaults to False so existing snapshots without the field remain valid."""
    body = DomSnapshotBody(
        snapshot_id="dom_abc124",
        url="https://example.com",
        title="Example",
        nodes=[],
        viewport_physical_offset_x=0,
        viewport_physical_offset_y=0,
    )
    assert body.truncated is False


def test_dom_snapshot_helper_contains_reject_and_skip_filters() -> None:
    """Regression guard for the TreeWalker filter policy in the helper source."""
    assert 'el.getAttribute("aria-hidden") === "true"' in DOM_SNAPSHOT_HELPER
    assert "el.hidden" in DOM_SNAPSHOT_HELPER
    assert 'el.hasAttribute("inert")' in DOM_SNAPSHOT_HELPER
    assert 'role === "presentation" || role === "none"' in DOM_SNAPSHOT_HELPER
    assert "NodeFilter.FILTER_SKIP" in DOM_SNAPSHOT_HELPER


def test_dom_snapshot_helper_uses_unique_or_null_selector_hints() -> None:
    """Snapshot selector hints should never fall back to bare tag selectors."""
    assert "return el.tagName.toLowerCase();" not in DOM_SNAPSHOT_HELPER
    assert 'const selector = `a[href=${JSON.stringify(el.getAttribute("href"))}]`;' in DOM_SNAPSHOT_HELPER
    assert "return null;" in DOM_SNAPSHOT_HELPER


def test_dom_snapshot_helper_prioritizes_main_content_and_overflow_interactables() -> None:
    """Main/article content is prioritized ahead of chrome, and invisible interactables are overflow-only."""
    assert 'const mainRegionSelector = "main, [role=\'main\'], article";' in DOM_SNAPSHOT_HELPER
    assert "const prioritizedNodes = [];" in DOM_SNAPSHOT_HELPER
    assert "const visibleGenericNodes = [];" in DOM_SNAPSHOT_HELPER
    assert "const invisibleInteractables = [];" in DOM_SNAPSHOT_HELPER


def test_dom_snapshot_helper_suppresses_wrapper_aggregate_text() -> None:
    """Wrapper text should come from direct text only unless the node is semantic or interactable."""
    assert "const directText = (el) => normalize(" in DOM_SNAPSHOT_HELPER
    assert "el.childElementCount === 0" in DOM_SNAPSHOT_HELPER
    assert "return directText(el);" in DOM_SNAPSHOT_HELPER


def test_dom_snapshot_passes_include_layout_to_helper_and_returns_viewport(monkeypatch: pytest.MonkeyPatch) -> None:
    session = make_session()
    captured = {}
    nodes = [{"node_id": "n1", "role": "button", "text": "Go", "selector_hint": "button", "visible": True, "enabled": True,
              "rect": {"x": 10, "y": 20, "width": 30, "height": 40}}]
    viewport = {"width": 1280, "height": 720, "scroll_x": 0, "scroll_y": 0, "device_pixel_ratio": 1}

    async def fake_evaluate(self, expression: str, arg=None):
        captured["arg"] = arg
        return {"nodes": nodes, "truncated": False, "viewport": viewport}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request(include_layout=True)))

    assert captured["arg"]["include_layout"] is True
    assert result["nodes"][0]["rect"] == {"x": 10, "y": 20, "width": 30, "height": 40}
    assert result["viewport"] == viewport
    DomSnapshotBody(**result)


def test_dom_snapshot_without_layout_adds_no_viewport_key(monkeypatch: pytest.MonkeyPatch) -> None:
    session = make_session()

    async def fake_evaluate(self, expression: str, arg=None):
        return {"nodes": [], "truncated": False}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "get_browser_state", fake_browser_state())
    monkeypatch.setattr(BrowserSession, "get_viewport_physical_offsets", fake_viewport_offsets())

    result = asyncio.run(session.dom_snapshot(make_request()))

    assert make_request().include_layout is False
    assert "viewport" not in result


LOCKED_SCREEN_GEOMETRY = {
    "screenX": 0,
    "screenY": 0,
    "outerWidth": 0,
    "outerHeight": 0,
    "innerHeight": 854,
    "devicePixelRatio": 1,
}
DBC_WINDOW_BOUNDS = {"left": 1969, "top": -253, "width": 1707, "height": 983, "windowState": "normal"}


class FakeWindowConnection:
    def __init__(self, websocket_url: str, bounds: dict, sent: list) -> None:
        self._bounds = bounds
        self._sent = sent

    async def __aenter__(self) -> "FakeWindowConnection":
        return self

    async def __aexit__(self, exc_type, exc, tb) -> None:
        return None

    async def send(self, method: str, params: dict | None = None) -> dict:
        self._sent.append((method, params))
        if method == "Browser.getWindowForTarget":
            return {"windowId": 1, "bounds": self._bounds}
        return {}


def stub_page_geometry_and_window(monkeypatch: pytest.MonkeyPatch, geometry: dict, bounds: dict) -> list:
    sent: list = []

    async def fake_evaluate(self, expression: str, arg=None):
        return geometry

    async def fake_websocket_url(self) -> str:
        return "ws://fake/devtools/page/tab-snap"

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", fake_websocket_url)
    monkeypatch.setattr(
        "computer_controller.modules.dbc.browser.CdpPageConnection",
        lambda websocket_url: FakeWindowConnection(websocket_url, bounds, sent),
    )
    return sent


def test_viewport_offsets_follow_window_bounds_when_page_reports_zero_outer_size(monkeypatch: pytest.MonkeyPatch) -> None:
    session = make_session()
    stub_page_geometry_and_window(monkeypatch, LOCKED_SCREEN_GEOMETRY, DBC_WINDOW_BOUNDS)

    offsets = asyncio.run(session.get_viewport_physical_offsets())

    assert offsets == {"x": 1969, "y": -253 + (983 - 854)}


def test_viewport_offsets_pin_window_bounds_as_dips_times_device_pixel_ratio_on_a_scaled_monitor(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = make_session()
    scaled_geometry = {**LOCKED_SCREEN_GEOMETRY, "innerHeight": 569, "devicePixelRatio": 1.5}
    bounds_in_dips = {"left": 1312, "top": -168, "width": 1138, "height": 655, "windowState": "normal"}
    stub_page_geometry_and_window(monkeypatch, scaled_geometry, bounds_in_dips)

    offsets = asyncio.run(session.get_viewport_physical_offsets())

    assert offsets == {"x": int(1312 * 1.5), "y": int(-168 * 1.5 + (655 - 569) * 1.5)}


def test_viewport_offsets_keep_page_geometry_when_window_bounds_are_unavailable(monkeypatch: pytest.MonkeyPatch) -> None:
    session = make_session()
    stub_page_geometry_and_window(monkeypatch, LOCKED_SCREEN_GEOMETRY, DBC_WINDOW_BOUNDS)

    async def failing_send(self, method: str, params: dict | None = None) -> dict:
        raise RuntimeError({"code": -32601, "message": "'Browser.getWindowForTarget' wasn't found"})

    monkeypatch.setattr(FakeWindowConnection, "send", failing_send)

    offsets = asyncio.run(session.get_viewport_physical_offsets())

    assert offsets == {"x": 0, "y": -854}


def test_viewport_offsets_keep_page_geometry_when_page_reports_outer_size(monkeypatch: pytest.MonkeyPatch) -> None:
    session = make_session()
    unlocked_geometry = {
        "screenX": 100,
        "screenY": 50,
        "outerWidth": 1280,
        "outerHeight": 900,
        "innerHeight": 780,
        "devicePixelRatio": 1.5,
    }
    sent = stub_page_geometry_and_window(monkeypatch, unlocked_geometry, DBC_WINDOW_BOUNDS)

    offsets = asyncio.run(session.get_viewport_physical_offsets())

    assert offsets == {"x": 150, "y": 255}
    assert sent == []


def test_dom_snapshot_helper_reports_layout_only_when_requested() -> None:
    assert "if (payload.include_layout) node.rect = layoutRect(candidate.el);" in DOM_SNAPSHOT_HELPER
    assert "if (payload.include_layout) {" in DOM_SNAPSHOT_HELPER
    assert "el.getBoundingClientRect()" in DOM_SNAPSHOT_HELPER
