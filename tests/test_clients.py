"""Integration tests for Phase 4A client registration, retrieval, deactivation, and migration."""

from __future__ import annotations

import sqlite3
from pathlib import Path

from fastapi.testclient import TestClient
from sqlalchemy import select

from syncguard.db.models import AuditEvent, Record
from syncguard.db.session import DatabaseManager


def test_register_new_client_and_retrieve(client: TestClient) -> None:
    """POST /api/v1/clients/register creates an active client with zeroed cursors."""
    resp = client.post(
        "/api/v1/clients/register",
        headers={"X-Correlation-ID": "corr-reg-1"},
        json={
            "client_id": "mobile-ios-1",
            "name": "Alice iPhone",
            "metadata": {"platform": "ios", "app_version": "1.2.0"},
        },
    )
    assert resp.status_code == 201
    body = resp.json()
    assert body["client_id"] == "mobile-ios-1"
    assert body["name"] == "Alice iPhone"
    assert body["is_active"] is True
    assert body["last_synced_seq"] == 0
    assert body["last_offered_seq"] == 0
    assert body["last_synced_at"] is None
    assert body["deactivated_at"] is None
    assert body["already_registered"] is False
    assert body["metadata"] == {"platform": "ios", "app_version": "1.2.0"}
    assert body["created_at"]

    get_resp = client.get("/api/v1/clients/mobile-ios-1")
    assert get_resp.status_code == 200
    assert get_resp.json()["client_id"] == "mobile-ios-1"
    assert get_resp.json()["is_active"] is True


def test_duplicate_registration_is_deterministic_and_preserves_cursors(client: TestClient) -> None:
    """Re-registering an existing client returns 200 without resetting sync progress."""
    first = client.post(
        "/api/v1/clients/register",
        json={"client_id": "edge-node-1", "name": "Edge 1"},
    )
    assert first.status_code == 201

    # Advance client's offered and synced cursors via real push -> pull -> ack
    push = client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "edge-node-1",
            "operations": [
                {
                    "operation_id": "op-seed-1",
                    "operation_type": "CREATE",
                    "record_id": "r-1",
                    "entity_type": "task",
                    "payload": {"title": "Seed"},
                }
            ],
        },
    )
    assert push.status_code == 200

    pull = client.get("/api/v1/sync/pull", params={"client_id": "edge-node-1"})
    assert pull.status_code == 200
    assert pull.json()["last_offered_seq"] == 1

    ack = client.post("/api/v1/sync/ack", json={"client_id": "edge-node-1", "ack_seq": 1})
    assert ack.status_code == 200
    assert ack.json()["last_synced_seq"] == 1

    # Re-register the same client_id
    dup = client.post(
        "/api/v1/clients/register",
        json={"client_id": "edge-node-1", "name": "Attempt Overwrite"},
    )
    assert dup.status_code == 200
    dup_body = dup.json()
    assert dup_body["already_registered"] is True
    assert dup_body["last_synced_seq"] == 1
    assert dup_body["last_offered_seq"] == 1
    assert dup_body["name"] == "Edge 1"
    assert dup_body["is_active"] is True


def test_unknown_and_invalid_client_requests(client: TestClient) -> None:
    """Unknown client returns 404; invalid client_id or extra fields return 422."""
    assert client.get("/api/v1/clients/unknown-client").status_code == 404
    assert client.post("/api/v1/clients/unknown-client/deactivate").status_code == 404

    for bad_body in (
        {"client_id": "   "},
        {"client_id": "bad/slash"},
        {"client_id": "valid-1", "name": "   "},
        {"client_id": "valid-1", "unexpected": True},
    ):
        resp = client.post("/api/v1/clients/register", json=bad_body)
        assert resp.status_code == 422
        assert resp.json()["error_code"] == "VALIDATION_ERROR"


def test_deactivated_client_blocked_from_sync_while_preserving_history(client: TestClient) -> None:
    """Deactivating a client blocks pull/ack/push with 403 and preserves all history."""
    client.post("/api/v1/clients/register", json={"client_id": "temp-client"})
    client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "temp-client",
            "operations": [
                {
                    "operation_id": "op-hist-1",
                    "operation_type": "CREATE",
                    "record_id": "hist-rec",
                    "entity_type": "note",
                    "payload": {"text": "Keep forever"},
                }
            ],
        },
    )

    deact = client.post("/api/v1/clients/temp-client/deactivate")
    assert deact.status_code == 200
    assert deact.json()["is_active"] is False
    assert deact.json()["deactivated_at"] is not None

    # Repeated deactivation is idempotent
    deact_again = client.post("/api/v1/clients/temp-client/deactivate")
    assert deact_again.status_code == 200
    assert deact_again.json()["is_active"] is False

    # Re-registering an inactive client does NOT silently reactivate it
    rereg = client.post("/api/v1/clients/register", json={"client_id": "temp-client"})
    assert rereg.status_code == 200
    assert rereg.json()["is_active"] is False

    # Inactive client is blocked from pull, ack, and push with 403 CLIENT_INACTIVE
    r_pull = client.get("/api/v1/sync/pull", params={"client_id": "temp-client"})
    assert r_pull.status_code == 403
    assert r_pull.json()["error_code"] == "CLIENT_INACTIVE"

    r_ack = client.post("/api/v1/sync/ack", json={"client_id": "temp-client", "ack_seq": 0})
    assert r_ack.status_code == 403
    assert r_ack.json()["error_code"] == "CLIENT_INACTIVE"

    r_push = client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "temp-client",
            "operations": [
                {
                    "operation_id": "op-blocked",
                    "operation_type": "CREATE",
                    "entity_type": "note",
                    "payload": {"text": "blocked"},
                }
            ],
        },
    )
    assert r_push.status_code == 403
    assert r_push.json()["error_code"] == "CLIENT_INACTIVE"

    # Historical record and audit events remain intact
    db: DatabaseManager = client.app.state.db
    session = db.session_factory()
    try:
        assert session.get(Record, "hist-rec") is not None
        deact_audits = list(
            session.execute(
                select(AuditEvent).where(
                    AuditEvent.client_id == "temp-client",
                    AuditEvent.event_type == "CLIENT_DEACTIVATED",
                )
            ).scalars()
        )
        assert len(deact_audits) == 1
    finally:
        session.close()


def test_sqlite_additive_migration_upgrades_legacy_sync_clients_table(tmp_path: Path) -> None:
    """init_db() safely adds is_active and deactivated_at to pre-Phase-4 SQLite files."""
    legacy_db = tmp_path / "legacy_phase3.db"
    conn = sqlite3.connect(legacy_db)
    try:
        conn.execute(
            """
            CREATE TABLE sync_clients (
                client_id VARCHAR(128) NOT NULL PRIMARY KEY,
                name VARCHAR(255),
                last_synced_seq INTEGER DEFAULT '0' NOT NULL,
                last_offered_seq INTEGER DEFAULT '0' NOT NULL,
                last_synced_at DATETIME,
                metadata_json JSON,
                created_at DATETIME NOT NULL,
                updated_at DATETIME NOT NULL
            )
            """
        )
        conn.execute(
            """
            INSERT INTO sync_clients
            (client_id, name, last_synced_seq, last_offered_seq, created_at, updated_at)
            VALUES ('legacy-1', 'Legacy Client', 2, 3, '2026-12-09 00:00:00', '2026-12-09 00:00:00')
            """
        )
        conn.commit()
    finally:
        conn.close()

    manager = DatabaseManager(f"sqlite:///{legacy_db.as_posix()}")
    manager.init_db()
    try:
        # Explicitly verify columns and index via SQLite PRAGMA introspection
        verify_conn = sqlite3.connect(legacy_db)
        try:
            columns = [
                row[1] for row in verify_conn.execute("PRAGMA table_info(sync_clients)").fetchall()
            ]
            indexes = [
                row[1] for row in verify_conn.execute("PRAGMA index_list(sync_clients)").fetchall()
            ]
        finally:
            verify_conn.close()

        assert "is_active" in columns
        assert "deactivated_at" in columns
        assert "ix_sync_clients_is_active" in indexes

        session = manager.session_factory()
        try:
            from syncguard.db.models import SyncClient

            migrated = session.get(SyncClient, "legacy-1")
            assert migrated is not None
            assert migrated.is_active is True
            assert migrated.deactivated_at is None
            assert migrated.last_synced_seq == 2
            assert migrated.last_offered_seq == 3
        finally:
            session.close()
    finally:
        manager.dispose()
