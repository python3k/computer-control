from __future__ import annotations

from .api.contract import ControllerModule
from .api.dc import DcModule
from .api.vc import VcModule


def registered_modules() -> list[ControllerModule]:
    return [VcModule(), DcModule()]
