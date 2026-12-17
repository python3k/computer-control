from __future__ import annotations

import ast
import re
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path

PACKAGE = "computer_controller"
MODULE_NAMES = ("dc", "dbc", "uiac", "vc", "cc")
SKELETON_INFRASTRUCTURE_FOR_ADAPTERS = (
    f"{PACKAGE}.api.contract",
    f"{PACKAGE}.settings",
    f"{PACKAGE}.auth",
    f"{PACKAGE}.logging_setup",
)
ENVIRONMENT_READERS = ("environ", "getenv", "putenv", "unsetenv")


@dataclass(frozen=True)
class SourceFile:
    path: Path
    module: str
    is_package: bool
    tree: ast.Module


@dataclass(frozen=True)
class ImportedName:
    source: SourceFile
    target: str
    line: int
    at_module_level: bool


def load_source_files(package_root: Path) -> list[SourceFile]:
    source_files = []
    for path in sorted(package_root.rglob("*.py")):
        relative_parts = path.relative_to(package_root.parent).with_suffix("").parts
        is_package = relative_parts[-1] == "__init__"
        module_parts = relative_parts[:-1] if is_package else relative_parts
        text = path.read_text(encoding="utf-8-sig")
        tree = ast.parse(text, filename=str(path))
        source_files.append(SourceFile(path, ".".join(module_parts), is_package, tree))
    return source_files


def resolve_relative_import(source: SourceFile, level: int, module: str | None) -> str:
    base_parts = source.module.split(".")
    if not source.is_package:
        base_parts = base_parts[:-1]
    kept_parts = base_parts[: len(base_parts) - (level - 1)] if level > 1 else base_parts
    suffix = [module] if module else []
    return ".".join(kept_parts + suffix)


def iterate_imports(source: SourceFile) -> Iterator[ImportedName]:
    module_level_nodes = set(map(id, source.tree.body))
    for node in ast.walk(source.tree):
        at_module_level = id(node) in module_level_nodes
        if isinstance(node, ast.Import):
            for alias in node.names:
                yield ImportedName(source, alias.name, node.lineno, at_module_level)
        if isinstance(node, ast.ImportFrom):
            base = node.module or ""
            if node.level:
                base = resolve_relative_import(source, node.level, node.module)
            for alias in node.names:
                yield ImportedName(source, f"{base}.{alias.name}" if base else alias.name, node.lineno, at_module_level)


def is_within(target: str, prefix: str) -> bool:
    return target == prefix or target.startswith(prefix + ".")


def module_of_core(source: SourceFile) -> str | None:
    for name in MODULE_NAMES:
        if is_within(source.module, f"{PACKAGE}.modules.{name}"):
            return name
    return None


def module_of_adapter(source: SourceFile) -> str | None:
    for name in MODULE_NAMES:
        if source.module == f"{PACKAGE}.api.{name}":
            return name
    return None


def is_skeleton(source: SourceFile) -> bool:
    return module_of_core(source) is None and module_of_adapter(source) is None


def describe(imported: ImportedName) -> str:
    return f"{imported.source.module}:{imported.line} imports {imported.target}"


def find_cores_reaching_outside_their_package(sources: list[SourceFile]) -> list[str]:
    violations = []
    for source in sources:
        name = module_of_core(source)
        if name is None:
            continue
        own_package = f"{PACKAGE}.modules.{name}"
        for imported in iterate_imports(source):
            if is_within(imported.target, PACKAGE) and not is_within(imported.target, own_package):
                violations.append(describe(imported))
    return violations


def find_adapters_importing_beyond_their_allowance(sources: list[SourceFile]) -> list[str]:
    violations = []
    for source in sources:
        name = module_of_adapter(source)
        if name is None:
            continue
        allowed = (f"{PACKAGE}.modules.{name}",) + SKELETON_INFRASTRUCTURE_FOR_ADAPTERS
        for imported in iterate_imports(source):
            if not is_within(imported.target, PACKAGE):
                continue
            if not any(is_within(imported.target, prefix) for prefix in allowed):
                violations.append(describe(imported))
    return violations


def find_skeleton_importing_cores_or_adapters(sources: list[SourceFile]) -> list[str]:
    violations = []
    for source in sources:
        if not is_skeleton(source):
            continue
        for imported in iterate_imports(source):
            if is_within(imported.target, f"{PACKAGE}.modules") and imported.target != f"{PACKAGE}.modules":
                violations.append(describe(imported))
                continue
            is_adapter_import = any(is_within(imported.target, f"{PACKAGE}.api.{name}") for name in MODULE_NAMES)
            if is_adapter_import and source.module != f"{PACKAGE}.registry":
                violations.append(describe(imported))
    return violations


def owning_module(source: SourceFile) -> str | None:
    core_owner = module_of_core(source)
    if core_owner is not None:
        return core_owner
    return module_of_adapter(source)


def other_module_url_pattern(owner: str) -> re.Pattern[str]:
    others = "|".join(name for name in MODULE_NAMES if name != owner)
    return re.compile(rf"^/({others})(/|$)")


def iterate_string_constants(source: SourceFile) -> Iterator[tuple[str, int]]:
    for node in ast.walk(source.tree):
        if isinstance(node, ast.Constant) and isinstance(node.value, str):
            yield node.value, node.lineno


def find_modules_reaching_other_modules(sources: list[SourceFile]) -> list[str]:
    violations = []
    for source in sources:
        owner = owning_module(source)
        if owner is None:
            continue
        foreign_packages = [
            f"{PACKAGE}.{layer}.{name}" for name in MODULE_NAMES if name != owner for layer in ("modules", "api")
        ]
        for imported in iterate_imports(source):
            if any(is_within(imported.target, package) for package in foreign_packages):
                violations.append(describe(imported))
        pattern = other_module_url_pattern(owner)
        for text, line in iterate_string_constants(source):
            if pattern.search(text):
                violations.append(f"{source.module}:{line} names another controller: {text!r}")
    return violations


def find_adapters_reading_the_environment(sources: list[SourceFile]) -> list[str]:
    violations = []
    for source in sources:
        if module_of_adapter(source) is None:
            continue
        for node in ast.walk(source.tree):
            name = None
            if isinstance(node, ast.Attribute) and node.attr in ENVIRONMENT_READERS:
                name = node.attr
            if isinstance(node, ast.Name) and node.id in ENVIRONMENT_READERS:
                name = node.id
            if name is not None:
                violations.append(f"{source.module}:{node.lineno} reads the environment through {name}")
        for imported in iterate_imports(source):
            if imported.target.split(".")[-1] in ENVIRONMENT_READERS:
                violations.append(describe(imported))
    return violations


def build_module_level_import_graph(sources: list[SourceFile]) -> dict[str, set[str]]:
    known_modules = {source.module for source in sources}
    graph: dict[str, set[str]] = {source.module: set() for source in sources}
    for source in sources:
        for imported in iterate_imports(source):
            if not imported.at_module_level:
                continue
            target = imported.target
            while target and target not in known_modules:
                target = target.rpartition(".")[0]
            if target and target != source.module:
                graph[source.module].add(target)
    return graph


def find_import_cycles(sources: list[SourceFile]) -> list[str]:
    graph = build_module_level_import_graph(sources)
    cycles = []
    visiting: list[str] = []
    finished: set[str] = set()

    def visit(module: str) -> None:
        if module in finished:
            return
        if module in visiting:
            start = visiting.index(module)
            cycle = visiting[start:] + [module]
            cycles.append(" -> ".join(cycle))
            return
        visiting.append(module)
        for target in sorted(graph[module]):
            if is_package_init_of(target, module):
                continue
            visit(target)
        visiting.pop()
        finished.add(module)

    for module in sorted(graph):
        visit(module)
    return cycles


def is_package_init_of(package: str, module: str) -> bool:
    return module.startswith(package + ".")
