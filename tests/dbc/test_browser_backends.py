from __future__ import annotations

from pathlib import Path

from computer_controller.modules.dbc.backends import CHROMIUM_CHROME, CHROMIUM_EDGE, get_browser_backend


def test_get_browser_backend_returns_expected_backend() -> None:
    assert get_browser_backend("edge") is CHROMIUM_EDGE
    assert get_browser_backend("chrome") is CHROMIUM_CHROME


def test_backend_launch_command_is_browser_agnostic() -> None:
    command = CHROMIUM_EDGE.build_isolated_launch_command(
        executable=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        debugging_port=9222,
        user_data_dir=Path(r"C:\temp\dbc-profile"),
        initial_url="about:blank",
    )
    assert "--remote-debugging-port=9222" in command
    assert "--user-data-dir=C:\\temp\\dbc-profile" in command
    assert command[-1] == "about:blank"


def test_backend_attach_launch_command_matches_expected_runtime_mode() -> None:
    edge_command = CHROMIUM_EDGE.build_attach_launch_command(
        executable=r"C:\Program Files (x86)\Microsoft\Edge\Application\msedge.exe",
        debugging_port=9222,
        initial_url="about:blank",
    )
    chrome_command = CHROMIUM_CHROME.build_attach_launch_command(
        executable=r"C:\Program Files\Google\Chrome\Application\chrome.exe",
        debugging_port=9223,
        initial_url="about:blank",
        user_data_dir=Path(r"C:\chrome-profile"),
    )

    assert "--user-data-dir=C:\\chrome-profile" not in edge_command
    assert "--user-data-dir=C:\\chrome-profile" in chrome_command
