"""Pydantic v2 schemas for read-only conflict and audit query endpoints."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, Field

from syncguard.db.models import AuditEvent, Conflict
from syncguard.schemas.record import _ensure_utc


class ConflictItemResponse(BaseModel):
    """Persisted conflict record returned by GET /api/v1/conflicts."""

    id: str = Field(..., description="Conflict UUID.")
    record_id: str = Field(..., description="Target record identifier.")
    conflict_type: str = Field(..., description="Conflict classification.")
    status: str = Field(..., description="Lifecycle status (OPEN, RESOLVED, etc.).")
    resolution_strategy: str = Field(..., description="Recorded or applied strategy.")
    client_id: str = Field(..., description="Client whose operation triggered the conflict.")
    base_version: int = Field(..., ge=0, description="Client's observed base version.")
    server_version: int = Field(..., ge=1, description="Server version at conflict detection.")
    resulting_version: int | None = Field(
        default=None, description="New record version produced upon resolution."
    )
    base_payload: dict[str, Any] | None = Field(
        default=None, description="Base version payload snapshot."
    )
    server_payload: dict[str, Any] | None = Field(
        default=None, description="Server payload at conflict detection."
    )
    client_payload: dict[str, Any] | None = Field(
        default=None, description="Incoming client payload."
    )
    resolved_payload: dict[str, Any] | None = Field(
        default=None, description="Winning or merged payload once resolved."
    )
    conflicting_fields: list[str] | dict[str, Any] | None = Field(
        default=None, description="Recorded differing or conflicting field paths."
    )
    resolution_notes: str | None = Field(default=None)
    resolved_by: str | None = Field(default=None)
    resolved_at: datetime | None = Field(default=None)
    created_at: datetime = Field(..., description="UTC timestamp when detected.")

    @classmethod
    def from_orm_conflict(cls, conflict: Conflict) -> ConflictItemResponse:
        created_at = _ensure_utc(conflict.created_at)
        assert created_at is not None
        return cls(
            id=conflict.id,
            record_id=conflict.record_id,
            conflict_type=conflict.conflict_type,
            status=conflict.status,
            resolution_strategy=conflict.resolution_strategy,
            client_id=conflict.client_id,
            base_version=conflict.base_version,
            server_version=conflict.server_version,
            resulting_version=conflict.resulting_version,
            base_payload=conflict.base_payload_json,
            server_payload=conflict.server_payload_json,
            client_payload=conflict.client_payload_json,
            resolved_payload=conflict.resolved_payload_json,
            conflicting_fields=conflict.conflicting_fields_json,
            resolution_notes=conflict.resolution_notes,
            resolved_by=conflict.resolved_by,
            resolved_at=_ensure_utc(conflict.resolved_at),
            created_at=created_at,
        )


class ConflictListResponse(BaseModel):
    """Paginated response from GET /api/v1/conflicts."""

    items: list[ConflictItemResponse]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    has_more: bool


class AuditEventResponse(BaseModel):
    """Immutable audit ledger entry returned by GET /api/v1/audit."""

    id: int = Field(..., ge=1)
    correlation_id: str | None = None
    record_id: str | None = None
    entity_type: str | None = None
    client_id: str | None = None
    idempotency_key: str | None = None
    event_type: str
    outcome: str
    base_version: int | None = None
    previous_version: int | None = None
    resulting_version: int | None = None
    sync_seq: int | None = None
    conflict_id: str | None = None
    details: dict[str, Any] | None = None
    created_at: datetime

    @classmethod
    def from_orm_audit(cls, event: AuditEvent) -> AuditEventResponse:
        created_at = _ensure_utc(event.created_at)
        assert created_at is not None
        return cls(
            id=event.id,
            correlation_id=event.correlation_id,
            record_id=event.record_id,
            entity_type=event.entity_type,
            client_id=event.client_id,
            idempotency_key=event.idempotency_key,
            event_type=event.event_type,
            outcome=event.outcome,
            base_version=event.base_version,
            previous_version=event.previous_version,
            resulting_version=event.resulting_version,
            sync_seq=event.sync_seq,
            conflict_id=event.conflict_id,
            details=event.details_json,
            created_at=created_at,
        )


class AuditListResponse(BaseModel):
    """Paginated response from GET /api/v1/audit."""

    items: list[AuditEventResponse]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    has_more: bool
