"""Pydantic v2 schemas for sync client registration and management."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator

from syncguard.db.models import SyncClient
from syncguard.schemas.record import _ensure_utc, _normalize_non_empty_identifier


class ClientRegisterRequest(BaseModel):
    """Request body for POST /api/v1/clients/register."""

    model_config = ConfigDict(extra="forbid")

    client_id: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Unique client identifier (letters, digits, '.', '_', ':', '-').",
    )
    name: str | None = Field(
        default=None,
        min_length=1,
        max_length=255,
        description="Optional human-readable display name for this client.",
    )
    metadata: dict[str, Any] | None = Field(
        default=None,
        description="Optional client metadata JSON object (platform, app version, etc.).",
    )

    @field_validator("client_id")
    @classmethod
    def validate_client_id(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "client_id")

    @field_validator("name")
    @classmethod
    def validate_name(cls, value: str | None) -> str | None:
        if value is None:
            return None
        cleaned = value.strip()
        if not cleaned:
            msg = "name must not be empty or whitespace."
            raise ValueError(msg)
        return cleaned


class ClientResponse(BaseModel):
    """Synchronization client state and cursor watermarks."""

    client_id: str = Field(..., description="Unique client identifier.")
    name: str | None = Field(default=None, description="Optional client display name.")
    is_active: bool = Field(..., description="Whether this client is permitted to synchronize.")
    last_synced_seq: int = Field(
        ..., ge=0, description="Highest change_log sequence durably acknowledged by this client."
    )
    last_offered_seq: int = Field(
        ..., ge=0, description="Highest change_log sequence actually delivered to this client."
    )
    last_synced_at: datetime | None = Field(
        default=None, description="UTC timestamp of the last forward acknowledgement."
    )
    metadata: dict[str, Any] | None = Field(
        default=None, description="Optional client metadata JSON."
    )
    deactivated_at: datetime | None = Field(
        default=None, description="UTC timestamp when deactivated, if inactive."
    )
    created_at: datetime = Field(..., description="UTC registration timestamp.")
    updated_at: datetime = Field(..., description="UTC last modification timestamp.")
    already_registered: bool | None = Field(
        default=None,
        description="Set on registration responses: true when returning an existing client.",
    )

    @classmethod
    def from_orm_client(
        cls,
        client: SyncClient,
        *,
        already_registered: bool | None = None,
    ) -> ClientResponse:
        """Convert an ORM SyncClient into a normalized API DTO."""
        created_at = _ensure_utc(client.created_at)
        updated_at = _ensure_utc(client.updated_at)
        assert created_at is not None
        assert updated_at is not None
        return cls(
            client_id=client.client_id,
            name=client.name,
            is_active=client.is_active,
            last_synced_seq=client.last_synced_seq,
            last_offered_seq=client.last_offered_seq,
            last_synced_at=_ensure_utc(client.last_synced_at),
            metadata=client.metadata_json,
            deactivated_at=_ensure_utc(client.deactivated_at),
            created_at=created_at,
            updated_at=updated_at,
            already_registered=already_registered,
        )


class ClientListResponse(BaseModel):
    """Paginated read-only response from GET /api/v1/clients."""

    items: list[ClientResponse]
    total: int = Field(..., ge=0)
    limit: int = Field(..., ge=1)
    offset: int = Field(..., ge=0)
    has_more: bool
