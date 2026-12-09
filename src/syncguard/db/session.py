"""SQLAlchemy engine, SQLite WAL/FK setup, and session lifecycle management."""

from __future__ import annotations

import logging
from collections.abc import Generator
from contextlib import contextmanager
from pathlib import Path
from typing import Any

from sqlalchemy import Engine, create_engine, event, inspect, text
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from syncguard.db.base import Base
from syncguard.db.models import EXPECTED_TABLES
from syncguard.schemas.health import DatabaseHealth

logger = logging.getLogger(__name__)


def _ensure_sqlite_directory(database_url: str) -> None:
    """Create parent directory for file-backed SQLite databases if missing."""
    parsed = make_url(database_url)
    if parsed.get_backend_name() != "sqlite":
        return
    db_path = parsed.database
    if not db_path or db_path == ":memory:":
        return
    Path(db_path).expanduser().resolve().parent.mkdir(parents=True, exist_ok=True)


def _configure_sqlite_engine(engine: Engine, busy_timeout_ms: int) -> None:
    """Attach SQLite WAL, foreign-key, busy-timeout, and explicit transaction hooks."""

    @event.listens_for(engine, "connect")
    def _on_connect(dbapi_connection: Any, _connection_record: Any) -> None:
        # Disable Python sqlite3 implicit transactions so SQLAlchemy controls
        # BEGIN / BEGIN IMMEDIATE / COMMIT / ROLLBACK explicitly.
        dbapi_connection.isolation_level = None
        cursor = dbapi_connection.cursor()
        try:
            cursor.execute("PRAGMA foreign_keys = ON;")
            cursor.execute(f"PRAGMA busy_timeout = {int(busy_timeout_ms)};")
            cursor.execute("PRAGMA journal_mode = WAL;")
            cursor.execute("PRAGMA synchronous = NORMAL;")
        finally:
            cursor.close()

    @event.listens_for(engine, "begin")
    def _on_begin(conn: Any) -> None:
        if conn.info.get("sqlite_begin_immediate"):
            conn.exec_driver_sql("BEGIN IMMEDIATE")
        else:
            conn.exec_driver_sql("BEGIN")


class DatabaseManager:
    """Owns the SQLAlchemy Engine and Session factory for an application instance."""

    def __init__(self, database_url: str, *, sqlite_busy_timeout_ms: int = 5000) -> None:
        self.database_url = database_url
        self.sqlite_busy_timeout_ms = sqlite_busy_timeout_ms

        _ensure_sqlite_directory(database_url)
        parsed = make_url(database_url)
        self.is_sqlite = parsed.get_backend_name() == "sqlite"

        engine_kwargs: dict[str, Any] = {"pool_pre_ping": True}
        if self.is_sqlite:
            engine_kwargs["connect_args"] = {
                "check_same_thread": False,
                "timeout": sqlite_busy_timeout_ms / 1000.0,
            }

        self.engine: Engine = create_engine(database_url, **engine_kwargs)
        if self.is_sqlite:
            _configure_sqlite_engine(self.engine, sqlite_busy_timeout_ms)

        self.session_factory: sessionmaker[Session] = sessionmaker(
            bind=self.engine,
            autoflush=False,
            autocommit=False,
            expire_on_commit=False,
        )

    def init_db(self) -> None:
        """Create all registered SyncGuard tables and apply safe additive column migrations."""
        Base.metadata.create_all(bind=self.engine)
        if self.is_sqlite:
            self._apply_sqlite_additive_migrations()

    def _apply_sqlite_additive_migrations(self) -> None:
        """Idempotently add Phase 4 columns to pre-existing SQLite databases without data loss."""
        inspector = inspect(self.engine)
        if "sync_clients" not in inspector.get_table_names():
            return
        existing_cols = {col["name"] for col in inspector.get_columns("sync_clients")}
        with self.engine.begin() as conn:
            if "is_active" not in existing_cols:
                conn.execute(
                    text("ALTER TABLE sync_clients ADD COLUMN is_active BOOLEAN NOT NULL DEFAULT 1")
                )
            if "deactivated_at" not in existing_cols:
                conn.execute(text("ALTER TABLE sync_clients ADD COLUMN deactivated_at DATETIME"))
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_sync_clients_is_active "
                    "ON sync_clients (is_active)"
                )
            )

    def dispose(self) -> None:
        """Close all pooled connections cleanly."""
        self.engine.dispose()

    def session_generator(self) -> Generator[Session, None, None]:
        """Yield a scoped database session for FastAPI dependency injection."""
        session = self.session_factory()
        try:
            yield session
        finally:
            session.close()

    @contextmanager
    def write_transaction(self) -> Generator[Session, None, None]:
        """Open a serialized write session (uses BEGIN IMMEDIATE on SQLite).

        Intended for mutating sync operations in subsequent phases so concurrent
        writers serialize cleanly and conflict/idempotency writes commit explicitly
        before returning HTTP conflict responses.
        """
        with self.engine.connect() as conn:
            if self.is_sqlite:
                conn.info["sqlite_begin_immediate"] = True
            try:
                with conn.begin():
                    session = Session(
                        bind=conn,
                        autoflush=False,
                        autocommit=False,
                        expire_on_commit=False,
                    )
                    try:
                        yield session
                        session.flush()
                    finally:
                        session.close()
            finally:
                if self.is_sqlite:
                    conn.info.pop("sqlite_begin_immediate", None)

    def get_sqlite_pragmas(self) -> dict[str, Any]:
        """Query live SQLite PRAGMA settings for diagnostics and verification."""
        if not self.is_sqlite:
            return {}
        with self.engine.connect() as conn:
            journal_mode = str(conn.execute(text("PRAGMA journal_mode;")).scalar_one()).lower()
            foreign_keys = int(conn.execute(text("PRAGMA foreign_keys;")).scalar_one())
            busy_timeout = int(conn.execute(text("PRAGMA busy_timeout;")).scalar_one())
            synchronous = int(conn.execute(text("PRAGMA synchronous;")).scalar_one())
        return {
            "journal_mode": journal_mode,
            "foreign_keys": foreign_keys,
            "busy_timeout": busy_timeout,
            "synchronous": synchronous,
        }

    def list_tables(self) -> list[str]:
        """Return sorted list of existing tables in the configured database."""
        return sorted(inspect(self.engine).get_table_names())

    def check_health(self) -> DatabaseHealth:
        """Verify database connectivity, expected tables, and SQLite configuration."""
        dialect = self.engine.dialect.name
        try:
            with self.engine.connect() as conn:
                conn.execute(text("SELECT 1"))
            tables = set(self.list_tables())
            tables_ready = EXPECTED_TABLES.issubset(tables)
            journal_mode: str | None = None
            foreign_keys_enabled: bool | None = None
            if self.is_sqlite:
                pragmas = self.get_sqlite_pragmas()
                journal_mode = str(pragmas["journal_mode"])
                foreign_keys_enabled = bool(pragmas["foreign_keys"])
            return DatabaseHealth(
                status="connected",
                dialect=dialect,
                journal_mode=journal_mode,
                foreign_keys_enabled=foreign_keys_enabled,
                tables_ready=tables_ready,
                table_count=len(tables),
            )
        except Exception:
            logger.exception("Database health check failed")
            return DatabaseHealth(
                status="error",
                dialect=dialect,
                journal_mode=None,
                foreign_keys_enabled=None,
                tables_ready=False,
                table_count=0,
            )
