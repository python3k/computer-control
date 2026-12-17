from __future__ import annotations

from dataclasses import dataclass
from typing import Any

PACKAGE = "computer_controller"
SKELETON_API_FILES = ("__init__.py", "contract.py")
# Provisional: thresholds until the user confirms them (HUMAN.md F7_COVERAGE_THRESHOLDS).
SKELETON_MINIMUM = 90.0
ADAPTER_MINIMUM = 80.0


@dataclass(frozen=True)
class ScopeResult:
    scope: str
    covered: int
    total: int
    minimum: float | None

    @property
    def percent(self) -> float:
        if self.total == 0:
            return 100.0
        return 100.0 * self.covered / self.total

    @property
    def passed(self) -> bool:
        return self.minimum is None or self.percent >= self.minimum


def _scope_of(path: str) -> tuple[str, float | None] | None:
    parts = path.split("/")
    if parts[0] != PACKAGE:
        return None
    if len(parts) == 2:
        return "skeleton", SKELETON_MINIMUM
    if parts[1] == "api" and len(parts) == 3:
        if parts[2] in SKELETON_API_FILES:
            return "skeleton", SKELETON_MINIMUM
        return path, ADAPTER_MINIMUM
    if parts[1] == "modules":
        return "modules", None
    return None


def evaluate_coverage(report: dict[str, Any]) -> list[ScopeResult]:
    totals: dict[str, list[int]] = {}
    minimums: dict[str, float | None] = {}
    for raw_path, file_report in report["files"].items():
        path = raw_path.replace("\\", "/")
        scope = _scope_of(path)
        if scope is None:
            continue
        scope_name, minimum = scope
        summary = file_report["summary"]
        covered = summary["covered_lines"] + summary.get("covered_branches", 0)
        total = summary["num_statements"] + summary.get("num_branches", 0)
        scope_totals = totals.setdefault(scope_name, [0, 0])
        scope_totals[0] += covered
        scope_totals[1] += total
        minimums[scope_name] = minimum
    return [ScopeResult(name, covered, total, minimums[name]) for name, (covered, total) in sorted(totals.items())]


def format_scope_results(scope_results: list[ScopeResult]) -> list[str]:
    lines: list[str] = []
    for scope_result in scope_results:
        if scope_result.minimum is None:
            verdict = "INFO"
            requirement = "not gated"
        else:
            verdict = "PASS" if scope_result.passed else "FAIL"
            requirement = f"minimum {scope_result.minimum:.0f}%"
        lines.append(f"{verdict} {scope_result.scope}: {scope_result.percent:.1f}% ({requirement})")
    return lines
