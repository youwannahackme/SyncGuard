"""Tests for SQLite WAL/foreign-key configuration, schema creation, and constraints."""

from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from syncguard.db.models import (
    EXPECTED_TABLES,
    AuditEvent,
    ChangeLog,
    Conflict,
    IdempotencyKey,
    Record,
    RecordVersion,
    SyncClient,
)
from syncguard.db.session import DatabaseManager


def test_database_connectivity(db_manager: DatabaseManager) -> None:
    """Database session executes basic queries cleanly."""
    with db_manager.engine.connect() as conn:
        result = conn.execute(text("SELECT 1")).scalar_one()
    assert result == 1


def test_all_seven_tables_exist(db_manager: DatabaseManager) -> None:
    """Schema initialization creates all seven approved SyncGuard tables."""
    existing_tables = set(db_manager.list_tables())
    assert existing_tables == EXPECTED_TABLES
    assert len(existing_tables) == 7


def test_sqlite_wal_and_foreign_keys_enabled(db_manager: DatabaseManager) -> None:
    """File-backed SQLite runs in WAL mode with foreign keys and busy timeout enabled."""
    pragmas = db_manager.get_sqlite_pragmas()
    assert pragmas["journal_mode"] == "wal"
    assert pragmas["foreign_keys"] == 1
    assert pragmas["busy_timeout"] == 5000


def test_foreign_key_constraint_enforced_at_runtime(db_manager: DatabaseManager) -> None:
    """Inserting a child row with a missing parent record fails due to FK enforcement."""
    with pytest.raises(IntegrityError):
        with db_manager.write_transaction() as session:
            orphan_version = RecordVersion(
                record_id="non-existent-record",
                version=1,
                payload_json={"title": "orphan"},
                is_deleted=False,
                operation_type="CREATE",
                client_id="client-1",
                sync_seq=1,
            )
            session.add(orphan_version)


def test_sync_client_offered_seq_guard_constraint(db_manager: DatabaseManager) -> None:
    """sync_clients stores last_offered_seq and forbids last_synced_seq > last_offered_seq."""
    with db_manager.write_transaction() as session:
        session.add(
            SyncClient(
                client_id="client-valid",
                name="Edge Device A",
                last_offered_seq=10,
                last_synced_seq=10,
            )
        )

    with pytest.raises(IntegrityError):
        with db_manager.write_transaction() as session:
            session.add(
                SyncClient(
                    client_id="client-invalid",
                    name="Bad Ack Client",
                    last_offered_seq=5,
                    last_synced_seq=6,
                )
            )


def test_core_orm_models_relationships_and_unique_constraints(
    db_manager: DatabaseManager,
) -> None:
    """All seven ORM models persist, relate cleanly, and enforce uniqueness constraints."""
    with db_manager.write_transaction() as session:
        record = Record(
            id="rec-1",
            entity_type="task",
            payload_json={"title": "Init"},
            version=1,
            is_deleted=False,
            created_by="client-1",
            updated_by="client-1",
            last_sync_seq=1,
        )
        session.add(record)
        session.flush()

        change = ChangeLog(
            record_id=record.id,
            entity_type=record.entity_type,
            version=1,
            operation_type="CREATE",
            payload_json={"title": "Init"},
            is_deleted=False,
            client_id="client-1",
        )
        session.add(change)
        session.flush()
        assert change.sync_seq >= 1

        version_row = RecordVersion(
            record_id=record.id,
            version=1,
            payload_json={"title": "Init"},
            is_deleted=False,
            operation_type="CREATE",
            client_id="client-1",
            sync_seq=change.sync_seq,
        )
        conflict = Conflict(
            id="conf-1",
            record_id=record.id,
            conflict_type="STALE_UPDATE",
            status="OPEN",
            resolution_strategy="OPTIMISTIC_REJECT",
            client_id="client-2",
            base_version=0,
            server_version=1,
            server_payload_json={"title": "Init"},
            client_payload_json={"title": "Stale"},
        )
        audit = AuditEvent(
            correlation_id="corr-1",
            record_id=record.id,
            entity_type="task",
            client_id="client-2",
            event_type="CONFLICT_DETECTED",
            outcome="REJECTED",
            conflict_id=conflict.id,
        )
        idem = IdempotencyKey(
            client_id="client-1",
            idempotency_key="key-1",
            request_hash="a" * 64,
            http_status=201,
            response_body_json={"id": "rec-1"},
            expires_at=datetime.now(UTC) + timedelta(hours=24),
        )
        session.add_all([version_row, conflict, audit, idem])

    # Verify relationships load cleanly in a fresh session
    session = db_manager.session_factory()
    try:
        loaded = session.get(Record, "rec-1")
        assert loaded is not None
        assert len(loaded.versions) == 1
        assert len(loaded.changes) == 1
        assert len(loaded.conflicts) == 1
        assert len(loaded.conflicts[0].audit_events) == 1
    finally:
        session.close()

    # Verify duplicate (client_id, idempotency_key) is rejected
    with pytest.raises(IntegrityError):
        with db_manager.write_transaction() as session:
            session.add(
                IdempotencyKey(
                    client_id="client-1",
                    idempotency_key="key-1",
                    request_hash="b" * 64,
                    http_status=200,
                    response_body_json={},
                    expires_at=datetime.now(UTC) + timedelta(hours=24),
                )
            )


def test_write_transaction_rolls_back_atomically_on_error(
    db_manager: DatabaseManager,
) -> None:
    """An exception inside write_transaction rolls back all flushed changes."""
    with pytest.raises(RuntimeError, match="simulated failure"):
        with db_manager.write_transaction() as session:
            session.add(
                SyncClient(
                    client_id="client-rollback",
                    name="Should Roll Back",
                    last_offered_seq=0,
                    last_synced_seq=0,
                )
            )
            session.flush()
            raise RuntimeError("simulated failure")

    session = db_manager.session_factory()
    try:
        assert session.get(SyncClient, "client-rollback") is None
    finally:
        session.close()


def test_change_log_sync_seq_is_strictly_monotonic(db_manager: DatabaseManager) -> None:
    """SQLite AUTOINCREMENT assigns strictly increasing sync_seq values."""
    with db_manager.write_transaction() as session:
        session.add(
            Record(
                id="rec-seq",
                entity_type="note",
                payload_json={"text": "v1"},
                version=1,
                is_deleted=False,
                created_by="client-1",
                updated_by="client-1",
                last_sync_seq=0,
            )
        )
        session.flush()
        first = ChangeLog(
            record_id="rec-seq",
            entity_type="note",
            version=1,
            operation_type="CREATE",
            payload_json={"text": "v1"},
            is_deleted=False,
            client_id="client-1",
        )
        second = ChangeLog(
            record_id="rec-seq",
            entity_type="note",
            version=2,
            operation_type="UPDATE",
            payload_json={"text": "v2"},
            is_deleted=False,
            client_id="client-1",
        )
        session.add_all([first, second])
        session.flush()
        assert second.sync_seq > first.sync_seq
