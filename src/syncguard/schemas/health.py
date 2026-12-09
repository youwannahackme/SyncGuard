"""Health check response schemas."""

from datetime import datetime

from pydantic import BaseModel, Field


class DatabaseHealth(BaseModel):
    """Database connectivity and configuration status."""

    status: str = Field(..., description="Database connectivity status ('connected' or 'error').")
    dialect: str = Field(..., description="Active SQLAlchemy database dialect.")
    journal_mode: str | None = Field(
        default=None,
        description="SQLite journal mode (expected 'wal' for file-backed SQLite).",
    )
    foreign_keys_enabled: bool | None = Field(
        default=None,
        description="Whether SQLite foreign key enforcement is active.",
    )
    tables_ready: bool = Field(
        ...,
        description="Whether all expected SyncGuard schema tables are present.",
    )
    table_count: int = Field(..., ge=0, description="Number of existing tables in the database.")


class HealthResponse(BaseModel):
    """Service liveness and readiness response."""

    status: str = Field(..., description="Overall service health ('ok' or 'degraded').")
    service: str = Field(..., description="Application name.")
    version: str = Field(..., description="Application semantic version.")
    environment: str = Field(..., description="Runtime environment name.")
    database: DatabaseHealth = Field(..., description="Database status details.")
    timestamp: datetime = Field(..., description="Server UTC timestamp.")
