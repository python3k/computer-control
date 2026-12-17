from __future__ import annotations

import asyncio
import os
from collections.abc import Mapping
from pathlib import Path

from computer_controller.api.dc import DcModule
from computer_controller.settings import ControllerSettings, hand_over_to_copied_code


def build_settings(tmp_path: Path) -> ControllerSettings:
    return ControllerSettings(host="127.0.0.1", port=8890, auth_mode="disabled", bearer_token=None, log_dir=tmp_path)


def start_dc_with_environment(tmp_path: Path, environment: dict[str, str]) -> list[Mapping[str, str]]:
    handed_over: list[Mapping[str, str]] = []

    def read_environment(prefix: str) -> dict[str, str]:
        return {name: value for name, value in environment.items() if name.startswith(prefix)}

    module = DcModule(read_environment=read_environment, hand_over_settings=handed_over.append)
    settings = build_settings(tmp_path)
    asyncio.run(module.start(settings))
    asyncio.run(module.stop())
    return handed_over


def test_start_hands_the_snapshot_defaults_to_the_copied_code(tmp_path: Path) -> None:
    environment = {"DESKTOP_CONTROLLER_SQLITE_PATH": str(tmp_path / "state.sqlite3")}

    handed_over = start_dc_with_environment(tmp_path, environment)

    assert handed_over == [{"SNAPSHOTTER_DRAW_CURSOR": "0", "SNAPSHOTTER_STORAGE_DIR": "./run/snapshots"}]


def test_start_hands_the_configured_snapshot_settings_to_the_copied_code(tmp_path: Path) -> None:
    environment = {
        "DESKTOP_CONTROLLER_SQLITE_PATH": str(tmp_path / "state.sqlite3"),
        "SNAPSHOTTER_DRAW_CURSOR": "1",
        "SNAPSHOTTER_STORAGE_DIR": str(tmp_path / "shots"),
    }

    handed_over = start_dc_with_environment(tmp_path, environment)

    assert handed_over == [{"SNAPSHOTTER_DRAW_CURSOR": "1", "SNAPSHOTTER_STORAGE_DIR": str(tmp_path / "shots")}]


def test_hand_over_makes_the_values_visible_to_the_copied_code() -> None:
    hand_over_to_copied_code({"SNAPSHOTTER_DRAW_CURSOR": "1"})

    assert os.environ["SNAPSHOTTER_DRAW_CURSOR"] == "1"
