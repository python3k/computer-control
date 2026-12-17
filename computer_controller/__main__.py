from __future__ import annotations

import uvicorn

from .app import create_app
from .logging_setup import configure_logging
from .registry import registered_modules
from .settings import ControllerSettings


def main() -> None:
    settings = ControllerSettings.from_env()
    settings.require_allowed_bind()
    modules = registered_modules()
    configure_logging(settings.log_dir, {module.name: module.label for module in modules})
    app = create_app(settings, modules)
    config = uvicorn.Config(app, host=settings.host, port=settings.port, log_config=None)
    server = uvicorn.Server(config)
    app.state.server = server
    server.run()


if __name__ == "__main__":
    main()
