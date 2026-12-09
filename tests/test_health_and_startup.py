"""Tests for FastAPI application startup, configuration, and GET /health."""

import pytest
from fastapi.testclient import TestClient
from pydantic import ValidationError

from syncguard.config import Settings
from syncguard.schemas.common import ResolutionStrategy


def test_app_startup_and_health_endpoint(client: TestClient) -> None:
    """App lifespan initializes schema and GET /health reports healthy WAL SQLite state."""
    response = client.get("/health")
    assert response.status_code == 200
    assert "X-Correlation-ID" in response.headers

    body = response.json()
    assert body["status"] == "ok"
    assert body["service"] == "SyncGuard"
    assert body["environment"] == "test"
    assert body["database"]["status"] == "connected"
    assert body["database"]["dialect"] == "sqlite"
    assert body["database"]["journal_mode"] == "wal"
    assert body["database"]["foreign_keys_enabled"] is True
    assert body["database"]["tables_ready"] is True
    assert body["database"]["table_count"] == 7


def test_health_echoes_client_correlation_id(client: TestClient) -> None:
    """Incoming X-Correlation-ID header is preserved on the response."""
    response = client.get("/health", headers={"X-Correlation-ID": "corr-phase1-check"})
    assert response.status_code == 200
    assert response.headers["X-Correlation-ID"] == "corr-phase1-check"


def test_openapi_schema_exposes_health_endpoint(client: TestClient) -> None:
    """FastAPI serves OpenAPI metadata documenting the health endpoint."""
    response = client.get("/openapi.json")
    assert response.status_code == 200
    schema = response.json()
    assert schema["info"]["title"] == "SyncGuard"
    assert "/health" in schema["paths"]


def test_settings_defaults_and_validation() -> None:
    """Central settings use approved defaults and reject invalid pull limit bounds."""
    defaults = Settings()
    assert defaults.default_resolution_strategy is ResolutionStrategy.LATEST_WRITE_WINS

    with pytest.raises(ValidationError, match="default_pull_limit"):
        Settings(default_pull_limit=500, max_pull_limit=100)
