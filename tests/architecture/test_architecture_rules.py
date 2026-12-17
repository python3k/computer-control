from __future__ import annotations

from pathlib import Path

import pytest

from .rules import (
    SourceFile,
    find_adapters_importing_beyond_their_allowance,
    find_adapters_reading_the_environment,
    find_cores_reaching_outside_their_package,
    find_import_cycles,
    find_modules_reaching_other_modules,
    find_skeleton_importing_cores_or_adapters,
    load_source_files,
)

PACKAGE_ROOT = Path(__file__).resolve().parents[2] / "computer_controller"


@pytest.fixture(scope="module")
def sources() -> list[SourceFile]:
    return load_source_files(PACKAGE_ROOT)


def test_cores_import_nothing_from_the_app_outside_their_own_package(sources: list[SourceFile]) -> None:
    assert find_cores_reaching_outside_their_package(sources) == []


def test_adapters_import_only_their_own_core_the_contract_and_skeleton_infrastructure(
    sources: list[SourceFile],
) -> None:
    assert find_adapters_importing_beyond_their_allowance(sources) == []


def test_skeleton_never_imports_a_core_and_only_the_registry_imports_adapters(sources: list[SourceFile]) -> None:
    assert find_skeleton_importing_cores_or_adapters(sources) == []


def test_no_module_reaches_another_module(sources: list[SourceFile]) -> None:
    assert find_modules_reaching_other_modules(sources) == []


def test_adapters_do_not_read_the_environment(sources: list[SourceFile]) -> None:
    assert find_adapters_reading_the_environment(sources) == []


def test_the_app_has_no_import_cycles(sources: list[SourceFile]) -> None:
    assert find_import_cycles(sources) == []
