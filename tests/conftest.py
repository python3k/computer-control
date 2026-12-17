from __future__ import annotations

import json
from collections.abc import Iterator
from pathlib import Path

import pytest

from computer_controller.logging_setup import remove_logging
from computer_controller.settings import ControllerSettings

from .coverage_gate import ScopeResult, evaluate_coverage, format_scope_results

COVERAGE_RESULTS_KEY = pytest.StashKey[list[ScopeResult]]()


def build_settings(log_dir: Path, bearer_token: str | None = None) -> ControllerSettings:
    auth_mode = "bearer" if bearer_token else "disabled"
    return ControllerSettings(host="127.0.0.1", port=8890, auth_mode=auth_mode, bearer_token=bearer_token, log_dir=log_dir)


@pytest.fixture(autouse=True)
def detach_logging() -> Iterator[None]:
    yield
    remove_logging()


def _coverage_json_path(config: pytest.Config) -> Path | None:
    reports = getattr(config.option, "cov_report", None) or {}
    if getattr(config.option, "no_cov", False) or "json" not in reports:
        return None
    return Path(reports["json"] or "coverage.json")


def pytest_sessionstart(session: pytest.Session) -> None:
    json_path = _coverage_json_path(session.config)
    if json_path is not None:
        json_path.unlink(missing_ok=True)


@pytest.hookimpl(wrapper=True, tryfirst=True)
def pytest_runtestloop(session: pytest.Session) -> Iterator[None]:
    result = yield
    json_path = _coverage_json_path(session.config)
    if json_path is None or not json_path.exists():
        return result
    report = json.loads(json_path.read_text(encoding="utf-8"))
    scope_results = evaluate_coverage(report)
    session.config.stash[COVERAGE_RESULTS_KEY] = scope_results
    if any(not scope_result.passed for scope_result in scope_results):
        session.testsfailed += 1
    return result


def pytest_terminal_summary(terminalreporter: pytest.TerminalReporter, config: pytest.Config) -> None:
    scope_results = config.stash.get(COVERAGE_RESULTS_KEY, None)
    if scope_results is None:
        return
    terminalreporter.write_sep("=", "coverage gates per scope")
    for line in format_scope_results(scope_results):
        is_failure = line.startswith("FAIL")
        terminalreporter.write_line(line, red=is_failure, green=not is_failure)


def pytest_addoption(parser: pytest.Parser) -> None:
    parser.addoption("--e2e", action="store_true", default=False, help="also run e2e tests, which use the real mouse, keyboard or screen")


def pytest_collection_modifyitems(config: pytest.Config, items: list[pytest.Item]) -> None:
    if config.getoption("--e2e"):
        return
    skip_e2e = pytest.mark.skip(reason="e2e test: uses the real mouse, keyboard or screen; run with --e2e")
    for item in items:
        if "e2e" in item.keywords:
            item.add_marker(skip_e2e)
