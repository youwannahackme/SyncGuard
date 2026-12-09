"""Conflict inspection and resolution API endpoints."""

from __future__ import annotations

from datetime import datetime

from fastapi import APIRouter, Depends, Query, Response

from syncguard.api.deps import (
    get_conflict_resolution_service,
    get_correlation_id,
    get_query_service,
)
from syncguard.schemas.common import ConflictStatus, ConflictType, ErrorResponse
from syncguard.schemas.conflict import ConflictResolveRequest, ConflictResolveResponse
from syncguard.schemas.query import ConflictListResponse
from syncguard.services.conflict_resolution import ConflictResolutionService
from syncguard.services.query_service import QueryService

router = APIRouter(prefix="/api/v1/conflicts", tags=["Conflicts"])


@router.get(
    "",
    response_model=ConflictListResponse,
    summary="List persisted synchronization conflicts",
    description=(
        "Read-only paginated inspection of persisted conflicts ordered deterministically by "
        "(created_at, id). Supports filtering by status, record_id, client_id, conflict_type, "
        "and UTC date window."
    ),
    responses={
        422: {"model": ErrorResponse, "description": "Invalid filter or pagination parameter."},
    },
)
def list_conflicts(
    status: ConflictStatus | None = Query(
        default=None, description="Filter by conflict status (e.g., OPEN, RESOLVED)."
    ),
    record_id: str | None = Query(
        default=None, min_length=1, max_length=128, description="Filter by target record ID."
    ),
    client_id: str | None = Query(
        default=None, min_length=1, max_length=128, description="Filter by originating client ID."
    ),
    conflict_type: ConflictType | None = Query(
        default=None, description="Filter by conflict category."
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
) -> ConflictListResponse:
    """Return paginated conflict forensics without mutating database state."""
    return query_service.list_conflicts(
        status=status,
        record_id=record_id,
        client_id=client_id,
        conflict_type=conflict_type,
        created_from=created_from,
        created_to=created_to,
        limit=limit,
        offset=offset,
    )


@router.post(
    "/{conflict_id}/resolve",
    response_model=ConflictResolveResponse,
    summary="Resolve an open synchronization conflict",
    description=(
        "Resolves an OPEN conflict using LATEST_WRITE_WINS (full-record server-order LWW), "
        "THREE_WAY_MERGE (recursive field-level JSON merge), or MANUAL (explicit merged payload). "
        "If THREE_WAY_MERGE detects genuine same-field conflicts, the conflict remains OPEN and "
        "HTTP 409 is returned with exact conflicting field paths and base/server/client evidence."
    ),
    responses={
        200: {
            "model": ConflictResolveResponse,
            "description": "Conflict resolved and persisted as a new record version.",
        },
        404: {
            "model": ErrorResponse,
            "description": "Conflict or target record not found.",
        },
        409: {
            "model": ConflictResolveResponse,
            "description": (
                "Unresolved field conflicts from THREE_WAY_MERGE (ConflictResolveResponse with "
                "status='OPEN'), or conflict state error (ErrorResponse: already resolved, stale "
                "server version, deleted target record, or unsupported conflict type)."
            ),
        },
        422: {
            "model": ErrorResponse,
            "description": "Validation or payload size error.",
        },
    },
)
def resolve_conflict(
    conflict_id: str,
    request: ConflictResolveRequest,
    response: Response,
    conflict_service: ConflictResolutionService = Depends(get_conflict_resolution_service),
    correlation_id: str | None = Depends(get_correlation_id),
) -> ConflictResolveResponse:
    """Execute conflict resolution atomically and return the structured resolution outcome."""
    http_status, result = conflict_service.resolve_conflict(
        conflict_id,
        request,
        correlation_id=correlation_id,
    )
    response.status_code = http_status
    return result
