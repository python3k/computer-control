from __future__ import annotations

import ctypes
import logging
import os
import shutil
from pathlib import Path
from typing import Callable

logger = logging.getLogger(__name__)

RUN_PREFIX = "run-"
_PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
_STILL_ACTIVE = 259


def windows_process_alive(pid: int) -> bool:
    kernel32 = ctypes.windll.kernel32
    handle = kernel32.OpenProcess(_PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return False
    try:
        exit_code = ctypes.c_ulong()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return False
        return exit_code.value == _STILL_ACTIVE
    finally:
        kernel32.CloseHandle(handle)


class ImageFolder:
    """This process's own folder for images, `<root>/run-<pid>`, emptied at start and at every camera mode off, and
    removed at stop.

    At start it also removes the run folders of processes that are no longer running (left by a hard stop, which
    skips the clean-up at stop). Folders of running processes are left alone, so a second CC on another port keeps
    its images.
    """

    def __init__(
        self,
        root: Path,
        pid: int | None = None,
        process_alive: Callable[[int], bool] = windows_process_alive,
    ) -> None:
        self._root = root
        self._pid = os.getpid() if pid is None else pid
        self._process_alive = process_alive
        self.path = root / f"{RUN_PREFIX}{self._pid}"

    def prepare(self) -> None:
        self._remove_folders_of_ended_processes()
        self._remove(self.path)
        self.path.mkdir(parents=True, exist_ok=True)

    def make_sure_it_exists(self) -> None:
        if self.path.is_dir():
            return
        logger.warning("Image folder %s was gone; created it again before the capture", self.path)
        self.path.mkdir(parents=True, exist_ok=True)

    def wipe(self) -> None:
        self._remove(self.path)

    def empty(self) -> None:
        if not self.path.is_dir():
            return
        for entry in self.path.iterdir():
            self._remove_entry(entry)

    @staticmethod
    def _remove_entry(entry: Path) -> None:
        try:
            if entry.is_dir():
                shutil.rmtree(entry)
            else:
                entry.unlink()
        except OSError:
            logger.exception("Could not remove %s while emptying the image folder", entry)

    def _remove_folders_of_ended_processes(self) -> None:
        if not self._root.is_dir():
            return
        for folder in self._root.iterdir():
            owner_pid = _owner_pid(folder)
            if owner_pid is None or owner_pid == self._pid:
                continue
            if self._process_alive(owner_pid):
                continue
            logger.info("Removing images left by ended process %d: %s", owner_pid, folder)
            self._remove(folder)

    @staticmethod
    def _remove(folder: Path) -> None:
        if not folder.exists():
            return
        try:
            shutil.rmtree(folder)
        except OSError:
            logger.exception("Could not remove image folder %s", folder)


def _owner_pid(folder: Path) -> int | None:
    if not folder.is_dir() or not folder.name.startswith(RUN_PREFIX):
        return None
    digits = folder.name[len(RUN_PREFIX):]
    if not digits.isdigit():
        return None
    return int(digits)
