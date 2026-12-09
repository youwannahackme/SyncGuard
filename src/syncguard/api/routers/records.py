"""Core record CRUD and tombstone API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Body, Depends, Header, Query, Response, status
from pydantic import ValidationError

from syncguard.api.deps import get_correlation_id, get_sync_engine
from syncguard.errors import InvalidPayloadError
from syncguard.schemas.common import ErrorResponse
from syncguard.schemas.record import (
    RecordCreateRequest,
    RecordDeleteRequest,
    RecordListResponse,
    RecordResponse,
    RecordUpdateRequest,
)
from syncguard.services.sync_engine import SyncEngineService

router = APIRouter(prefix="/api/v1/records", tags=["Records"])


@router.post(
    "",
    response_model=RecordResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create a synchronized record",
    responses={
        409: {
            "model": ErrorResponse,
            "description": "Duplicate record ID conflict or idempotency payload mismatch.",
        },
        422: {"model": ErrorResponse, "description": "Input or payload validation failed."},
    },
)
def create_record(
    request: RecordCreateRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Optional client-scoped idempotency key for retry-safe creates.",
    ),
    sync_engine: SyncEngineService = Depends(get_sync_engine),
    correlation_id: str | None = Depends(get_correlation_id),
) -> RecordResponse:
    """Create a version-1 record, initial snapshot, change-log entry, and audit event."""
    result = sync_engine.create_record_idempotent(
        request,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
    )
    response.status_code = result.http_status
    if result.replayed:
        response.headers["X-Idempotent-Replay"] = "true"
    return result.record


@router.get(
    "",
    response_model=RecordListResponse,
    summary="List synchronized records",
)
def list_records(
    entity_type: str | None = Query(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional filter by logical entity_type.",
    ),
    include_deleted: bool = Query(
        default=False,
        description="Include soft-deleted tombstone records when true.",
    ),
    limit: int = Query(
        default=50,
        ge=1,
        le=200,
        description="Maximum number of records to return.",
    ),
    offset: int = Query(
        default=0,
        ge=0,
        description="Pagination offset.",
    ),
    sync_engine: SyncEngineService = Depends(get_sync_engine),
) -> RecordListResponse:
    """Return a paginated list of records (excluding tombstones by default)."""
    return sync_engine.list_records(
        entity_type=entity_type,
        include_deleted=include_deleted,
        limit=limit,
        offset=offset,
    )


@router.get(
    "/{record_id}",
    response_model=RecordResponse,
    summary="Retrieve a single record",
    responses={
        404: {"model": ErrorResponse, "description": "Record does not exist."},
        410: {"model": ErrorResponse, "description": "Record has been soft-deleted (tombstone)."},
    },
)
def get_record(
    record_id: str,
    include_deleted: bool = Query(
        default=False,
        description="Return tombstone metadata and payload instead of 410 Gone when deleted.",
    ),
    sync_engine: SyncEngineService = Depends(get_sync_engine),
) -> RecordResponse:
    """Retrieve the authoritative state of a single record."""
    return sync_engine.get_record(record_id, include_deleted=include_deleted)


@router.put(
    "/{record_id}",
    response_model=RecordResponse,
    summary="Update a synchronized record",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid future base_version."},
        404: {"model": ErrorResponse, "description": "Record does not exist."},
        409: {
            "model": ErrorResponse,
            "description": "Stale update, deleted-record conflict, or idempotency mismatch.",
        },
        422: {"model": ErrorResponse, "description": "Input or payload validation failed."},
    },
)
def update_record(
    record_id: str,
    request: RecordUpdateRequest,
    response: Response,
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Optional client-scoped idempotency key for retry-safe updates.",
    ),
    sync_engine: SyncEngineService = Depends(get_sync_engine),
    correlation_id: str | None = Depends(get_correlation_id),
) -> RecordResponse:
    """Apply a version-checked update or persist a conflict record before returning 409."""
    result = sync_engine.update_record_idempotent(
        record_id,
        request,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
    )
    response.status_code = result.http_status
    if result.replayed:
        response.headers["X-Idempotent-Replay"] = "true"
    return result.record


def _resolve_delete_request(
    body: RecordDeleteRequest | None,
    client_id: str | None,
    base_version: int | None,
) -> RecordDeleteRequest:
    """Normalize DELETE parameters from JSON body (preferred) or query parameters."""
    if body is not None:
        if (client_id is not None and client_id != body.client_id) or (
            base_version is not None and base_version != body.base_version
        ):
            raise InvalidPayloadError(
                "Query parameters conflict with the DELETE JSON request body."
            )
        return body

    if client_id is None or base_version is None:
        missing = []
        if client_id is None:
            missing.append("client_id")
        if base_version is None:
            missing.append("base_version")
        raise InvalidPayloadError(
            f"Missing required delete parameter(s): {', '.join(missing)}.",
            details={"missing_fields": missing},
        )

    try:
        return RecordDeleteRequest(client_id=client_id, base_version=base_version)
    except ValidationError as exc:
        raise InvalidPayloadError(
            "Invalid delete parameters.",
            details={"errors": exc.errors()},
        ) from exc


@router.delete(
    "/{record_id}",
    response_model=RecordResponse,
    summary="Soft-delete a synchronized record (tombstone)",
    responses={
        400: {"model": ErrorResponse, "description": "Invalid future base_version."},
        404: {"model": ErrorResponse, "description": "Record does not exist."},
        409: {
            "model": ErrorResponse,
            "description": "Stale/concurrent delete conflict or idempotency mismatch.",
        },
        410: {"model": ErrorResponse, "description": "Record is already deleted at this version."},
        422: {"model": ErrorResponse, "description": "Missing or invalid delete parameters."},
    },
)
def delete_record(
    record_id: str,
    response: Response,
    body: RecordDeleteRequest | None = Body(default=None),
    client_id: str | None = Query(
        default=None,
        description="Client ID submitting the delete (optional when provided in JSON body).",
    ),
    base_version: int | None = Query(
        default=None,
        description="Observed record version (optional when provided in JSON body).",
    ),
    idempotency_key: str | None = Header(
        default=None,
        alias="Idempotency-Key",
        description="Optional client-scoped idempotency key for retry-safe deletes.",
    ),
    sync_engine: SyncEngineService = Depends(get_sync_engine),
    correlation_id: str | None = Depends(get_correlation_id),
) -> RecordResponse:
    """Soft-delete a record as a versioned tombstone without physical row removal."""
    delete_request = _resolve_delete_request(body, client_id, base_version)
    result = sync_engine.delete_record_idempotent(
        record_id,
        delete_request,
        correlation_id=correlation_id,
        idempotency_key=idempotency_key,
    )
    response.status_code = result.http_status
    if result.replayed:
        response.headers["X-Idempotent-Replay"] = "true"
    return result.record
