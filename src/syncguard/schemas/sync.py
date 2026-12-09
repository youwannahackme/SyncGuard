"""Pydantic v2 schemas for pull, ack, and push synchronization endpoints."""

from __future__ import annotations

from datetime import datetime
from enum import StrEnum
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syncguard.db.models import ChangeLog
from syncguard.schemas.common import OperationType
from syncguard.schemas.record import _ensure_utc, _normalize_non_empty_identifier


class SyncChangeItem(BaseModel):
    """Single ordered change-log delta delivered by GET /api/v1/sync/pull."""

    sync_seq: int = Field(..., ge=1, description="Globally monotonic change-log sequence number.")
    record_id: str = Field(..., description="Affected record identifier.")
    entity_type: str = Field(..., description="Logical entity type of the record.")
    operation_type: OperationType = Field(..., description="CREATE, UPDATE, or DELETE.")
    version: int = Field(..., ge=1, description="Record version produced by this operation.")
    payload: dict[str, Any] = Field(
        ..., description="Record payload snapshot (or final payload for DELETE tombstones)."
    )
    is_deleted: bool = Field(..., description="True when this entry represents a tombstone.")
    client_id: str = Field(..., description="Client that originated this change.")
    timestamp: datetime = Field(..., description="Server UTC timestamp when committed.")

    @classmethod
    def from_orm_change(cls, change: ChangeLog) -> SyncChangeItem:
        ts = _ensure_utc(change.created_at)
        assert ts is not None
        return cls(
            sync_seq=change.sync_seq,
            record_id=change.record_id,
            entity_type=change.entity_type,
            operation_type=OperationType(change.operation_type),
            version=change.version,
            payload=change.payload_json,
            is_deleted=change.is_deleted,
            client_id=change.client_id,
            timestamp=ts,
        )


class SyncPullResponse(BaseModel):
    """Paginated incremental synchronization response from GET /api/v1/sync/pull."""

    client_id: str = Field(..., description="Requesting client identifier.")
    cursor: int = Field(..., ge=0, description="Effective starting cursor used for this pull.")
    next_cursor: int = Field(
        ..., ge=0, description="Cursor to pass for the next page (highest delivered or cursor)."
    )
    highest_delivered_seq: int | None = Field(
        default=None,
        ge=1,
        description="Highest sync_seq actually delivered in this response (null when empty).",
    )
    has_more: bool = Field(..., description="True when additional changes exist beyond this page.")
    last_synced_seq: int = Field(
        ..., ge=0, description="Client's current acknowledged cursor (never advanced by pull)."
    )
    last_offered_seq: int = Field(
        ..., ge=0, description="Client's highest offered cursor after this pull."
    )
    changes: list[SyncChangeItem] = Field(
        default_factory=list, description="Ordered changes strictly ascending by sync_seq."
    )


class SyncAckRequest(BaseModel):
    """Request body for POST /api/v1/sync/ack."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Registered active client acknowledging delivered changes.",
    )
    ack_seq: int = Field(
        ...,
        ge=0,
        description="Highest delivered sync_seq the client has durably persisted locally.",
    )

    @field_validator("ack_seq", mode="before")
    @classmethod
    def reject_boolean_ack_seq(cls, value: Any) -> Any:
        if isinstance(value, bool):
            msg = "ack_seq must be a non-negative integer, not a boolean."
            raise ValueError(msg)
        return value

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")


class SyncAckResponse(BaseModel):
    """Acknowledgement confirmation from POST /api/v1/sync/ack."""

    client_id: str = Field(..., description="Client identifier.")
    previous_synced_seq: int = Field(
        ..., ge=0, description="Client's last_synced_seq prior to this acknowledgement."
    )
    last_synced_seq: int = Field(
        ..., ge=0, description="Client's authoritative acknowledged cursor."
    )
    last_offered_seq: int = Field(
        ..., ge=0, description="Client's current highest offered sequence."
    )
    last_synced_at: datetime | None = Field(
        default=None, description="UTC timestamp of the last forward acknowledgement."
    )
    advanced: bool = Field(
        ..., description="True when last_synced_seq advanced; false on idempotent repeat ack."
    )


class PushItemStatus(StrEnum):
    """Per-operation outcome status inside a batch push response."""

    APPLIED = "APPLIED"
    CONFLICT = "CONFLICT"
    VALIDATION_ERROR = "VALIDATION_ERROR"
    IDEMPOTENCY_CONFLICT = "IDEMPOTENCY_CONFLICT"
    ERROR = "ERROR"


class SyncPushOperation(BaseModel):
    """Single operation submitted in POST /api/v1/sync/push.

    Per-operation field requirements (entity_type, base_version, payload) are validated
    independently inside the service so one invalid operation does not abort valid
    sibling operations in the same batch.
    """

    model_config = ConfigDict(extra="forbid")

    operation_id: str = Field(
        ...,
        min_length=1,
        max_length=255,
        description="Stable client-scoped idempotency key for this operation.",
    )
    operation_type: OperationType = Field(
        ..., description="Operation to perform: CREATE, UPDATE, or DELETE."
    )
    record_id: str | None = Field(
        default=None,
        description="Target record ID (optional for CREATE; required for UPDATE/DELETE).",
    )
    entity_type: str | None = Field(
        default=None,
        description="Logical entity type (required for CREATE).",
    )
    base_version: Any = Field(
        default=None,
        description="Positive integer observed version (required for UPDATE/DELETE).",
    )
    payload: Any = Field(
        default=None,
        description="JSON object payload (required for CREATE/UPDATE; omitted for DELETE).",
    )

    @field_validator("operation_id")
    @classmethod
    def validate_operation_id(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            msg = "operation_id must not be empty or whitespace."
            raise ValueError(msg)
        return cleaned


class SyncPushRequest(BaseModel):
    """Request body for POST /api/v1/sync/push."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Registered active client submitting the operation batch.",
    )
    operations: list[SyncPushOperation] = Field(
        ...,
        min_length=1,
        max_length=100,
        description="Ordered list of 1 to 100 client mutations processed independently.",
    )

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")


class SyncPushOperationResult(BaseModel):
    """Per-operation result returned inside SyncPushResponse."""

    operation_id: str = Field(..., description="Echoed client operation_id / idempotency key.")
    operation_type: OperationType = Field(..., description="Submitted operation type.")
    record_id: str | None = Field(default=None, description="Target or server-generated record ID.")
    status: PushItemStatus = Field(..., description="Outcome category for this operation.")
    replayed: bool = Field(
        default=False,
        description="True when replayed from a previously completed idempotency key.",
    )
    http_status: int = Field(..., description="Equivalent HTTP status code for this operation.")
    version: int | None = Field(default=None, description="Resulting record version when applied.")
    sync_seq: int | None = Field(
        default=None, description="Emitted change_log sync_seq when applied."
    )
    is_deleted: bool | None = Field(
        default=None, description="Tombstone state when operation succeeded."
    )
    conflict_id: str | None = Field(
        default=None, description="Persisted conflict ID when status is CONFLICT."
    )
    conflict_type: str | None = Field(
        default=None, description="Detected conflict category when status is CONFLICT."
    )
    error_code: str | None = Field(
        default=None, description="Machine-readable error code when not APPLIED."
    )
    message: str | None = Field(
        default=None, description="Human-readable diagnostic message when not APPLIED."
    )
    details: dict[str, Any] | None = Field(
        default=None, description="Structured conflict or validation context."
    )


class SyncPushResponse(BaseModel):
    """Batch push response summarizing independent per-operation outcomes."""

    client_id: str = Field(..., description="Submitting client identifier.")
    batch_mode: Literal["PARTIAL_PER_OPERATION"] = Field(
        default="PARTIAL_PER_OPERATION",
        description="Each operation commits independently so one failure never corrupts siblings.",
    )
    total_operations: int = Field(..., ge=1)
    applied_count: int = Field(..., ge=0)
    replayed_count: int = Field(..., ge=0)
    conflict_count: int = Field(..., ge=0)
    error_count: int = Field(..., ge=0)
    latest_server_seq: int = Field(..., ge=0)
    results: list[SyncPushOperationResult] = Field(..., description="Per-operation outcomes.")
