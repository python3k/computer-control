from __future__ import annotations

from pathlib import Path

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


def write_package(root: Path, files: dict[str, str]) -> list[SourceFile]:
    package_root = root / "computer_controller"
    base_files = {
        "__init__.py": "",
        "settings.py": "",
        "registry.py": "",
        "api/__init__.py": "",
        "api/contract.py": "",
        "modules/__init__.py": "",
        "modules/vc/__init__.py": "",
        "modules/dc/__init__.py": "",
    }
    for relative_path, text in {**base_files, **files}.items():
        path = package_root / relative_path
        path.parent.mkdir(parents=True, exist_ok=True)
        path.write_text(text, encoding="utf-8")
    return load_source_files(package_root)


def test_core_rule_catches_a_core_importing_the_skeleton(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"modules/vc/speech.py": "from ...settings import ControllerSettings\n"})

    violations = find_cores_reaching_outside_their_package(sources)

    assert violations == ["computer_controller.modules.vc.speech:1 imports computer_controller.settings.ControllerSettings"]


def test_core_files_starting_with_a_byte_order_mark_are_still_checked(tmp_path: Path) -> None:
    write_package(tmp_path, {})
    core_file = tmp_path / "computer_controller" / "modules" / "vc" / "speech.py"
    core_file.write_text("from ...settings import ControllerSettings\n", encoding="utf-8-sig")
    sources = load_source_files(tmp_path / "computer_controller")

    violations = find_cores_reaching_outside_their_package(sources)

    assert violations == ["computer_controller.modules.vc.speech:1 imports computer_controller.settings.ControllerSettings"]


def test_core_rule_allows_imports_inside_its_own_package(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"modules/vc/speech.py": "from .errors import ControllerError\n"})

    assert find_cores_reaching_outside_their_package(sources) == []


def test_adapter_rule_catches_an_adapter_importing_the_app(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"api/vc.py": "from ..app import create_app\n"})

    violations = find_adapters_importing_beyond_their_allowance(sources)

    assert violations == ["computer_controller.api.vc:1 imports computer_controller.app.create_app"]


def test_adapter_rule_allows_its_core_the_contract_and_infrastructure(tmp_path: Path) -> None:
    adapter = (
        "from ..modules.vc.speech import Speech\n"
        "from .contract import ControllerModule\n"
        "from ..settings import ControllerSettings\n"
        "import fastapi\n"
    )
    sources = write_package(tmp_path, {"api/vc.py": adapter})

    assert find_adapters_importing_beyond_their_allowance(sources) == []


def test_skeleton_rule_catches_the_skeleton_importing_a_core(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"app.py": "from .modules.vc import speech\n"})

    violations = find_skeleton_importing_cores_or_adapters(sources)

    assert violations == ["computer_controller.app:1 imports computer_controller.modules.vc.speech"]


def test_skeleton_rule_catches_an_adapter_imported_outside_the_registry(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"api/vc.py": "", "app.py": "from .api.vc import VcModule\n"})

    violations = find_skeleton_importing_cores_or_adapters(sources)

    assert violations == ["computer_controller.app:1 imports computer_controller.api.vc.VcModule"]


def test_skeleton_rule_allows_the_registry_to_import_adapters(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"api/vc.py": "", "registry.py": "from .api.vc import VcModule\n"})

    assert find_skeleton_importing_cores_or_adapters(sources) == []


def test_separation_rule_catches_an_import_of_another_module(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"api/vc.py": "from ..modules.dc import executor\n"})

    violations = find_modules_reaching_other_modules(sources)

    assert violations == ["computer_controller.api.vc:1 imports computer_controller.modules.dc.executor"]


def test_separation_rule_catches_another_modules_path(tmp_path: Path) -> None:
    core = 'TARGET = "/dc/click"\nOWN = "/vc/status"\n'
    sources = write_package(tmp_path, {"modules/vc/speech.py": core})

    violations = find_modules_reaching_other_modules(sources)

    assert violations == ["computer_controller.modules.vc.speech:1 names another controller: '/dc/click'"]


def test_separation_rule_does_not_mistake_a_longer_path_for_a_prefix(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"modules/vc/speech.py": 'FOLDER = "/dcx/files"\n'})

    assert find_modules_reaching_other_modules(sources) == []


def test_environment_rule_catches_os_environ_and_getenv_in_an_adapter(tmp_path: Path) -> None:
    adapter = "import os\nfrom os import getenv\nTOKEN = os.environ['X']\n"
    sources = write_package(tmp_path, {"api/vc.py": adapter})

    violations = find_adapters_reading_the_environment(sources)

    assert "computer_controller.api.vc:3 reads the environment through environ" in violations
    assert "computer_controller.api.vc:2 imports os.getenv" in violations


def test_environment_rule_leaves_cores_alone(tmp_path: Path) -> None:
    sources = write_package(tmp_path, {"modules/vc/config.py": "import os\nPORT = os.environ.get('VC_PORT')\n"})

    assert find_adapters_reading_the_environment(sources) == []


def test_cycle_rule_catches_two_modules_importing_each_other(tmp_path: Path) -> None:
    sources = write_package(
        tmp_path,
        {"health.py": "from .shutdown import stop\n", "shutdown.py": "from .health import report\n"},
    )

    cycles = find_import_cycles(sources)

    assert cycles == ["computer_controller.health -> computer_controller.shutdown -> computer_controller.health"]


def test_cycle_rule_ignores_imports_inside_functions(tmp_path: Path) -> None:
    sources = write_package(
        tmp_path,
        {
            "health.py": "from .shutdown import stop\n",
            "shutdown.py": "def stop():\n    from .health import report\n",
        },
    )

    assert find_import_cycles(sources) == []
