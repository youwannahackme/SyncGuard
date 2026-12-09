"""Central environment-driven configuration for SyncGuard."""

from __future__ import annotations

import os
from functools import lru_cache

from dotenv import load_dotenv
from pydantic import BaseModel, Field, model_validator

from syncguard import __version__
from syncguard.schemas.common import ResolutionStrategy


class Settings(BaseModel):
    """Validated runtime settings loaded from environment variables."""

    app_name: str = Field(default="SyncGuard", min_length=1, max_length=100)
    app_version: str = Field(default=__version__, min_length=1, max_length=32)
    app_env: str = Field(default="development", min_length=1, max_length=32)
    log_level: str = Field(default="INFO", min_length=1, max_length=16)
    host: str = Field(default="127.0.0.1", min_length=1, max_length=255)
    port: int = Field(default=8000, ge=1, le=65535)

    database_url: str = Field(default="sqlite:///./data/syncguard.db", min_length=1)
    sqlite_busy_timeout_ms: int = Field(default=5000, ge=100, le=60000)

    default_resolution_strategy: ResolutionStrategy = Field(
        default=ResolutionStrategy.LATEST_WRITE_WINS
    )
    idempotency_ttl_hours: int = Field(default=24, ge=1, le=720)
    max_payload_bytes: int = Field(default=65536, ge=256, le=10485760)
    default_pull_limit: int = Field(default=100, ge=1, le=1000)
    max_pull_limit: int = Field(default=500, ge=1, le=5000)

    @model_validator(mode="after")
    def validate_pull_limits(self) -> Settings:
        """Ensure default pull page size does not exceed maximum pull limit."""
        if self.default_pull_limit > self.max_pull_limit:
            msg = "default_pull_limit cannot be greater than max_pull_limit"
            raise ValueError(msg)
        return self


def load_settings(*, load_env_file: bool = True) -> Settings:
    """Build validated Settings from environment variables (with optional .env fallback)."""
    if load_env_file:
        load_dotenv(override=False)

    return Settings(
        app_name=os.getenv("SYNCGUARD_APP_NAME", "SyncGuard"),
        app_version=__version__,
        app_env=os.getenv("SYNCGUARD_APP_ENV", "development"),
        log_level=os.getenv("SYNCGUARD_LOG_LEVEL", "INFO").upper(),
        host=os.getenv("SYNCGUARD_HOST", "127.0.0.1"),
        port=int(os.getenv("SYNCGUARD_PORT", "8000")),
        database_url=os.getenv("SYNCGUARD_DATABASE_URL", "sqlite:///./data/syncguard.db"),
        sqlite_busy_timeout_ms=int(os.getenv("SYNCGUARD_SQLITE_BUSY_TIMEOUT_MS", "5000")),
        default_resolution_strategy=ResolutionStrategy(
            os.getenv(
                "SYNCGUARD_DEFAULT_RESOLUTION_STRATEGY",
                ResolutionStrategy.LATEST_WRITE_WINS.value,
            )
        ),
        idempotency_ttl_hours=int(os.getenv("SYNCGUARD_IDEMPOTENCY_TTL_HOURS", "24")),
        max_payload_bytes=int(os.getenv("SYNCGUARD_MAX_PAYLOAD_BYTES", "65536")),
        default_pull_limit=int(os.getenv("SYNCGUARD_DEFAULT_PULL_LIMIT", "100")),
        max_pull_limit=int(os.getenv("SYNCGUARD_MAX_PULL_LIMIT", "500")),
    )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached process-wide application settings."""
    return load_settings()
