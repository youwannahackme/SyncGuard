"""Read-only audit ledger query endpoints."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query

from syncguard.api.deps import get_query_service
from syncguard.schemas.common import AuditEventType, AuditOutcome, ErrorResponse
from syncguard.schemas.query import AuditListResponse
from syncguard.services.query_service import QueryService

router = APIRouter(prefix="/api/v1/audit", tags=["Audit"])


@router.get(
    "",
    response_model=AuditListResponse,
    summary="List immutable audit events",
    description=(
        "Read-only paginated inspection of SyncGuard's immutable audit ledger ordered "
        "deterministically by ascending event id. Supports filtering by record_id, client_id, "
        "event_type, outcome, conflict_id, and UTC date window."
    ),
    responses={
        422: {"model": ErrorResponse, "description": "Invalid filter or pagination parameter."},
    },
)
def list_audit_events(
    record_id: str | None = Query(
        default=None, min_length=1, max_length=128, description="Filter by target record ID."
    ),
    client_id: str | None = Query(
        default=None, min_length=1, max_length=128, description="Filter by client ID."
    ),
    event_type: AuditEventType | None = Query(
        default=None, description="Filter by audit event type."
    ),
    outcome: AuditOutcome | None = Query(default=None, description="Filter by audit outcome."),
    conflict_id: str | None = Query(
        default=None, min_length=1, max_length=64, description="Filter by linked conflict ID."
    ),
    created_from: datetime | None = Query(
        default=None, description="Inclusive ISO-8601 lower bound on created_at."
    ),
    created_to: datetime | None = Query(
        default=None, description="Inclusive ISO-8601 upper bound on created_at."
    ),
    limit: int = Query(default=50, ge=1, le=200, description="Page size (max 200)."),
    offset: int = Query(default=0, ge=0, description="Pagination offset."),
    query_service: QueryService = Depends(get_query_service),
) -> AuditListResponse:
    """Return paginated immutable audit events without mutating database state."""
    return query_service.list_audit_events(
        record_id=record_id,
        client_id=client_id,
        event_type=event_type,
        outcome=outcome,
        conflict_id=conflict_id,
        created_from=created_from,
        created_to=created_to,
        limit=limit,
        offset=offset,
    )
