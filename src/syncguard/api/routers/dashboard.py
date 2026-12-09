"""Read-only dashboard summary aggregation endpoint."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from syncguard.api.deps import get_query_service
from syncguard.schemas.dashboard import DashboardSummaryResponse
from syncguard.services.query_service import QueryService

router = APIRouter(prefix="/api/v1/dashboard", tags=["Dashboard"])


@router.get(
    "/summary",
    response_model=DashboardSummaryResponse,
    summary="Retrieve live operator dashboard summary metrics",
    description=(
        "Read-only aggregate snapshot returning exact counts of clients, records, conflicts, "
        "latest sync_seq, and recent synchronization and audit activity."
    ),
)
def get_dashboard_summary(
    recent_limit: int = Query(
        default=8,
        ge=1,
        le=25,
        description="Number of recent change_log and audit_events entries to return.",
    ),
    query_service: QueryService = Depends(get_query_service),
) -> DashboardSummaryResponse:
    """Return real-time operational aggregates from a single SQLite read snapshot."""
    return query_service.get_dashboard_summary(recent_limit=recent_limit)
