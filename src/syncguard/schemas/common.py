"""Shared domain enumerations and common API schemas."""

from enum import StrEnum
from typing import Any

from pydantic import BaseModel, Field


class OperationType(StrEnum):
    """Supported client mutation operations."""

    CREATE = "CREATE"
    UPDATE = "UPDATE"
    DELETE = "DELETE"


class ResolutionStrategy(StrEnum):
    """Approved conflict-resolution strategies for SyncGuard."""

    LATEST_WRITE_WINS = "LATEST_WRITE_WINS"
    THREE_WAY_MERGE = "THREE_WAY_MERGE"
    OPTIMISTIC_REJECT = "OPTIMISTIC_REJECT"


class ConflictResolveStrategy(StrEnum):
    """Strategies accepted by POST /api/v1/conflicts/{conflict_id}/resolve."""

    LATEST_WRITE_WINS = "LATEST_WRITE_WINS"
    THREE_WAY_MERGE = "THREE_WAY_MERGE"
    MANUAL = "MANUAL"


class ConflictType(StrEnum):
    """Categories of synchronization conflicts."""

    STALE_UPDATE = "STALE_UPDATE"
    UPDATE_ON_DELETED = "UPDATE_ON_DELETED"
    DELETE_ON_UPDATED = "DELETE_ON_UPDATED"
    CONCURRENT_DELETE = "CONCURRENT_DELETE"
    CREATE_COLLISION = "CREATE_COLLISION"


class ConflictStatus(StrEnum):
    """Lifecycle states for recorded conflicts."""

    OPEN = "OPEN"
    RESOLVED = "RESOLVED"
    AUTO_RESOLVED = "AUTO_RESOLVED"
    REJECTED = "REJECTED"
    MANUALLY_RESOLVED = "MANUALLY_RESOLVED"


class AuditEventType(StrEnum):
    """Immutable audit ledger event categories."""

    RECORD_CREATED = "RECORD_CREATED"
    RECORD_UPDATED = "RECORD_UPDATED"
    RECORD_DELETED = "RECORD_DELETED"
    CONFLICT_DETECTED = "CONFLICT_DETECTED"
    CONFLICT_RESOLVED = "CONFLICT_RESOLVED"
    CONFLICT_RESOLUTION_BLOCKED = "CONFLICT_RESOLUTION_BLOCKED"
    CONFLICT_AUTO_RESOLVED = "CONFLICT_AUTO_RESOLVED"
    CONFLICT_REJECTED = "CONFLICT_REJECTED"
    CONFLICT_MANUALLY_RESOLVED = "CONFLICT_MANUALLY_RESOLVED"
    CLIENT_REGISTERED = "CLIENT_REGISTERED"
    CLIENT_DEACTIVATED = "CLIENT_DEACTIVATED"
    SYNC_ACKED = "SYNC_ACKED"


class AuditOutcome(StrEnum):
    """Outcome classification for audited operations."""

    APPLIED = "APPLIED"
    RESOLVED = "RESOLVED"
    UNRESOLVED = "UNRESOLVED"
    AUTO_RESOLVED = "AUTO_RESOLVED"
    REJECTED = "REJECTED"
    MANUALLY_RESOLVED = "MANUALLY_RESOLVED"
    REPLAYED = "REPLAYED"
    REGISTERED = "REGISTERED"
    DEACTIVATED = "DEACTIVATED"
    ACKED = "ACKED"


class ErrorResponse(BaseModel):
    """Standardized error payload returned by all SyncGuard API endpoints."""

    error_code: str = Field(..., description="Machine-readable error identifier.")
    message: str = Field(..., description="Human-readable error description.")
    details: dict[str, Any] | None = Field(
        default=None,
        description="Optional structured context for debugging or client recovery.",
    )
    correlation_id: str | None = Field(
        default=None,
        description="Request correlation identifier for tracing.",
    )
