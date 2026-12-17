from __future__ import annotations

import asyncio
import threading
from concurrent.futures import BrokenExecutor, ThreadPoolExecutor
from typing import Callable, TypeVar

from .errors import ControllerError

T = TypeVar("T")

_thread_state = threading.local()


def _initialize_com_for_uia() -> None:
    import uiautomation

    _thread_state.initializer = uiautomation.UIAutomationInitializerInThread()


class UiaWorker:
    """Runs every UIA call on one dedicated thread that owns its COM initialisation.

    UIA is COM based; a single owning thread keeps COM apartment rules intact and
    serialises access to the one desktop the controller acts on.
    """

    def __init__(self) -> None:
        self._executor = ThreadPoolExecutor(
            max_workers=1,
            thread_name_prefix="uia-worker",
            initializer=_initialize_com_for_uia,
        )

    async def run(self, operation: Callable[[], T]) -> T:
        loop = asyncio.get_running_loop()
        try:
            return await loop.run_in_executor(self._executor, operation)
        except BrokenExecutor as exc:
            raise ControllerError("UIA_UNAVAILABLE", f"UI Automation could not be initialised: {exc}") from exc

    def shutdown(self) -> None:
        self._executor.shutdown(wait=False, cancel_futures=True)
