"""Pydantic v2 schema for read-only dashboard summary statistics."""

from __future__ import annotations

from datetime import datetime

from pydantic import BaseModel, Field

from syncguard.schemas.query import AuditEventResponse
from syncguard.schemas.sync import SyncChangeItem


class DashboardSummaryResponse(BaseModel):
    """Aggregate read-only operational metrics sourced from a single SQLite read snapshot."""

    active_clients: int = Field(..., ge=0)
    inactive_clients: int = Field(..., ge=0)
    total_clients: int = Field(..., ge=0)
    active_records: int = Field(..., ge=0)
    deleted_records: int = Field(..., ge=0)
    total_records: int = Field(..., ge=0)
    open_conflicts: int = Field(..., ge=0)
    resolved_conflicts: int = Field(..., ge=0)
    total_conflicts: int = Field(..., ge=0)
    latest_sync_seq: int = Field(..., ge=0)
    recent_changes: list[SyncChangeItem] = Field(
        default_factory=list,
        description="Most recent change_log operations in descending sync_seq order.",
    )
    recent_audit_events: list[AuditEventResponse] = Field(
        default_factory=list,
        description="Most recent immutable audit events in descending id order.",
    )
    generated_at: datetime = Field(..., description="Server UTC timestamp when snapshot was read.")
