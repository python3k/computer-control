from __future__ import annotations

from typing import Any

from computer_controller.modules.dbc.models import BrowserState, SessionInfo


class DummyLock:
    async def __aenter__(self) -> DummyLock:
        return self

    async def __aexit__(self, exc_type: Any, exc: Any, tb: Any) -> bool:
        return False


class StubSession:
    def __init__(self, *, session_id: str, session_label: str | None) -> None:
        self._info = SessionInfo(
            session_id=session_id,
            session_label=session_label,
            browser_type="edge",
            attached=True,
            active_tab_id="tab_1",
            tab_count=1,
        )
        self.lock = DummyLock()

    async def session_info(self) -> SessionInfo:
        return self._info

    async def get_browser_state(self) -> BrowserState:
        return BrowserState(url="about:blank", title="Stub", active_tab_id="tab_1")

    async def click(self, target: Any) -> dict[str, Any]:
        return {"matched": 1, "clicked": True}

    async def type_text(self, target: Any, text: str, clear_first: bool, submit: bool) -> dict[str, Any]:
        return {"matched": 1, "typed": True, "submitted": submit}

    async def press_key(self, key: str, modifiers: list[str]) -> None:
        return None

    async def dom_snapshot(self, request: Any) -> dict[str, Any]:
        return {
            "snapshot_id": "dom_test0001",
            "url": "https://example.com",
            "title": "Example",
            "nodes": [{"node_id": "n1", "role": "button", "text": "Go", "selector_hint": "button", "visible": True, "enabled": True}],
            "truncated": True,
            "viewport_physical_offset_x": 0,
            "viewport_physical_offset_y": 80,
        }

    async def scroll(self, *, target_strategy: str, target_value: str | None, direction: str, delta_px: int) -> dict[str, Any]:
        return {
            "scrolled": True,
            "axis": "y",
            "delta_px": delta_px,
            "previous_offset": 0,
            "new_offset": delta_px,
            "target_kind": "document" if target_strategy == "document" else "container",
            "target_selector": target_value or "document",
            "movement_verified": True,
        }
