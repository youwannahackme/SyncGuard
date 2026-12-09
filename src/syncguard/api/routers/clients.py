"""Client registration, retrieval, and deactivation API endpoints."""

from __future__ import annotations

from fastapi import APIRouter, Depends, Query, Response, status

from syncguard.api.deps import get_client_service, get_correlation_id
from syncguard.schemas.client import ClientListResponse, ClientRegisterRequest, ClientResponse
from syncguard.schemas.common import ErrorResponse
from syncguard.services.client_service import ClientService

router = APIRouter(prefix="/api/v1/clients", tags=["Clients"])


@router.get(
    "",
    response_model=ClientListResponse,
    summary="List registered sync clients",
    description=(
        "Read-only paginated list of registered sync clients ordered deterministically by "
        "(created_at, client_id). Supports optional filtering by active status."
    ),
)
def list_clients(
    is_active: bool | None = Query(
        default=None, description="Optional filter by client active status."
    ),
    limit: int = Query(default=50, ge=1, le=200, description="Page size (max 200)."),
    offset: int = Query(default=0, ge=0, description="Pagination offset."),
    client_service: ClientService = Depends(get_client_service),
) -> ClientListResponse:
    """Return paginated registered clients without mutating database state."""
    return client_service.list_clients(is_active=is_active, limit=limit, offset=offset)


@router.post(
    "/register",
    response_model=ClientResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Register a synchronization client",
    description=(
        "Registers a new active sync client with cursors initialized to 0 (HTTP 201). "
        "Re-submitting an existing client_id deterministically returns its preserved "
        "synchronization state without resetting cursors or active status (HTTP 200)."
    ),
    responses={
        200: {"model": ClientResponse, "description": "Existing client state returned unchanged."},
        201: {"model": ClientResponse, "description": "New sync client registered."},
        422: {"model": ErrorResponse, "description": "Invalid client_id or malformed request."},
    },
)
def register_client(
    request: ClientRegisterRequest,
    response: Response,
    client_service: ClientService = Depends(get_client_service),
    correlation_id: str | None = Depends(get_correlation_id),
) -> ClientResponse:
    """Register a sync client idempotently without losing existing cursor progress."""
    http_status, client_dto = client_service.register_client(request, correlation_id=correlation_id)
    response.status_code = http_status
    return client_dto


@router.get(
    "/{client_id}",
    response_model=ClientResponse,
    summary="Retrieve sync client status and cursors",
    responses={
        404: {"model": ErrorResponse, "description": "Client is not registered."},
    },
)
def get_client(
    client_id: str,
    client_service: ClientService = Depends(get_client_service),
) -> ClientResponse:
    """Return a client's active status, last_synced_seq, and last_offered_seq."""
    return client_service.get_client(client_id)


@router.post(
    "/{client_id}/deactivate",
    response_model=ClientResponse,
    summary="Deactivate a sync client",
    description=(
        "Marks a registered client inactive so it can no longer push, pull, or acknowledge "
        "changes. Preserves all synchronization, conflict, and audit history."
    ),
    responses={
        404: {"model": ErrorResponse, "description": "Client is not registered."},
    },
)
def deactivate_client(
    client_id: str,
    client_service: ClientService = Depends(get_client_service),
    correlation_id: str | None = Depends(get_correlation_id),
) -> ClientResponse:
    """Deactivate a sync client without deleting its historical sync data."""
    return client_service.deactivate_client(client_id, correlation_id=correlation_id)
