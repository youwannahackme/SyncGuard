"""Health and readiness endpoint."""

from fastapi import APIRouter, Depends, Response, status

from syncguard.api.deps import get_app_settings, get_db_manager
from syncguard.config import Settings
from syncguard.db.base import utc_now
from syncguard.db.session import DatabaseManager
from syncguard.schemas.health import HealthResponse

router = APIRouter(tags=["System"])


@router.get(
    "/health",
    response_model=HealthResponse,
    summary="Service health and database readiness check",
    description=(
        "Verifies application liveness, SQLite database connectivity, WAL mode, "
        "foreign-key enforcement, and schema table readiness."
    ),
)
def health_check(
    response: Response,
    settings: Settings = Depends(get_app_settings),
    db_manager: DatabaseManager = Depends(get_db_manager),
) -> HealthResponse:
    """Return service and database operational readiness status."""
    db_health = db_manager.check_health()
    is_healthy = db_health.status == "connected" and db_health.tables_ready

    if not is_healthy:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return HealthResponse(
        status="ok" if is_healthy else "degraded",
        service=settings.app_name,
        version=settings.app_version,
        environment=settings.app_env,
        database=db_health,
        timestamp=utc_now(),
    )
