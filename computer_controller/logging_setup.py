from __future__ import annotations

import logging
import sys
from collections.abc import Iterable
from pathlib import Path

APP_LABEL = "CCTRL"
APP_LOG_NAME = "computer-controller"
_HANDLER_MARKER = "_computer_controller_handler"
_LINE_FORMAT = "%(asctime)s %(levelname)s %(name)s: %(message)s"


def module_logger_prefixes(module_name: str) -> tuple[str, str]:
    return (f"computer_controller.modules.{module_name}", f"computer_controller.api.{module_name}")


def _belongs_to(logger_name: str, prefixes: Iterable[str]) -> bool:
    return any(logger_name == prefix or logger_name.startswith(prefix + ".") for prefix in prefixes)


class _ModuleRecordFilter(logging.Filter):
    def __init__(self, prefixes: tuple[str, ...]) -> None:
        super().__init__()
        self._prefixes = prefixes

    def filter(self, record: logging.LogRecord) -> bool:
        return _belongs_to(record.name, self._prefixes)


class _AppRecordFilter(logging.Filter):
    def __init__(self, module_prefixes: tuple[str, ...]) -> None:
        super().__init__()
        self._module_prefixes = module_prefixes

    def filter(self, record: logging.LogRecord) -> bool:
        return not _belongs_to(record.name, self._module_prefixes)


class _LabelledConsoleFormatter(logging.Formatter):
    def __init__(self, labels_by_prefix: dict[str, str]) -> None:
        super().__init__(_LINE_FORMAT)
        self._labels_by_prefix = labels_by_prefix

    def label_for(self, logger_name: str) -> str:
        for prefix, label in self._labels_by_prefix.items():
            if _belongs_to(logger_name, (prefix,)):
                return label
        return APP_LABEL

    def format(self, record: logging.LogRecord) -> str:
        line = super().format(record)
        label = self.label_for(record.name)
        return f"[{label}] {line}"


def _mark(handler: logging.Handler) -> logging.Handler:
    setattr(handler, _HANDLER_MARKER, True)
    return handler


def remove_logging() -> None:
    root = logging.getLogger()
    for handler in list(root.handlers):
        if getattr(handler, _HANDLER_MARKER, False):
            root.removeHandler(handler)
            handler.close()


def configure_logging(log_dir: Path, module_labels: dict[str, str], level: int = logging.INFO) -> None:
    remove_logging()
    log_dir.mkdir(parents=True, exist_ok=True)
    root = logging.getLogger()
    root.setLevel(level)
    file_formatter = logging.Formatter(_LINE_FORMAT)

    labels_by_prefix: dict[str, str] = {}
    all_module_prefixes: list[str] = []
    for module_name, label in module_labels.items():
        prefixes = module_logger_prefixes(module_name)
        all_module_prefixes.extend(prefixes)
        for prefix in prefixes:
            labels_by_prefix[prefix] = label
        module_file_handler = logging.FileHandler(log_dir / f"{module_name}.log", encoding="utf-8")
        module_file_handler.setFormatter(file_formatter)
        module_file_handler.addFilter(_ModuleRecordFilter(prefixes))
        root.addHandler(_mark(module_file_handler))

    app_file_handler = logging.FileHandler(log_dir / f"{APP_LOG_NAME}.log", encoding="utf-8")
    app_file_handler.setFormatter(file_formatter)
    app_file_handler.addFilter(_AppRecordFilter(tuple(all_module_prefixes)))
    root.addHandler(_mark(app_file_handler))

    console_handler = logging.StreamHandler(sys.stderr)
    console_handler.setFormatter(_LabelledConsoleFormatter(labels_by_prefix))
    root.addHandler(_mark(console_handler))

    for uvicorn_logger_name in ("uvicorn", "uvicorn.error", "uvicorn.access"):
        uvicorn_logger = logging.getLogger(uvicorn_logger_name)
        uvicorn_logger.handlers.clear()
        uvicorn_logger.propagate = True
