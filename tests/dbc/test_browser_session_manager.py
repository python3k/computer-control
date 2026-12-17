from __future__ import annotations

import asyncio
from dataclasses import dataclass, field
from pathlib import Path
from types import SimpleNamespace

import pytest

from computer_controller.modules.dbc.browser import BrowserSession, BrowserSessionManager
from computer_controller.modules.dbc.backends import CHROMIUM_CHROME
from computer_controller.modules.dbc.config import ControllerSettings
from computer_controller.modules.dbc.errors import ControllerError
from computer_controller.modules.dbc.models import SessionEnsureRequest, TargetDescriptor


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


def _make_target(target_id: str, url: str, title: str = "") -> SimpleNamespace:
    return SimpleNamespace(
        id=target_id,
        title=title,
        url=url,
        websocket_url=f"ws://{target_id}",
    )


class StartedListener:
    def __init__(self) -> None:
        self.started = False

    def start(self) -> None:
        self.started = True


@dataclass
class DummySession:
    session_id: str
    page_events: StartedListener = field(default_factory=StartedListener)


def test_reuse_or_create_launches_when_attach_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(browser_type="edge", headless=False, attach_policy="reuse_or_create")
    launched = {"called": False}

    async def fail_attach(_request, process=None):
        raise ControllerError("BROWSER_NOT_AVAILABLE", "attach failed")

    async def launch_attach(_request, *, force_new: bool):
        launched["called"] = True
        assert force_new is False
        return DummySession("sess_launch")

    monkeypatch.setattr(manager, "_attach_session", fail_attach)
    monkeypatch.setattr(manager, "_launch_and_attach_session", launch_attach)

    result = asyncio.run(manager.ensure_session(request))

    assert launched["called"] is True
    assert result.session_id == "sess_launch"


def test_reuse_or_create_launches_when_attach_times_out(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(browser_type="edge", headless=False, attach_policy="reuse_or_create")
    launched = {"called": False}

    async def fake_attach(_request, process=None):
        return DummySession("sess_attach")

    async def fake_launch_attach(_request, *, force_new: bool):
        launched["called"] = True
        assert force_new is False
        return DummySession("sess_launch")

    real_wait_for = asyncio.wait_for

    async def fake_wait_for(awaitable, timeout):
        if getattr(awaitable, "cr_code", None) is getattr(fake_attach, "__code__", None):
            awaitable.close()
            raise TimeoutError()
        return await real_wait_for(awaitable, timeout)

    monkeypatch.setattr(manager, "_attach_session", fake_attach)
    monkeypatch.setattr(manager, "_launch_and_attach_session", fake_launch_attach)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.asyncio.wait_for", fake_wait_for)

    result = asyncio.run(manager.ensure_session(request))

    assert launched["called"] is True
    assert result.session_id == "sess_launch"


def test_reuse_only_does_not_launch_when_attach_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(browser_type="edge", headless=False, attach_policy="reuse_only")
    launched = {"called": False}

    async def fail_attach(_request, process=None):
        raise ControllerError("SESSION_NOT_FOUND", "attach failed")

    async def launch_attach(_request, *, force_new: bool):
        launched["called"] = True
        return DummySession("sess_launch")

    monkeypatch.setattr(manager, "_attach_session", fail_attach)
    monkeypatch.setattr(manager, "_launch_and_attach_session", launch_attach)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(manager.ensure_session(request))

    assert exc_info.value.code == "SESSION_NOT_FOUND"
    assert launched["called"] is False


def test_explicit_session_id_does_not_reuse_different_existing_session() -> None:
    manager = BrowserSessionManager(build_settings())
    manager._sessions["sess_existing"] = DummySession("sess_existing")

    request = SessionEnsureRequest(
        session_id="sess_requested",
        browser_type="edge",
        headless=False,
        attach_policy="reuse_or_create",
    )

    result = manager._resolve_existing_session(request)

    assert result is None


def test_reuse_only_with_unknown_explicit_session_id_fails_without_browser_type_fallback(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = BrowserSessionManager(build_settings())
    manager._sessions["sess_existing"] = DummySession("sess_existing")
    request = SessionEnsureRequest(
        session_id="sess_requested",
        browser_type="edge",
        headless=False,
        attach_policy="reuse_only",
    )

    async def fail_attach(_request, process=None):
        raise ControllerError("SESSION_NOT_FOUND", "attach failed")

    monkeypatch.setattr(manager, "_attach_session", fail_attach)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(manager.ensure_session(request))

    assert exc_info.value.code == "SESSION_NOT_FOUND"


def test_reuse_or_create_with_unknown_explicit_session_id_creates_new_execution_handle(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    manager = BrowserSessionManager(build_settings())
    manager._sessions["sess_existing"] = DummySession("sess_existing")
    request = SessionEnsureRequest(
        session_id="sess_requested",
        browser_type="edge",
        headless=False,
        attach_policy="reuse_or_create",
        tab_disposition="new_tab",
        initial_url=None,
    )
    launched = {"called": False}

    async def fail_attach(_request, process=None):
        raise ControllerError("BROWSER_NOT_AVAILABLE", "attach failed")

    async def launch_attach(_request, *, force_new: bool):
        launched["called"] = True
        return DummySession("sess_requested")

    monkeypatch.setattr(manager, "_attach_session", fail_attach)
    monkeypatch.setattr(manager, "_launch_and_attach_session", launch_attach)

    result = asyncio.run(manager.ensure_session(request))

    assert launched["called"] is True
    assert result.session_id == "sess_requested"


def test_create_new_forces_launch_path(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(browser_type="chrome", headless=False, attach_policy="create_new")
    launched = {"called": False}

    async def launch_attach(_request, *, force_new: bool):
        launched["called"] = True
        assert force_new is True
        return DummySession("sess_create")

    monkeypatch.setattr(manager, "_launch_and_attach_session", launch_attach)

    result = asyncio.run(manager.ensure_session(request))

    assert launched["called"] is True
    assert result.session_id == "sess_create"
    assert result.page_events.started is True


def test_browser_session_activate_succeeds_when_cdp_activation_succeeds_but_window_focus_fails(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_chrome",
        session_label=None,
        browser_type="chrome",
        backend=CHROMIUM_CHROME,
        process=type("Proc", (), {"pid": 1234})(),
        debugging_port=9223,
        user_data_dir=None,
        active_tab_id="tab-1",
    )

    async def activate_target(self, target_id: str) -> None:
        assert target_id == "tab-1"

    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.activate_target", activate_target)
    monkeypatch.setattr("computer_controller.modules.dbc.browser._activate_window_for_pid", lambda pid: False)

    activated, active_tab_id = asyncio.run(session.activate())

    assert activated is True
    assert active_tab_id == "tab-1"


def test_attach_session_reuses_active_tab_by_default(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(browser_type="edge", headless=False, attach_policy="reuse_only")
    created = {"called": False}

    async def fake_wait_until_ready(self) -> None:
        self.active_tab_id = "existing-tab"

    async def fake_create_target(self, url: str):
        created["called"] = True
        return SimpleNamespace(id="new-tab")

    monkeypatch.setattr("computer_controller.modules.dbc.browser.BrowserSession.wait_until_ready", fake_wait_until_ready)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.BrowserSession._refresh_active_tab", lambda self: asyncio.sleep(0))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.create_target", fake_create_target)

    session = asyncio.run(manager._attach_session(request))

    assert created["called"] is False
    assert session.active_tab_id == "existing-tab"


def test_attach_session_creates_fresh_tab_when_requested(monkeypatch: pytest.MonkeyPatch) -> None:
    manager = BrowserSessionManager(build_settings())
    request = SessionEnsureRequest(
        browser_type="chrome",
        headless=False,
        attach_policy="reuse_only",
        tab_disposition="new_tab",
        initial_url=None,
    )

    async def fake_wait_until_ready(self) -> None:
        self.active_tab_id = "existing-tab"

    async def fake_refresh(self) -> None:
        return None

    async def fake_create_target(self, url: str):
        assert url == "about:blank"
        return SimpleNamespace(id="new-tab")

    async def fake_activate_target(self, target_id: str) -> None:
        assert target_id == "new-tab"

    monkeypatch.setattr("computer_controller.modules.dbc.browser.BrowserSession.wait_until_ready", fake_wait_until_ready)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.BrowserSession._refresh_active_tab", fake_refresh)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.create_target", fake_create_target)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.activate_target", fake_activate_target)

    session = asyncio.run(manager._attach_session(request))

    assert session.active_tab_id == "new-tab"


def test_list_tabs_rebinds_to_first_available_tab_when_active_target_is_missing(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_tabs",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-missing",
    )

    async def fake_list_targets(self) -> list:
        return [
            _make_target("tab-live", "https://example.com/live", "Live"),
            _make_target("tab-other", "https://example.com/other", "Other"),
        ]

    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.list_targets", fake_list_targets)

    tabs = asyncio.run(session.list_tabs())

    assert session.active_tab_id == "tab-live"
    assert tabs[0].active is True
    assert tabs[1].active is False


def test_get_browser_state_prefers_live_document_state(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-live",
    )

    async def fake_list_tabs(self) -> list:
        return [SimpleNamespace(tab_id="tab-live", title="Stale Title", url="http://stale", active=True)]

    async def fake_evaluate(self, expression: str, arg=None):
        assert "document.title" in expression
        return {"url": "http://127.0.0.1:18080/", "title": "DBC Smoke"}

    monkeypatch.setattr(BrowserSession, "list_tabs", fake_list_tabs)
    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    state = asyncio.run(session.get_browser_state())

    assert state.url == "http://127.0.0.1:18080/"
    assert state.title == "DBC Smoke"
    assert state.active_tab_id == "tab-live"


def test_get_browser_state_falls_back_to_target_list_when_live_read_fails(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-fallback",
    )

    async def fake_list_tabs(self) -> list:
        return [SimpleNamespace(tab_id="tab-fallback", title="Target Title", url="http://target", active=True)]

    async def fake_evaluate(self, expression: str, arg=None):
        raise ControllerError("BROWSER_NOT_AVAILABLE", "live state unavailable")

    monkeypatch.setattr(BrowserSession, "list_tabs", fake_list_tabs)
    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    state = asyncio.run(session.get_browser_state())

    assert state.url == "http://target"
    assert state.title == "Target Title"
    assert state.active_tab_id == "tab-fallback"


def test_navigate_invalid_url_maps_to_invalid_request(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-nav",
    )

    class FakePage:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return None

        async def send(self, method: str, params=None):
            if method == "Page.enable":
                return {}
            if method == "Page.navigate":
                raise RuntimeError({"message": "Cannot navigate to invalid URL"})
            raise AssertionError(f"Unexpected CDP method: {method}")

    async def fake_active_websocket_url(self) -> str:
        return "ws://fake"

    monkeypatch.setattr(BrowserSession, "_active_websocket_url", fake_active_websocket_url)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda websocket_url: FakePage())

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(session.navigate("google.com"))

    assert exc_info.value.code == "INVALID_REQUEST"
    assert exc_info.value.message == "Cannot navigate to invalid URL"
    assert exc_info.value.details == {"url": "google.com"}


def test_click_ambiguous_returns_rich_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-click",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {
            "matched": 3,
            "candidates": [
                {
                    "node_id": "n1",
                    "role": "button",
                    "text": "Search site",
                    "selector_hint": "#header-search",
                    "target": {"strategy": "selector", "value": "#header-search"},
                },
                {
                    "node_id": "n2",
                    "role": "button",
                    "text": "Search docs",
                    "selector_hint": "#footer-search",
                    "target": {"strategy": "selector", "value": "#footer-search"},
                },
                {
                    "node_id": "n3",
                    "role": "button",
                    "text": "Search help",
                    "selector_hint": "#help-search",
                    "target": {"strategy": "selector", "value": "#help-search"},
                },
            ],
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(session.click(TargetDescriptor(strategy="text", value="Search")))

    assert exc_info.value.code == "TARGET_AMBIGUOUS"
    assert exc_info.value.details == {
        "match_count": 3,
        "candidates": [
            {
                "role": "button",
                "text": "Search site",
                "selector_hint": "#header-search",
                "target": {"strategy": "selector", "value": "#header-search"},
            },
            {
                "role": "button",
                "text": "Search docs",
                "selector_hint": "#footer-search",
                "target": {"strategy": "selector", "value": "#footer-search"},
            },
        ],
    }


def test_type_ambiguous_returns_rich_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_chrome",
        session_label=None,
        browser_type="chrome",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9223,
        user_data_dir=None,
        active_tab_id="tab-type",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {
            "matched": 2,
            "candidates": [
                {
                    "node_id": "n1",
                    "role": "textbox",
                    "text": "Search query",
                    "selector_hint": "#header-search",
                    "target": {"strategy": "selector", "value": "#header-search"},
                },
                {
                    "node_id": "n2",
                    "role": "textbox",
                    "text": "Search docs",
                    "selector_hint": "[data-testid=\"docs-search\"]",
                    "target": {"strategy": "selector", "value": "[data-testid=\"docs-search\"]"},
                },
            ],
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(
            session.type_text(
                TargetDescriptor(strategy="placeholder", value="Search"),
                "query",
                clear_first=True,
                submit=False,
            )
        )

    assert exc_info.value.code == "TARGET_AMBIGUOUS"
    assert exc_info.value.details["match_count"] == 2
    assert len(exc_info.value.details["candidates"]) == 2
    assert exc_info.value.details["candidates"][0]["target"] == {
        "strategy": "selector",
        "value": "#header-search",
    }


def test_ambiguous_candidates_omit_duplicate_targets(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-dup",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {
            "matched": 2,
            "candidates": [
                {
                    "role": "textbox",
                    "text": "Search site",
                    "selector_hint": "[data-testid=\"search\"]",
                    "target": {"strategy": "selector", "value": "[data-testid=\"search\"]"},
                },
                {
                    "role": "textbox",
                    "text": "Search docs",
                    "selector_hint": "[data-testid=\"search\"]",
                    "target": {"strategy": "selector", "value": "[data-testid=\"search\"]"},
                },
            ],
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(session.click(TargetDescriptor(strategy="text", value="Search")))

    assert exc_info.value.code == "TARGET_AMBIGUOUS"
    assert exc_info.value.details == {
        "match_count": 2,
        "candidates": [
            {"role": "textbox", "text": "Search site", "selector_hint": "[data-testid=\"search\"]"},
            {"role": "textbox", "text": "Search docs", "selector_hint": "[data-testid=\"search\"]"},
        ],
    }


def test_ambiguous_candidates_can_omit_unsafe_target(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_chrome",
        session_label=None,
        browser_type="chrome",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9223,
        user_data_dir=None,
        active_tab_id="tab-unsafe",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {
            "matched": 2,
            "candidates": [
                {"role": "textbox", "text": "Search site", "selector_hint": "input"},
                {"role": "textbox", "text": "Search docs", "selector_hint": "input"},
            ],
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(
            session.type_text(
                TargetDescriptor(strategy="placeholder", value="Search"),
                "query",
                clear_first=True,
                submit=False,
            )
        )

    assert exc_info.value.code == "TARGET_AMBIGUOUS"
    assert exc_info.value.details == {
        "match_count": 2,
        "candidates": [
            {"role": "textbox", "text": "Search site", "selector_hint": "input"},
            {"role": "textbox", "text": "Search docs", "selector_hint": "input"},
        ],
    }


def test_ambiguous_details_fallback_to_match_count_without_candidates(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-fallback-ambiguous",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 4}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(session.click(TargetDescriptor(strategy="text", value="Search")))

    assert exc_info.value.code == "TARGET_AMBIGUOUS"
    assert exc_info.value.details == {"match_count": 4}


def test_click_target_not_found_behavior_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_edge",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-none",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 0}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    with pytest.raises(ControllerError) as exc_info:
        asyncio.run(session.click(TargetDescriptor(strategy="text", value="Missing")))

    assert exc_info.value.code == "TARGET_NOT_FOUND"
    assert exc_info.value.details is None


def test_type_success_behavior_unchanged(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_chrome",
        session_label=None,
        browser_type="chrome",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9223,
        user_data_dir=None,
        active_tab_id="tab-ok",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 1, "visible": True, "enabled": True}

    class FakePageConnection:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, method: str, params: dict | None = None):
            assert method == "Input.insertText"
            assert params == {"text": "hello"}
            return {}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://tab-ok"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePageConnection())

    result = asyncio.run(
        session.type_text(
            TargetDescriptor(strategy="selector", value="#search"),
            "hello",
            clear_first=False,
            submit=False,
        )
    )

    assert result == {"matched": 1, "typed": True, "submitted": False}


def test_rebind_active_tab_after_action_keeps_current_tab_when_no_new_target(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    session = _make_session("tab-existing")
    refreshed = {"called": False}

    async def fake_list_targets(self) -> list:
        return [_make_target("tab-existing", "https://example.com", "Example")]

    async def fake_refresh(self) -> None:
        refreshed["called"] = True

    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.list_targets", fake_list_targets)
    monkeypatch.setattr(BrowserSession, "_refresh_active_tab", fake_refresh)

    asyncio.run(session._rebind_active_tab_after_action({"tab-existing"}))

    assert refreshed["called"] is True
    assert session.active_tab_id == "tab-existing"


def test_document_scroll_returns_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_scroll_doc",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-scroll-doc",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        assert arg["target"]["strategy"] == "document"
        assert arg["axis"] == "y"
        assert arg["delta_px"] == 700
        return {
            "status": "ok",
            "scrolled": True,
            "previous_offset": 0,
            "new_offset": 684,
            "target_kind": "document",
            "target_selector": "document",
            "axis": "y",
            "delta_px": 700,
            "movement_verified": True,
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    result = asyncio.run(
        session.scroll(target_strategy="document", target_value=None, direction="down", delta_px=700)
    )

    assert result == {
        "scrolled": True,
        "axis": "y",
        "delta_px": 700,
        "previous_offset": 0,
        "new_offset": 684,
        "target_kind": "document",
        "target_selector": "document",
        "movement_verified": True,
    }


def test_container_scroll_returns_offsets(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_scroll_container",
        session_label=None,
        browser_type="chrome",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9223,
        user_data_dir=None,
        active_tab_id="tab-scroll-container",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        assert arg["target"]["strategy"] == "selector"
        assert arg["target"]["value"] == "#main-scroll"
        assert arg["axis"] == "y"
        assert arg["delta_px"] == 500
        return {
            "status": "ok",
            "scrolled": True,
            "previous_offset": 120,
            "new_offset": 620,
            "target_kind": "container",
            "target_selector": "#main-scroll",
            "axis": "y",
            "delta_px": 500,
            "movement_verified": True,
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    result = asyncio.run(
        session.scroll(target_strategy="selector", target_value="#main-scroll", direction="down", delta_px=500)
    )

    assert result["scrolled"] is True
    assert result["previous_offset"] == 120
    assert result["new_offset"] == 620
    assert result["target_kind"] == "container"
    assert result["target_selector"] == "#main-scroll"


def _make_cdp_recorder() -> tuple[list[tuple[str, dict]], object]:
    """Returns (calls_list, FakePage class) — each send() appends (method, params) to calls_list."""
    calls: list[tuple[str, dict]] = []

    class FakePage:
        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

        async def send(self, method: str, params: dict | None = None):
            calls.append((method, params or {}))
            return {}

    return calls, FakePage


def _make_session(tab_id: str = "tab-test") -> BrowserSession:
    return BrowserSession(
        settings=build_settings(),
        session_id="sess-test",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id=tab_id,
    )


# --- press_key CDP event sequence tests ---

# A 404 in these key tests can mean press_key's _target_ids() reached the real debug port: the test is stale, not DBC.
def _stub_tab_rebinding(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(BrowserSession, "_target_ids", lambda self: asyncio.sleep(0, result=set()))
    monkeypatch.setattr(BrowserSession, "_rebind_active_tab_after_action", lambda self, previous: asyncio.sleep(0))


def test_press_key_enter_dispatches_rawkeydown_char_keyup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Enter must fire rawKeyDown → char (text='\\r') → keyUp via CDP so that the keypress DOM
    event fires in React/SPA form handlers. 'keyPress' is not a valid CDP event type."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    _stub_tab_rebinding(monkeypatch)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(session.press_key("Enter", []))

    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "char", "keyUp"]


def test_press_key_enter_char_event_carries_carriage_return(monkeypatch: pytest.MonkeyPatch) -> None:
    """The char event for Enter must use text='\\r' — the CDP-correct character for Enter submission."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    _stub_tab_rebinding(monkeypatch)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(session.press_key("Enter", []))

    char_calls = [params for method, params in calls if method == "Input.dispatchKeyEvent" and params.get("type") == "char"]
    assert len(char_calls) == 1
    assert char_calls[0]["text"] == "\r"
    assert char_calls[0]["unmodifiedText"] == "\r"
    assert "charCode" not in char_calls[0]
    assert "windowsVirtualKeyCode" not in char_calls[0]


def test_press_key_space_dispatches_rawkeydown_char_keyup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    _stub_tab_rebinding(monkeypatch)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(session.press_key("Space", []))

    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "char", "keyUp"]
    char_calls = [params for method, params in calls if method == "Input.dispatchKeyEvent" and params.get("type") == "char"]
    assert char_calls[0]["text"] == " "


def test_press_key_tab_dispatches_only_rawkeydown_keyup(monkeypatch: pytest.MonkeyPatch) -> None:
    """Navigation keys (Tab, Escape, Arrow, etc.) produce no character input — no char event."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(session.press_key("Tab", []))

    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "keyUp"]
    assert "char" not in event_types


def test_press_key_escape_dispatches_only_rawkeydown_keyup(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(session.press_key("Escape", []))

    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "keyUp"]


def test_press_key_enter_rebinds_session_to_new_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, FakePage = _make_cdp_recorder()
    session = _make_session("tab-current")
    targets = [
        [_make_target("tab-current", "https://example.com", "Source")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "about:blank")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "https://example.com/new", "New Tab")],
    ]
    activated_targets: list[str] = []

    async def fake_list_targets(self) -> list:
        if targets:
            return targets.pop(0)
        return [
            _make_target("tab-current", "https://example.com", "Source"),
            _make_target("tab-new", "https://example.com/new", "New Tab"),
        ]

    async def fake_activate_target(self, target_id: str) -> None:
        activated_targets.append(target_id)

    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.list_targets", fake_list_targets)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.activate_target", fake_activate_target)

    asyncio.run(session.press_key("Enter", []))

    assert session.active_tab_id == "tab-new"
    assert activated_targets == ["tab-new"]
    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "char", "keyUp"]


# --- type_text submit=True CDP session tests ---

def test_type_text_submit_true_sends_insert_and_enter_in_one_cdp_session(monkeypatch: pytest.MonkeyPatch) -> None:
    """submit=True must dispatch insertText + rawKeyDown + char + keyUp in one CDP connection — no focus loss between them."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 1, "visible": True, "enabled": True}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    _stub_tab_rebinding(monkeypatch)

    connections_opened: list[int] = []
    original_fake_page = FakePage

    class TrackingFakePage(original_fake_page):
        async def __aenter__(self):
            connections_opened.append(1)
            return self

    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: TrackingFakePage())

    result = asyncio.run(
        session.type_text(TargetDescriptor(strategy="selector", value="#search"), "NVIDIA", clear_first=False, submit=True)
    )

    assert result == {"matched": 1, "typed": True, "submitted": True}
    # insertText + rawKeyDown + char + keyUp must all happen in ONE connection
    assert len(connections_opened) == 1
    methods = [m for m, _ in calls]
    assert methods == ["Input.insertText", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent"]
    event_types = [p.get("type") for m, p in calls if m == "Input.dispatchKeyEvent"]
    assert event_types == ["rawKeyDown", "char", "keyUp"]


def test_type_text_submit_true_enter_char_event_carries_carriage_return(monkeypatch: pytest.MonkeyPatch) -> None:
    """The char event for the submit Enter must use text='\\r', not charCode=13."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 1, "visible": True, "enabled": True}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    _stub_tab_rebinding(monkeypatch)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    asyncio.run(
        session.type_text(TargetDescriptor(strategy="selector", value="#q"), "hello", clear_first=False, submit=True)
    )

    char_event = next((p for m, p in calls if m == "Input.dispatchKeyEvent" and p.get("type") == "char"), None)
    assert char_event is not None
    assert char_event["text"] == "\r"
    assert char_event["unmodifiedText"] == "\r"
    assert "charCode" not in char_event


def test_type_text_submit_true_rebinds_session_to_new_tab(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, FakePage = _make_cdp_recorder()
    session = _make_session("tab-current")
    targets = [
        [_make_target("tab-current", "https://example.com", "Source")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "about:blank")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "https://example.com/form", "Form Result")],
    ]
    activated_targets: list[str] = []

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 1, "visible": True, "enabled": True}

    async def fake_list_targets(self) -> list:
        if targets:
            return targets.pop(0)
        return [
            _make_target("tab-current", "https://example.com", "Source"),
            _make_target("tab-new", "https://example.com/form", "Form Result"),
        ]

    async def fake_activate_target(self, target_id: str) -> None:
        activated_targets.append(target_id)

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.list_targets", fake_list_targets)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.activate_target", fake_activate_target)

    result = asyncio.run(
        session.type_text(TargetDescriptor(strategy="selector", value="#q"), "hello", clear_first=False, submit=True)
    )

    assert result == {"matched": 1, "typed": True, "submitted": True}
    assert session.active_tab_id == "tab-new"
    assert activated_targets == ["tab-new"]
    methods = [method for method, _ in calls]
    assert methods == ["Input.insertText", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent", "Input.dispatchKeyEvent"]


def test_type_text_submit_false_sends_only_insert_text(monkeypatch: pytest.MonkeyPatch) -> None:
    """submit=False must not dispatch any key events."""
    calls, FakePage = _make_cdp_recorder()
    session = _make_session()

    async def fake_evaluate(self, expression: str, arg=None):
        return {"matched": 1, "visible": True, "enabled": True}

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())

    result = asyncio.run(
        session.type_text(TargetDescriptor(strategy="selector", value="#q"), "hello", clear_first=False, submit=False)
    )

    assert result == {"matched": 1, "typed": True, "submitted": False}
    assert all(m == "Input.insertText" for m, _ in calls)
    assert not any(m == "Input.dispatchKeyEvent" for m, _ in calls)


def test_click_rebinds_session_to_new_tab_and_waits_for_navigation(monkeypatch: pytest.MonkeyPatch) -> None:
    calls, FakePage = _make_cdp_recorder()
    session = _make_session("tab-current")
    targets = [
        [_make_target("tab-current", "https://example.com", "Source")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "about:blank")],
        [_make_target("tab-current", "https://example.com", "Source"), _make_target("tab-new", "https://example.com/nvda", "NVDA Stock")],
    ]
    activated_targets: list[str] = []

    async def fake_resolve_target(self, target):
        return {"x": 100, "y": 120, "enabled": True}

    async def fake_list_targets(self) -> list:
        if targets:
            return targets.pop(0)
        return [
            _make_target("tab-current", "https://example.com", "Source"),
            _make_target("tab-new", "https://example.com/nvda", "NVDA Stock"),
        ]

    async def fake_activate_target(self, target_id: str) -> None:
        activated_targets.append(target_id)

    monkeypatch.setattr(BrowserSession, "_resolve_target", fake_resolve_target)
    monkeypatch.setattr(BrowserSession, "_active_websocket_url", lambda self: asyncio.sleep(0, result="ws://fake"))
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpPageConnection", lambda url: FakePage())
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.list_targets", fake_list_targets)
    monkeypatch.setattr("computer_controller.modules.dbc.browser.CdpBrowserClient.activate_target", fake_activate_target)

    result = asyncio.run(session.click(TargetDescriptor(strategy="selector", value="#open-tab")))

    assert result == {"matched": 1, "clicked": True}
    assert session.active_tab_id == "tab-new"
    assert activated_targets == ["tab-new"]
    event_types = [params.get("type") for _, params in calls if _ == "Input.dispatchMouseEvent"]
    assert event_types == ["mouseMoved", "mousePressed", "mouseReleased"]


def test_scroll_non_scrollable_target_returns_scrolled_false(monkeypatch: pytest.MonkeyPatch) -> None:
    session = BrowserSession(
        settings=build_settings(),
        session_id="sess_scroll_none",
        session_label=None,
        browser_type="edge",
        backend=CHROMIUM_CHROME,
        process=None,
        debugging_port=9222,
        user_data_dir=None,
        active_tab_id="tab-scroll-none",
    )

    async def fake_evaluate(self, expression: str, arg=None):
        return {
            "status": "not_scrollable",
            "scrolled": False,
            "previous_offset": 0,
            "new_offset": 0,
            "target_kind": "container",
            "target_selector": "#hero",
            "axis": "y",
            "delta_px": 400,
            "movement_verified": False,
        }

    monkeypatch.setattr(BrowserSession, "_evaluate", fake_evaluate)

    result = asyncio.run(
        session.scroll(target_strategy="selector", target_value="#hero", direction="down", delta_px=400)
    )

    assert result["scrolled"] is False
    assert result["movement_verified"] is False
    assert result["previous_offset"] == 0
    assert result["new_offset"] == 0
