"""Integration tests for conflict detection, post-409 persistence, rollback, and validation."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError, OperationalError

from syncguard.db.models import AuditEvent, ChangeLog, Conflict, Record, RecordVersion
from syncguard.db.session import DatabaseManager


def _get_db(client: TestClient) -> DatabaseManager:
    return client.app.state.db


def test_stale_update_rejected_and_conflict_persisted_after_409(client: TestClient) -> None:
    """Stale PUT returns HTTP 409, preserves server data, and commits conflict + audit."""
    client.post(
        "/api/v1/records",
        json={
            "id": "rec-stale",
            "entity_type": "task",
            "client_id": "client-a",
            "payload": {"title": "Initial", "priority": "low"},
        },
    )
    client.put(
        "/api/v1/records/rec-stale",
        json={
            "client_id": "client-a",
            "base_version": 1,
            "payload": {"title": "Updated By A", "priority": "high"},
        },
    )

    # Client B submits stale update based on version 1
    stale_resp = client.put(
        "/api/v1/records/rec-stale",
        headers={"X-Correlation-ID": "corr-stale-update"},
        json={
            "client_id": "client-b",
            "base_version": 1,
            "payload": {"title": "Stale Edit By B", "priority": "high"},
        },
    )
    assert stale_resp.status_code == 409
    err = stale_resp.json()
    assert err["error_code"] == "STALE_UPDATE"
    assert err["correlation_id"] == "corr-stale-update"
    assert err["details"]["conflict_type"] == "STALE_UPDATE"
    assert err["details"]["base_version"] == 1
    assert err["details"]["server_version"] == 2
    assert err["details"]["server_payload"] == {"title": "Updated By A", "priority": "high"}
    assert err["details"]["incoming_payload"] == {"title": "Stale Edit By B", "priority": "high"}
    assert err["details"]["conflicting_fields"] == ["title"]
    conflict_id = err["details"]["conflict_id"]

    # Confirm authoritative record was NOT silently overwritten and conflict committed durably
    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "rec-stale")
        assert record is not None
        assert record.version == 2
        assert record.payload_json == {"title": "Updated By A", "priority": "high"}

        # Change log still only has CREATE and v2 UPDATE (rejected conflict did not emit delta)
        changes = list(
            session.execute(select(ChangeLog).where(ChangeLog.record_id == "rec-stale")).scalars()
        )
        assert len(changes) == 2

        conflict = session.get(Conflict, conflict_id)
        assert conflict is not None
        assert conflict.conflict_type == "STALE_UPDATE"
        assert conflict.status == "OPEN"
        assert conflict.client_id == "client-b"
        assert conflict.base_version == 1
        assert conflict.server_version == 2
        assert conflict.base_payload_json == {"title": "Initial", "priority": "low"}
        assert conflict.server_payload_json == {"title": "Updated By A", "priority": "high"}
        assert conflict.client_payload_json == {"title": "Stale Edit By B", "priority": "high"}
        assert conflict.conflicting_fields_json == ["title"]

        conflict_audits = list(
            session.execute(
                select(AuditEvent).where(AuditEvent.conflict_id == conflict_id)
            ).scalars()
        )
        assert len(conflict_audits) == 1
        assert conflict_audits[0].event_type == "CONFLICT_DETECTED"
        assert conflict_audits[0].outcome == "REJECTED"
        assert conflict_audits[0].correlation_id == "corr-stale-update"
    finally:
        session.close()


def test_duplicate_record_creation_persists_create_collision(client: TestClient) -> None:
    """Duplicate POST with existing ID returns 409 and commits CREATE_COLLISION conflict."""
    r1 = client.post(
        "/api/v1/records",
        json={
            "id": "dup-1",
            "entity_type": "item",
            "client_id": "client-a",
            "payload": {"sku": "A1"},
        },
    )
    assert r1.status_code == 201

    r2 = client.post(
        "/api/v1/records",
        json={
            "id": "dup-1",
            "entity_type": "item",
            "client_id": "client-b",
            "payload": {"sku": "B2"},
        },
    )
    assert r2.status_code == 409
    body = r2.json()
    assert body["error_code"] == "DUPLICATE_RECORD_ID"
    assert body["details"]["conflict_type"] == "CREATE_COLLISION"
    conflict_id = body["details"]["conflict_id"]

    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "dup-1")
        assert record is not None
        assert record.version == 1
        assert record.payload_json == {"sku": "A1"}

        conflict = session.get(Conflict, conflict_id)
        assert conflict is not None
        assert conflict.conflict_type == "CREATE_COLLISION"
        assert conflict.base_version == 0
        assert conflict.server_version == 1
        assert conflict.server_payload_json == {"sku": "A1"}
        assert conflict.client_payload_json == {"sku": "B2"}
    finally:
        session.close()


def test_updates_against_deleted_record_rejected_and_never_resurrect(client: TestClient) -> None:
    """Both stale and current-version updates against a tombstone return 409 UPDATE_ON_DELETED."""
    client.post(
        "/api/v1/records",
        json={
            "id": "del-target",
            "entity_type": "task",
            "client_id": "client-a",
            "payload": {"title": "Will Delete"},
        },
    )
    client.request(
        "DELETE",
        "/api/v1/records/del-target",
        json={"client_id": "client-a", "base_version": 1},
    )

    # Stale update (base_version=1) on tombstoned v2
    stale_upd = client.put(
        "/api/v1/records/del-target",
        json={
            "client_id": "client-b",
            "base_version": 1,
            "payload": {"title": "Attempt Resurrect Stale"},
        },
    )
    assert stale_upd.status_code == 409
    assert stale_upd.json()["error_code"] == "UPDATE_ON_DELETED"
    assert stale_upd.json()["details"]["server_is_deleted"] is True

    # Current-version update (base_version=2) on tombstoned v2
    same_ver_upd = client.put(
        "/api/v1/records/del-target",
        json={
            "client_id": "client-b",
            "base_version": 2,
            "payload": {"title": "Attempt Resurrect Current"},
        },
    )
    assert same_ver_upd.status_code == 409
    assert same_ver_upd.json()["error_code"] == "UPDATE_ON_DELETED"

    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "del-target")
        assert record is not None
        assert record.is_deleted is True
        assert record.version == 2
        assert record.payload_json == {"title": "Will Delete"}

        conflicts = list(
            session.execute(select(Conflict).where(Conflict.record_id == "del-target")).scalars()
        )
        assert len(conflicts) == 2
        assert all(c.conflict_type == "UPDATE_ON_DELETED" for c in conflicts)
    finally:
        session.close()


def test_stale_delete_on_updated_and_concurrent_delete_detected(client: TestClient) -> None:
    """Stale DELETE detects DELETE_ON_UPDATED and CONCURRENT_DELETE and commits conflicts."""
    client.post(
        "/api/v1/records",
        json={
            "id": "del-race",
            "entity_type": "task",
            "client_id": "client-a",
            "payload": {"title": "v1"},
        },
    )
    client.put(
        "/api/v1/records/del-race",
        json={
            "client_id": "client-a",
            "base_version": 1,
            "payload": {"title": "v2"},
        },
    )

    # Stale delete based on v1 while server is active at v2
    stale_del = client.request(
        "DELETE",
        "/api/v1/records/del-race",
        json={"client_id": "client-b", "base_version": 1},
    )
    assert stale_del.status_code == 409
    assert stale_del.json()["error_code"] == "DELETE_ON_UPDATED"
    assert stale_del.json()["details"]["conflict_type"] == "DELETE_ON_UPDATED"

    # Now legitimately delete at v2 -> becomes tombstone v3
    ok_del = client.request(
        "DELETE",
        "/api/v1/records/del-race",
        json={"client_id": "client-a", "base_version": 2},
    )
    assert ok_del.status_code == 200
    assert ok_del.json()["version"] == 3
    assert ok_del.json()["is_deleted"] is True

    # Stale delete based on v1 against already-deleted v3 -> CONCURRENT_DELETE
    concurrent_del = client.request(
        "DELETE",
        "/api/v1/records/del-race",
        json={"client_id": "client-c", "base_version": 1},
    )
    assert concurrent_del.status_code == 409
    assert concurrent_del.json()["error_code"] == "CONCURRENT_DELETE"
    assert concurrent_del.json()["details"]["conflict_type"] == "CONCURRENT_DELETE"

    db = _get_db(client)
    session = db.session_factory()
    try:
        conflicts = list(
            session.execute(
                select(Conflict)
                .where(Conflict.record_id == "del-race")
                .order_by(Conflict.created_at.asc())
            ).scalars()
        )
        assert [c.conflict_type for c in conflicts] == ["DELETE_ON_UPDATED", "CONCURRENT_DELETE"]
    finally:
        session.close()


def test_failed_transaction_does_not_partially_mutate_database(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """A failure mid-transaction rolls back record, snapshot, and change_log atomically."""
    client.post(
        "/api/v1/records",
        json={
            "id": "atomic-1",
            "entity_type": "task",
            "client_id": "client-a",
            "payload": {"title": "Before Failure"},
        },
    )

    sync_engine = client.app.state.sync_engine

    def _boom(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("simulated audit write crash")

    monkeypatch.setattr(sync_engine._audit_repo, "append", _boom)

    # Use a client configured not to re-raise server exceptions so we inspect the 500 JSON
    # without re-running app lifespan shutdown prematurely.
    safe_client = TestClient(client.app, raise_server_exceptions=False)
    resp = safe_client.put(
        "/api/v1/records/atomic-1",
        json={
            "client_id": "client-a",
            "base_version": 1,
            "payload": {"title": "Should Roll Back"},
        },
    )
    assert resp.status_code == 500
    err = resp.json()
    assert err["error_code"] == "INTERNAL_SERVER_ERROR"
    assert "simulated audit write crash" not in err["message"]

    # Confirm zero partial mutations leaked into records, record_versions, or change_log
    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "atomic-1")
        assert record is not None
        assert record.version == 1
        assert record.payload_json == {"title": "Before Failure"}
        assert record.last_sync_seq == 1

        versions = list(
            session.execute(
                select(RecordVersion).where(RecordVersion.record_id == "atomic-1")
            ).scalars()
        )
        assert len(versions) == 1

        changes = list(
            session.execute(select(ChangeLog).where(ChangeLog.record_id == "atomic-1")).scalars()
        )
        assert len(changes) == 1
    finally:
        session.close()


def test_invalid_requests_and_database_error_handling(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify structured validation, future base_version, payload size, and DB error responses."""
    # Missing client_id
    r_missing_client = client.post(
        "/api/v1/records",
        json={"entity_type": "task", "payload": {"a": 1}},
    )
    assert r_missing_client.status_code == 422
    assert r_missing_client.json()["error_code"] == "VALIDATION_ERROR"

    # Blank client_id (exercises Pydantic ValueError JSON encoding)
    r_blank_client = client.post(
        "/api/v1/records",
        json={"entity_type": "task", "client_id": "   ", "payload": {"a": 1}},
    )
    assert r_blank_client.status_code == 422
    assert r_blank_client.json()["error_code"] == "VALIDATION_ERROR"

    # Non-dict payload
    r_bad_payload = client.post(
        "/api/v1/records",
        json={"entity_type": "task", "client_id": "c1", "payload": ["not", "an", "object"]},
    )
    assert r_bad_payload.status_code == 422

    # Oversized payload (> default 64KB)
    r_huge = client.post(
        "/api/v1/records",
        json={"entity_type": "task", "client_id": "c1", "payload": {"blob": "x" * 70000}},
    )
    assert r_huge.status_code == 422
    assert r_huge.json()["error_code"] == "INVALID_PAYLOAD"

    # Create a baseline record for update/delete validation checks
    client.post(
        "/api/v1/records",
        json={"id": "val-1", "entity_type": "task", "client_id": "c1", "payload": {"k": "v"}},
    )

    # Missing base_version on PUT
    assert (
        client.put(
            "/api/v1/records/val-1", json={"client_id": "c1", "payload": {"k": "v2"}}
        ).status_code
        == 422
    )

    # Zero, negative, and boolean base_version on PUT
    for bad_ver in (0, -3, True):
        resp = client.put(
            "/api/v1/records/val-1",
            json={"client_id": "c1", "base_version": bad_ver, "payload": {"k": "v2"}},
        )
        assert resp.status_code == 422

    # Future base_version on PUT and DELETE -> 400 INVALID_BASE_VERSION
    r_future_put = client.put(
        "/api/v1/records/val-1",
        json={"client_id": "c1", "base_version": 99, "payload": {"k": "v2"}},
    )
    assert r_future_put.status_code == 400
    assert r_future_put.json()["error_code"] == "INVALID_BASE_VERSION"

    r_future_del = client.request(
        "DELETE",
        "/api/v1/records/val-1",
        json={"client_id": "c1", "base_version": 5},
    )
    assert r_future_del.status_code == 400
    assert r_future_del.json()["error_code"] == "INVALID_BASE_VERSION"

    # Nonexistent record on PUT and DELETE -> 404
    assert (
        client.put(
            "/api/v1/records/nope",
            json={"client_id": "c1", "base_version": 1, "payload": {}},
        ).status_code
        == 404
    )
    assert (
        client.request(
            "DELETE",
            "/api/v1/records/nope",
            json={"client_id": "c1", "base_version": 1},
        ).status_code
        == 404
    )

    # Missing DELETE parameters and conflicting body/query params -> 422
    assert client.delete("/api/v1/records/val-1").status_code == 422
    assert (
        client.request(
            "DELETE",
            "/api/v1/records/val-1",
            params={"client_id": "other-client"},
            json={"client_id": "c1", "base_version": 1},
        ).status_code
        == 422
    )

    # Simulated DB OperationalError (lock failure) -> 503 without stack trace leak
    sync_engine = client.app.state.sync_engine

    def _raise_op_error(*_args: object, **_kwargs: object) -> None:
        raise OperationalError("UPDATE records", {}, Exception("database is locked"))

    monkeypatch.setattr(sync_engine._record_repo, "get_by_id", _raise_op_error)
    r_locked = client.put(
        "/api/v1/records/val-1",
        json={"client_id": "c1", "base_version": 1, "payload": {"k": "v2"}},
    )
    assert r_locked.status_code == 503
    assert r_locked.json()["error_code"] == "CONCURRENT_WRITE_FAILURE"
    assert "database is locked" not in r_locked.json()["message"]

    # Simulated DB IntegrityError -> 409 without raw SQL leak
    def _raise_integrity_error(*_args: object, **_kwargs: object) -> None:
        raise IntegrityError("INSERT INTO records", {}, Exception("UNIQUE constraint failed"))

    monkeypatch.setattr(sync_engine._record_repo, "get_by_id", _raise_integrity_error)
    r_integrity = client.put(
        "/api/v1/records/val-1",
        json={"client_id": "c1", "base_version": 1, "payload": {"k": "v2"}},
    )
    assert r_integrity.status_code == 409
    assert r_integrity.json()["error_code"] == "DATABASE_INTEGRITY_ERROR"
    assert "UNIQUE constraint" not in r_integrity.json()["message"]


def test_simultaneous_updates_serialize_safely_with_single_winner(client: TestClient) -> None:
    """Concurrent updates on v1 yield exactly 1 winner (v2) and N-1 persisted 409 conflicts."""
    client.post(
        "/api/v1/records",
        json={
            "id": "race-1",
            "entity_type": "task",
            "client_id": "seed",
            "payload": {"owner": "none"},
        },
    )

    worker_count = 6
    barrier = Barrier(worker_count)

    def _submit_update(idx: int) -> int:
        thread_client = TestClient(client.app)
        barrier.wait()
        resp = thread_client.put(
            "/api/v1/records/race-1",
            json={
                "client_id": f"worker-{idx}",
                "base_version": 1,
                "payload": {"owner": f"worker-{idx}"},
            },
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        statuses = list(pool.map(_submit_update, range(worker_count)))

    assert statuses.count(200) == 1
    assert statuses.count(409) == worker_count - 1

    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "race-1")
        assert record is not None
        assert record.version == 2

        conflicts = list(
            session.execute(select(Conflict).where(Conflict.record_id == "race-1")).scalars()
        )
        assert len(conflicts) == worker_count - 1
    finally:
        session.close()
