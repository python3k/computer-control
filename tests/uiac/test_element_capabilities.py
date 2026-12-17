from __future__ import annotations

import struct
import zlib
from dataclasses import dataclass, field
from typing import Any

import pytest

from computer_controller.modules.uiac import focus, watch
from computer_controller.modules.uiac.capture import encode_png, is_uniform
from computer_controller.modules.uiac.elements import PATTERN_IDS_BY_NAME, read_document
from computer_controller.modules.uiac.errors import ControllerError


@dataclass
class FakeRange:
    text: str

    def GetText(self, max_length: int) -> str:
        return self.text[:max_length]


@dataclass
class FakeTextPattern:
    DocumentRange: FakeRange


@dataclass(eq=False, repr=False)
class FakeControl:
    Name: str = "Fake"
    ControlTypeName: str = "TextControl"
    AutomationId: str = ""
    ClassName: str = "FakeClass"
    IsKeyboardFocusable: bool = True
    HasKeyboardFocus: bool = False
    takes_focus: bool = True
    patterns: dict[str, Any] = field(default_factory=dict)
    children: list[FakeControl] = field(default_factory=list)
    parent: FakeControl | None = None
    focus_calls: int = 0

    def GetPattern(self, pattern_id: int) -> Any | None:
        names_by_id = {identifier: name for name, identifier in PATTERN_IDS_BY_NAME.items()}
        return self.patterns.get(names_by_id[pattern_id])

    def SetFocus(self) -> bool:
        self.focus_calls += 1
        self.HasKeyboardFocus = self.takes_focus
        return True

    def GetFirstChildControl(self) -> FakeControl | None:
        return self.children[0] if self.children else None

    def GetNextSiblingControl(self) -> FakeControl | None:
        if self.parent is None:
            return None
        siblings = self.parent.children
        position = siblings.index(self)
        return siblings[position + 1] if position + 1 < len(siblings) else None


def build_caption_panel(*lines: str) -> FakeControl:
    panel = FakeControl(Name="Captions", ControlTypeName="GroupControl")
    panel.children = [FakeControl(Name=line, parent=panel) for line in lines]
    return panel


def test_read_document_returns_the_whole_text_when_short() -> None:
    control = FakeControl(patterns={"TextPattern": FakeTextPattern(FakeRange("hello world"))})

    document = read_document(control, 100)

    assert document == {"text": "hello world", "length": 11, "truncated": False}


def test_read_document_cuts_at_max_length_and_says_so() -> None:
    control = FakeControl(patterns={"TextPattern": FakeTextPattern(FakeRange("hello world"))})

    document = read_document(control, 5)

    assert document == {"text": "hello", "length": 5, "truncated": True}


def test_read_document_without_text_pattern_is_pattern_not_supported() -> None:
    control = FakeControl()

    with pytest.raises(ControllerError) as raised:
        read_document(control, 100)

    assert raised.value.code == "PATTERN_NOT_SUPPORTED"


def test_focus_element_sets_focus_and_reads_it_back() -> None:
    control = FakeControl()

    result = focus.focus_element(control)

    assert result == {"has_keyboard_focus": True, "accepted": True}
    assert control.focus_calls == 1


def test_focus_element_reports_when_focus_did_not_land(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(focus, "_FOCUS_READ_INTERVAL_S", 0)
    control = FakeControl(takes_focus=False)

    result = focus.focus_element(control)

    assert result["has_keyboard_focus"] is False


def test_focus_element_refuses_an_element_that_cannot_take_focus() -> None:
    control = FakeControl(IsKeyboardFocusable=False)

    with pytest.raises(ControllerError) as raised:
        focus.focus_element(control)

    assert raised.value.code == "INVALID_REQUEST"
    assert control.focus_calls == 0


def test_subtree_watch_lists_texts_in_reading_order() -> None:
    panel = build_caption_panel("Alice: hello", "Bob: hi")

    observed = watch.observe(panel, "subtree", 200)

    assert observed["state"] == {"texts": ["Captions", "Alice: hello", "Bob: hi"], "truncated": False, "node_count": 3}


def test_subtree_watch_fingerprint_changes_when_a_line_changes() -> None:
    panel = build_caption_panel("Alice: hello", "Bob: hi")
    before = watch.observe(panel, "subtree", 200)

    panel.children[1].Name = "Bob: hi there"
    after = watch.observe(panel, "subtree", 200)

    assert after["fingerprint"] != before["fingerprint"]


def test_subtree_watch_fingerprint_is_stable_without_change() -> None:
    panel = build_caption_panel("Alice: hello")

    first = watch.observe(panel, "subtree", 200)
    second = watch.observe(panel, "subtree", 200)

    assert first["fingerprint"] == second["fingerprint"]


def test_subtree_watch_stops_at_max_nodes() -> None:
    panel = build_caption_panel("one", "two", "three")

    observed = watch.observe(panel, "subtree", 2)

    assert observed["state"]["node_count"] == 2
    assert observed["state"]["truncated"] is True


def test_encode_png_stores_rows_with_rgb_pixels() -> None:
    red_then_blue = bytes([255, 0, 0, 0, 0, 255])

    encoded = encode_png(2, 1, red_then_blue)

    idat_length = struct.unpack(">I", encoded[33:37])[0]
    assert encoded[37:41] == b"IDAT"
    scanlines = zlib.decompress(encoded[41:41 + idat_length])
    assert scanlines == b"\x00" + red_then_blue


def test_is_uniform_tells_a_blank_image_from_a_drawn_one() -> None:
    assert is_uniform(bytes(12)) is True
    assert is_uniform(bytes([0, 0, 0, 1, 0, 0])) is False
