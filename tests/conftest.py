"""Shared pytest fixtures for SyncGuard tests."""

from collections.abc import Generator
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from syncguard.config import Settings
from syncguard.db.session import DatabaseManager
from syncguard.main import create_app


@pytest.fixture()
def test_db_url(tmp_path: Path) -> str:
    """Return an isolated file-backed SQLite URL so WAL mode is exercised realistically."""
    db_file = tmp_path / "syncguard_test.db"
    return f"sqlite:///{db_file.as_posix()}"


@pytest.fixture()
def db_manager(test_db_url: str) -> Generator[DatabaseManager, None, None]:
    """Provide an initialized DatabaseManager bound to an isolated WAL SQLite file."""
    manager = DatabaseManager(test_db_url, sqlite_busy_timeout_ms=5000)
    manager.init_db()
    try:
        yield manager
    finally:
        manager.dispose()


@pytest.fixture()
def client(test_db_url: str) -> Generator[TestClient, None, None]:
    """Provide a FastAPI TestClient with full lifespan startup and shutdown."""
    settings = Settings(
        app_env="test",
        database_url=test_db_url,
        sqlite_busy_timeout_ms=5000,
    )
    app = create_app(settings=settings)
    with TestClient(app) as test_client:
        yield test_client
