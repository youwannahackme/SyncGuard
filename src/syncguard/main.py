"""FastAPI application factory and ASGI entrypoint for SyncGuard."""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator, Awaitable, Callable
from contextlib import asynccontextmanager
from pathlib import Path

from fastapi import FastAPI, Request, Response
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from syncguard.api.routers import audit, clients, conflicts, dashboard, health, records, sync
from syncguard.config import Settings, get_settings
from syncguard.db.session import DatabaseManager
from syncguard.errors import register_exception_handlers
from syncguard.services.client_service import ClientService
from syncguard.services.conflict_resolution import ConflictResolutionService
from syncguard.services.query_service import QueryService
from syncguard.services.sync_engine import SyncEngineService
from syncguard.services.sync_protocol import SyncProtocolService

WEB_DIR = Path(__file__).resolve().parent / "web"


def _configure_logging(log_level: str) -> None:
    """Configure baseline application logging without overriding existing handlers."""
    level = getattr(logging, log_level.upper(), logging.INFO)
    logging.basicConfig(
        level=level,
        format="%(asctime)s %(levelname)s [%(name)s] %(message)s",
    )


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build and configure an isolated SyncGuard FastAPI application instance."""
    active_settings = settings or get_settings()
    _configure_logging(active_settings.log_level)

    db_manager = DatabaseManager(
        active_settings.database_url,
        sqlite_busy_timeout_ms=active_settings.sqlite_busy_timeout_ms,
    )

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        db_manager.init_db()
        try:
            yield
        finally:
            db_manager.dispose()

    application = FastAPI(
        title=active_settings.app_name,
        version=active_settings.app_version,
        description=(
            "SyncGuard — Real-Time Data Synchronization Engine with version tracking, "
            "conflict detection and resolution, incremental sync cursors, idempotency, "
            "tombstones, and immutable audit history."
        ),
        lifespan=lifespan,
    )

    sync_engine = SyncEngineService(db_manager, active_settings)
    application.state.settings = active_settings
    application.state.db = db_manager
    application.state.sync_engine = sync_engine
    application.state.conflict_resolution_service = ConflictResolutionService(
        db_manager, active_settings
    )
    application.state.client_service = ClientService(db_manager)
    application.state.sync_protocol_service = SyncProtocolService(
        db_manager, active_settings, sync_engine
    )
    application.state.query_service = QueryService(db_manager)

    @application.middleware("http")
    async def correlation_id_middleware(
        request: Request,
        call_next: Callable[[Request], Awaitable[Response]],
    ) -> Response:
        correlation_id = request.headers.get("X-Correlation-ID") or str(uuid.uuid4())
        request.state.correlation_id = correlation_id
        response = await call_next(request)
        response.headers["X-Correlation-ID"] = correlation_id
        return response

    register_exception_handlers(application)
    application.include_router(health.router)
    application.include_router(dashboard.router)
    application.include_router(clients.router)
    application.include_router(records.router)
    application.include_router(sync.router)
    application.include_router(conflicts.router)
    application.include_router(audit.router)

    if WEB_DIR.is_dir():
        application.mount("/static", StaticFiles(directory=str(WEB_DIR)), name="static")

        @application.get("/", include_in_schema=False)
        def serve_dashboard_root() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

        @application.get("/dashboard", include_in_schema=False)
        def serve_dashboard_alias() -> FileResponse:
            return FileResponse(WEB_DIR / "index.html")

    return application


app = create_app()
