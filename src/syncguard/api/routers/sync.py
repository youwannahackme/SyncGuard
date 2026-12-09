"""Incremental pull, acknowledgement, and batch push synchronization endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query

from syncguard.api.deps import get_correlation_id, get_sync_protocol_service
from syncguard.schemas.common import ErrorResponse
from syncguard.schemas.sync import (
    SyncAckRequest,
    SyncAckResponse,
    SyncPullResponse,
    SyncPushRequest,
    SyncPushResponse,
)
from syncguard.services.sync_protocol import SyncProtocolService

router = APIRouter(prefix="/api/v1/sync", tags=["Synchronization"])


@router.get(
    "/pull",
    response_model=SyncPullResponse,
    summary="Pull incremental changes since cursor",
    description=(
        "Returns ordered changes from change_log strictly after cursor (defaults to the client's "
        "last_synced_seq), including DELETE tombstones. Never advances last_synced_seq; updates "
        "last_offered_seq monotonically only to the highest sequence actually delivered."
    ),
    responses={
        400: {
            "model": ErrorResponse,
            "description": "Invalid or future cursor exceeding last_offered_seq.",
        },
        403: {"model": ErrorResponse, "description": "Client is inactive."},
        404: {"model": ErrorResponse, "description": "Client is not registered."},
        422: {"model": ErrorResponse, "description": "Invalid query parameter or limit."},
    },
)
def sync_pull(
    client_id: str = Query(
        ...,
        min_length=1,
        max_length=128,
        description="Registered active client identifier.",
    ),
    cursor: int | None = Query(
        default=None,
        ge=0,
        description="Optional starting sync_seq cursor (defaults to client's last_synced_seq).",
    ),
    limit: int | None = Query(
        default=None,
        ge=1,
        description="Maximum number of changes per page (capped by SYNCGUARD_MAX_PULL_LIMIT).",
    ),
    sync_service: SyncProtocolService = Depends(get_sync_protocol_service),
) -> SyncPullResponse:
    """Deliver a consistent paginated slice of change_log deltas."""
    return sync_service.pull(client_id=client_id, cursor=cursor, limit=limit)


@router.post(
    "/ack",
    response_model=SyncAckResponse,
    summary="Acknowledge delivered synchronization changes",
    description=(
        "Durably advances the client's last_synced_seq up to (and never beyond) its "
        "last_offered_seq. Rejects negative, backward, and beyond-offered acknowledgements; "
        "handles repeated acknowledgement of the current cursor deterministically."
    ),
    responses={
        400: {"model": ErrorResponse, "description": "ack_seq exceeds client's last_offered_seq."},
        403: {"model": ErrorResponse, "description": "Client is inactive."},
        404: {"model": ErrorResponse, "description": "Client is not registered."},
        409: {"model": ErrorResponse, "description": "Backward acknowledgement rejected."},
        422: {"model": ErrorResponse, "description": "Invalid acknowledgement request."},
    },
)
def sync_ack(
    request: SyncAckRequest,
    sync_service: SyncProtocolService = Depends(get_sync_protocol_service),
    correlation_id: str | None = Depends(get_correlation_id),
) -> SyncAckResponse:
    """Atomically advance the client's acknowledged sync cursor."""
    return sync_service.acknowledge(request, correlation_id=correlation_id)


@router.post(
    "/push",
    response_model=SyncPushResponse,
    summary="Push a batch of client mutations",
    description=(
        "Processes 1 to 100 client operations (CREATE, UPDATE, DELETE) with independent "
        "per-operation atomic transactions and client-scoped idempotency via operation_id. "
        "Conflicts are durably persisted and returned inline without corrupting sibling items."
    ),
    responses={
        403: {"model": ErrorResponse, "description": "Client is inactive."},
        404: {"model": ErrorResponse, "description": "Client is not registered."},
        422: {"model": ErrorResponse, "description": "Malformed batch push request."},
    },
)
def sync_push(
    request: SyncPushRequest,
    sync_service: SyncProtocolService = Depends(get_sync_protocol_service),
    correlation_id: str | None = Depends(get_correlation_id),
) -> SyncPushResponse:
    """Submit a batch of local client mutations for synchronized persistence."""
    return sync_service.push(request, correlation_id=correlation_id)
