"""FastAPI application factory with lifecycle-managed monitoring runtime and optional DCG."""

from contextlib import asynccontextmanager

from fastapi import FastAPI

from .collectors.scheduler import MonitorRuntime
from .config import HostAgentConfig
from .routers import dcg, health, monitor
from .security import AccessControlMiddleware
from .services.dcg import DcgService


def create_app(config: HostAgentConfig, *, start_monitor_background: bool = True) -> FastAPI:
    monitor_runtime = (
        MonitorRuntime(config, start_background=start_monitor_background)
        if config.monitoring.enable
        else None
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI):
        if monitor_runtime is not None and start_monitor_background:
            monitor_runtime.start()
        try:
            yield
        finally:
            if monitor_runtime is not None:
                monitor_runtime.stop()

    app = FastAPI(
        title="Host Agent",
        version="0.2.0",
        docs_url=None,
        redoc_url=None,
        openapi_url=None,
        lifespan=lifespan,
    )
    app.state.config = config
    app.state.dcg_service = DcgService(config.dcg) if config.dcg.enable else None
    app.state.monitor_runtime = monitor_runtime

    app.add_middleware(AccessControlMiddleware, config=config)
    app.include_router(health.router)
    app.include_router(monitor.router)
    if config.dcg.enable:
        app.include_router(dcg.router)
    return app
