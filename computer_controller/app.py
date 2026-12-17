from __future__ import annotations

import logging
from collections.abc import Awaitable, Callable, Sequence
from contextlib import asynccontextmanager

from fastapi import Depends, FastAPI, Header, Request

from . import registry
from .api.contract import ControllerModule
from .auth import verify_auth
from .health import SERVICE_NAME, build_health_router
from .logging_setup import configure_logging
from .module_state import ModuleState
from .prefix_dispatch import install_module_exception_handlers, install_module_middleware
from .settings import ControllerSettings

MODULE_HEALTH_SUFFIX = "/health"


def build_module_auth(settings: ControllerSettings, prefix: str) -> Callable[..., Awaitable[None]]:
    public_health_path = prefix + MODULE_HEALTH_SUFFIX

    async def require_auth(request: Request, authorization: str | None = Header(default=None)) -> None:
        if request.url.path == public_health_path:
            return
        verify_auth(settings, authorization)

    return require_auth


logger = logging.getLogger(__name__)


class ModuleStartError(RuntimeError):
    def __init__(self, module_name: str, cause: BaseException) -> None:
        super().__init__(f"Module {module_name!r} failed to start: {cause!r}")
        self.module_name = module_name


async def _stop_modules(modules: Sequence[ControllerModule], module_states: dict[str, ModuleState]) -> None:
    for module in reversed(modules):
        try:
            await module.stop()
            module_states[module.name] = ModuleState.STOPPED
            logger.info("Module %s stopped", module.name)
        except Exception:
            logger.exception("Module %s failed to stop", module.name)


def create_app(
    settings: ControllerSettings | None = None,
    modules: Sequence[ControllerModule] | None = None,
) -> FastAPI:
    settings = settings or ControllerSettings.from_env()
    modules = list(modules if modules is not None else registry.registered_modules())
    module_states: dict[str, ModuleState] = {module.name: ModuleState.NOT_STARTED for module in modules}

    # Mounted sub-apps never get their lifespan run by FastAPI, so every module's start and stop runs from this one.
    @asynccontextmanager
    async def lifespan(app: FastAPI):
        configure_logging(settings.log_dir, {module.name: module.label for module in modules})
        started_modules: list[ControllerModule] = []
        for module in modules:
            try:
                await module.start(settings)
            except Exception as exc:
                module_states[module.name] = ModuleState.FAILED
                logger.exception("Module %s failed to start", module.name)
                await _stop_modules(started_modules, module_states)
                raise ModuleStartError(module.name, exc) from exc
            module_states[module.name] = ModuleState.STARTED
            started_modules.append(module)
            logger.info("Module %s started", module.name)
        yield
        await _stop_modules(started_modules, module_states)

    app = FastAPI(title=SERVICE_NAME, version="0.1.0", lifespan=lifespan)
    app.state.settings = settings
    app.state.module_states = module_states

    app.include_router(build_health_router())
    for module in modules:
        module_router = module.build_router(settings)
        dependencies = [Depends(build_module_auth(settings, module.prefix))] if module.requires_auth else []
        app.include_router(module_router, prefix=module.prefix, dependencies=dependencies)
    install_module_exception_handlers(app, modules)
    install_module_middleware(app, modules)
    return app
