from __future__ import annotations

from .coverage_gate import ScopeResult, evaluate_coverage, format_scope_results


def build_file_report(covered_lines: int, statements: int, covered_branches: int = 0, branches: int = 0) -> dict:
    summary = {
        "covered_lines": covered_lines,
        "num_statements": statements,
        "covered_branches": covered_branches,
        "num_branches": branches,
    }
    return {"summary": summary}


def test_skeleton_files_and_contract_are_gated_together():
    report = {"files": {
        "computer_controller/app.py": build_file_report(9, 10, 4, 4),
        "computer_controller\\api\\contract.py": build_file_report(6, 6),
    }}

    results = evaluate_coverage(report)

    assert results == [ScopeResult("skeleton", 19, 20, 95.0)]
    assert results[0].passed


def test_each_adapter_is_gated_on_its_own():
    report = {"files": {
        "computer_controller/api/dc.py": build_file_report(8, 10),
        "computer_controller/api/vc.py": build_file_report(7, 10, 0, 2),
    }}

    results = evaluate_coverage(report)

    assert [(result.scope, result.passed) for result in results] == [
        ("computer_controller/api/dc.py", True),
        ("computer_controller/api/vc.py", False),
    ]


def test_skeleton_below_minimum_fails():
    report = {"files": {"computer_controller/app.py": build_file_report(8, 10)}}

    results = evaluate_coverage(report)

    assert not results[0].passed


def test_modules_are_reported_but_never_fail_and_other_files_are_ignored():
    report = {"files": {
        "computer_controller/modules/dc/core.py": build_file_report(0, 50),
        "computer_controller/modules/__init__.py": build_file_report(0, 0),
        "tests/test_app.py": build_file_report(0, 10),
    }}

    results = evaluate_coverage(report)

    assert results == [ScopeResult("modules", 0, 50, None)]
    assert results[0].passed


def test_scope_without_statements_counts_as_fully_covered():
    assert ScopeResult("skeleton", 0, 0, 90.0).percent == 100.0


def test_report_lines_name_verdict_scope_and_minimum():
    results = [ScopeResult("skeleton", 18, 20, 90.0), ScopeResult("computer_controller/api/dc.py", 7, 10, 80.0),
               ScopeResult("modules", 1, 4, None)]

    lines = format_scope_results(results)

    assert lines == [
        "PASS skeleton: 90.0% (minimum 90%)",
        "FAIL computer_controller/api/dc.py: 70.0% (minimum 80%)",
        "INFO modules: 25.0% (not gated)",
    ]
