"""FastAPI dependency providers."""

from collections.abc import Generator

from fastapi import Request
from sqlalchemy.orm import Session

from syncguard.config import Settings
from syncguard.db.session import DatabaseManager
from syncguard.services.client_service import ClientService
from syncguard.services.conflict_resolution import ConflictResolutionService
from syncguard.services.query_service import QueryService
from syncguard.services.sync_engine import SyncEngineService
from syncguard.services.sync_protocol import SyncProtocolService


def get_app_settings(request: Request) -> Settings:
    """Return active Settings bound to the FastAPI application instance."""
    return request.app.state.settings


def get_db_manager(request: Request) -> DatabaseManager:
    """Return active DatabaseManager bound to the FastAPI application instance."""
    return request.app.state.db


def get_db_session(request: Request) -> Generator[Session, None, None]:
    """Yield a scoped SQLAlchemy Session for read/API endpoints."""
    db_manager: DatabaseManager = request.app.state.db
    yield from db_manager.session_generator()


def get_sync_engine(request: Request) -> SyncEngineService:
    """Return the centralized SyncEngineService bound to the application."""
    return request.app.state.sync_engine


def get_conflict_resolution_service(request: Request) -> ConflictResolutionService:
    """Return the ConflictResolutionService bound to the application."""
    return request.app.state.conflict_resolution_service


def get_client_service(request: Request) -> ClientService:
    """Return the ClientService bound to the application."""
    return request.app.state.client_service


def get_sync_protocol_service(request: Request) -> SyncProtocolService:
    """Return the SyncProtocolService bound to the application."""
    return request.app.state.sync_protocol_service


def get_query_service(request: Request) -> QueryService:
    """Return the read-only QueryService bound to the application."""
    return request.app.state.query_service


def get_correlation_id(request: Request) -> str | None:
    """Return the request correlation ID set by middleware."""
    return getattr(request.state, "correlation_id", None)
