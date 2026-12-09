"""Pydantic v2 request and response schemas for core record operations."""

from __future__ import annotations

import re
from datetime import UTC, datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syncguard.db.models import Record

_IDENTIFIER_PATTERN = re.compile(r"^[A-Za-z0-9._:-]+$")


def _normalize_non_empty_identifier(value: str, field_name: str) -> str:
    cleaned = value.strip()
    if not cleaned:
        msg = f"{field_name} must not be empty or whitespace."
        raise ValueError(msg)
    if not _IDENTIFIER_PATTERN.match(cleaned):
        msg = (
            f"{field_name} may only contain letters, digits, dots, underscores, "
            "colons, and hyphens."
        )
        raise ValueError(msg)
    return cleaned


def _ensure_utc(dt: datetime | None) -> datetime | None:
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


class RecordCreateRequest(BaseModel):
    """Request body for POST /api/v1/records."""

    model_config = ConfigDict(extra="forbid")

    id: str | None = Field(
        default=None,
        min_length=1,
        max_length=128,
        description="Optional client-supplied record ID. A UUID4 is generated if omitted.",
    )
    entity_type: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Logical entity collection/type (e.g., 'task', 'customer', 'order').",
    )
    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Identifier of the client submitting the creation.",
    )
    payload: dict[str, Any] = Field(
        ...,
        description="JSON object representing the record state.",
    )

    @field_validator("id")
    @classmethod
    def validate_id(cls, value: str | None) -> str | None:
        if value is None:
            return None
        return _normalize_non_empty_identifier(value, "id")

    @field_validator("entity_type")
    @classmethod
    def validate_entity_type(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "entity_type")

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")


class RecordUpdateRequest(BaseModel):
    """Request body for PUT /api/v1/records/{record_id}."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Identifier of the client submitting the update.",
    )
    base_version: int = Field(
        ...,
        ge=1,
        description="Record version the client observed before making this update.",
    )
    payload: dict[str, Any] = Field(
        ...,
        description="Replacement JSON object payload for the record.",
    )

    @field_validator("base_version", mode="before")
    @classmethod
    def reject_boolean_base_version(cls, value: Any) -> Any:
        if isinstance(value, bool):
            msg = "base_version must be a positive integer, not a boolean."
            raise ValueError(msg)
        return value

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")


class RecordDeleteRequest(BaseModel):
    """Request body for DELETE /api/v1/records/{record_id}."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Identifier of the client submitting the deletion.",
    )
    base_version: int = Field(
        ...,
        ge=1,
        description="Record version the client observed before deleting.",
    )

    @field_validator("base_version", mode="before")
    @classmethod
    def reject_boolean_base_version(cls, value: Any) -> Any:
        if isinstance(value, bool):
            msg = "base_version must be a positive integer, not a boolean."
            raise ValueError(msg)
        return value

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")


class RecordResponse(BaseModel):
    """Authoritative record representation returned by SyncGuard."""

    id: str = Field(..., description="Unique record identifier.")
    entity_type: str = Field(..., description="Logical entity type.")
    payload: dict[str, Any] = Field(..., description="Current JSON payload.")
    version: int = Field(..., ge=1, description="Current strictly monotonic record version.")
    is_deleted: bool = Field(..., description="True when this record is a tombstone.")
    deleted_at: datetime | None = Field(
        default=None, description="UTC timestamp when soft-deleted, if tombstoned."
    )
    deleted_by: str | None = Field(
        default=None, description="Client ID that soft-deleted the record, if tombstoned."
    )
    created_by: str = Field(..., description="Client ID that created the record.")
    updated_by: str = Field(..., description="Client ID that last mutated the record.")
    last_sync_seq: int = Field(
        ..., ge=0, description="Global monotonic change_log sequence for the latest state."
    )
    created_at: datetime = Field(..., description="UTC creation timestamp.")
    updated_at: datetime = Field(..., description="UTC last update timestamp.")

    @classmethod
    def from_orm_record(cls, record: Record) -> RecordResponse:
        """Convert an ORM Record instance into a normalized API response DTO."""
        created_at = _ensure_utc(record.created_at)
        updated_at = _ensure_utc(record.updated_at)
        assert created_at is not None
        assert updated_at is not None
        return cls(
            id=record.id,
            entity_type=record.entity_type,
            payload=record.payload_json,
            version=record.version,
            is_deleted=record.is_deleted,
            deleted_at=_ensure_utc(record.deleted_at),
            deleted_by=record.deleted_by,
            created_by=record.created_by,
            updated_by=record.updated_by,
            last_sync_seq=record.last_sync_seq,
            created_at=created_at,
            updated_at=updated_at,
        )


class RecordListResponse(BaseModel):
    """Paginated list of records."""

    items: list[RecordResponse] = Field(..., description="Records in the current page.")
    total: int = Field(..., ge=0, description="Total matching records across all pages.")
    limit: int = Field(..., ge=1, description="Requested page size.")
    offset: int = Field(..., ge=0, description="Requested pagination offset.")
    has_more: bool = Field(..., description="Whether additional records exist beyond this page.")
