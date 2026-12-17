from __future__ import annotations

from .api.cc import CcModule
from .api.contract import ControllerModule
from .api.dbc import DbcModule
from .api.dc import DcModule
from .api.uiac import UiacModule
from .api.vc import VcModule


def registered_modules() -> list[ControllerModule]:
    return [VcModule(), DcModule(), UiacModule(), DbcModule(), CcModule()]
