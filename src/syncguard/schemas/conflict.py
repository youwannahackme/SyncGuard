"""Pydantic v2 request and response schemas for conflict resolution."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from syncguard.schemas.common import ConflictResolveStrategy
from syncguard.schemas.record import _normalize_non_empty_identifier


class ConflictResolveRequest(BaseModel):
    """Request body for POST /api/v1/conflicts/{conflict_id}/resolve."""

    model_config = ConfigDict(extra="forbid")

    strategy: ConflictResolveStrategy = Field(
        ...,
        description=(
            "Resolution strategy to apply: LATEST_WRITE_WINS (full-record server-order LWW), "
            "THREE_WAY_MERGE (recursive field-level merge), or MANUAL (explicit merged_payload)."
        ),
    )
    resolved_by: str = Field(
        ...,
        min_length=1,
        max_length=128,
        description="Identifier of the client or operator executing the resolution.",
    )
    merged_payload: dict[str, Any] | None = Field(
        default=None,
        description="Required when strategy is MANUAL; must be omitted for automated strategies.",
    )
    resolution_notes: str | None = Field(
        default=None,
        max_length=1000,
        description="Optional operator or system notes persisted with the resolution outcome.",
    )

    @field_validator("resolved_by")
    @classmethod
    def validate_resolved_by(cls, value: str) -> str:
        return _normalize_non_empty_identifier(value, "resolved_by")

    @model_validator(mode="after")
    def validate_strategy_payload_rules(self) -> ConflictResolveRequest:
        if self.strategy is ConflictResolveStrategy.MANUAL:
            if self.merged_payload is None:
                msg = "merged_payload is required when strategy is MANUAL."
                raise ValueError(msg)
        elif self.merged_payload is not None:
            msg = f"merged_payload must not be provided when strategy is {self.strategy.value}."
            raise ValueError(msg)
        return self


class FieldConflictDetail(BaseModel):
    """Base, server, and client values for a single conflicting field path."""

    base_present: bool = Field(..., description="Whether the field existed in the base snapshot.")
    base: Any = Field(default=None, description="Value in the base version snapshot.")
    server_present: bool = Field(
        ..., description="Whether the field exists in the current server record."
    )
    server: Any = Field(default=None, description="Value in the current server record.")
    client_present: bool = Field(
        ..., description="Whether the field existed in the incoming client payload."
    )
    client: Any = Field(default=None, description="Value submitted by the client.")


class ConflictResolveResponse(BaseModel):
    """Structured outcome returned by POST /api/v1/conflicts/{conflict_id}/resolve."""

    conflict_id: str = Field(..., description="Identifier of the target conflict.")
    record_id: str = Field(..., description="Identifier of the affected record.")
    conflict_type: str = Field(..., description="Detected conflict category.")
    strategy: ConflictResolveStrategy = Field(..., description="Resolution strategy executed.")
    status: str = Field(
        ...,
        description="Conflict status after the attempt ('RESOLVED' or 'OPEN').",
    )
    previous_server_version: int = Field(
        ..., ge=1, description="Authoritative server version prior to resolution."
    )
    new_version: int | None = Field(
        default=None,
        ge=1,
        description="New authoritative record version when resolution was applied.",
    )
    sync_seq: int | None = Field(
        default=None,
        ge=1,
        description="Monotonic change_log sync_seq emitted when resolution was applied.",
    )
    merged_payload: dict[str, Any] | None = Field(
        default=None,
        description="Winning or merged record payload when resolution was applied.",
    )
    conflicting_fields: list[str] = Field(
        default_factory=list,
        description="Dotted field paths with genuine conflicts when status remains OPEN.",
    )
    field_conflicts: dict[str, FieldConflictDetail] | None = Field(
        default=None,
        description="Base/server/client evidence for each unresolved conflicting field.",
    )
    resolved_by: str | None = Field(
        default=None,
        description="Actor that completed the resolution (null if conflict remains OPEN).",
    )
    resolved_at: datetime | None = Field(
        default=None,
        description="UTC timestamp of resolution (null if conflict remains OPEN).",
    )
