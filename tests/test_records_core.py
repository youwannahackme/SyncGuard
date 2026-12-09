"""Integration tests for Phase 2 core record operations, versions, tombstones, and audit logs."""

from __future__ import annotations

from fastapi.testclient import TestClient
from sqlalchemy import select

from syncguard.db.models import AuditEvent, ChangeLog, Record, RecordVersion
from syncguard.db.session import DatabaseManager


def _get_db(client: TestClient) -> DatabaseManager:
    return client.app.state.db


def test_create_record_with_client_id_and_generated_uuid(client: TestClient) -> None:
    """POST /api/v1/records creates version-1 records with optional ID or generated UUID."""
    resp_explicit = client.post(
        "/api/v1/records",
        headers={"X-Correlation-ID": "corr-create-1"},
        json={
            "id": "task-100",
            "entity_type": "task",
            "client_id": "client-alpha",
            "payload": {"title": "Build SyncGuard", "status": "open"},
        },
    )
    assert resp_explicit.status_code == 201
    body = resp_explicit.json()
    assert body["id"] == "task-100"
    assert body["entity_type"] == "task"
    assert body["payload"] == {"title": "Build SyncGuard", "status": "open"}
    assert body["version"] == 1
    assert body["is_deleted"] is False
    assert body["deleted_at"] is None
    assert body["deleted_by"] is None
    assert body["created_by"] == "client-alpha"
    assert body["updated_by"] == "client-alpha"
    assert body["last_sync_seq"] == 1
    assert body["created_at"]
    assert body["updated_at"]

    resp_auto = client.post(
        "/api/v1/records",
        json={
            "entity_type": "note",
            "client_id": "client-beta",
            "payload": {"body": "Auto UUID"},
        },
    )
    assert resp_auto.status_code == 201
    auto_body = resp_auto.json()
    assert len(auto_body["id"]) == 36
    assert auto_body["version"] == 1
    assert auto_body["last_sync_seq"] == 2

    # Verify DB rows directly in a fresh session
    db = _get_db(client)
    session = db.session_factory()
    try:
        snapshots = list(
            session.execute(
                select(RecordVersion).where(RecordVersion.record_id == "task-100")
            ).scalars()
        )
        assert len(snapshots) == 1
        assert snapshots[0].version == 1
        assert snapshots[0].operation_type == "CREATE"
        assert snapshots[0].sync_seq == 1
        assert snapshots[0].payload_json == {"title": "Build SyncGuard", "status": "open"}

        changes = list(
            session.execute(select(ChangeLog).order_by(ChangeLog.sync_seq.asc())).scalars()
        )
        assert [c.sync_seq for c in changes] == [1, 2]
        assert changes[0].operation_type == "CREATE"
        assert changes[0].record_id == "task-100"

        audits = list(
            session.execute(select(AuditEvent).where(AuditEvent.record_id == "task-100")).scalars()
        )
        assert len(audits) == 1
        assert audits[0].event_type == "RECORD_CREATED"
        assert audits[0].outcome == "APPLIED"
        assert audits[0].correlation_id == "corr-create-1"
        assert audits[0].resulting_version == 1
        assert audits[0].sync_seq == 1
    finally:
        session.close()


def test_get_single_record_active_nonexistent_and_deleted(client: TestClient) -> None:
    """GET /api/v1/records/{id} distinguishes active (200), missing (404), and tombstone (410)."""
    assert client.get("/api/v1/records/missing-id").status_code == 404

    client.post(
        "/api/v1/records",
        json={
            "id": "doc-1",
            "entity_type": "document",
            "client_id": "client-a",
            "payload": {"content": "hello"},
        },
    )
    get_resp = client.get("/api/v1/records/doc-1")
    assert get_resp.status_code == 200
    assert get_resp.json()["version"] == 1
    assert get_resp.json()["is_deleted"] is False

    # Soft-delete the record
    del_resp = client.request(
        "DELETE",
        "/api/v1/records/doc-1",
        json={"client_id": "client-a", "base_version": 1},
    )
    assert del_resp.status_code == 200

    # Default GET returns 410 Gone with tombstone metadata
    gone_resp = client.get("/api/v1/records/doc-1")
    assert gone_resp.status_code == 410
    gone_body = gone_resp.json()
    assert gone_body["error_code"] == "RECORD_DELETED"
    assert gone_body["details"]["version"] == 2
    assert gone_body["details"]["is_deleted"] is True

    # GET with include_deleted=true returns the full tombstone record
    tombstone_resp = client.get("/api/v1/records/doc-1", params={"include_deleted": "true"})
    assert tombstone_resp.status_code == 200
    tombstone = tombstone_resp.json()
    assert tombstone["id"] == "doc-1"
    assert tombstone["version"] == 2
    assert tombstone["is_deleted"] is True
    assert tombstone["deleted_by"] == "client-a"
    assert tombstone["deleted_at"] is not None


def test_list_records_filter_pagination_and_tombstone_toggle(client: TestClient) -> None:
    """GET /api/v1/records supports entity filtering, pagination, and tombstone toggling."""
    for idx in range(1, 4):
        client.post(
            "/api/v1/records",
            json={
                "id": f"task-{idx}",
                "entity_type": "task",
                "client_id": "client-a",
                "payload": {"order": idx},
            },
        )
    client.post(
        "/api/v1/records",
        json={
            "id": "user-1",
            "entity_type": "user",
            "client_id": "client-a",
            "payload": {"name": "Alice"},
        },
    )
    # Soft-delete task-2
    client.delete("/api/v1/records/task-2", params={"client_id": "client-a", "base_version": 1})

    # Default list excludes tombstones
    active_all = client.get("/api/v1/records").json()
    assert active_all["total"] == 3
    assert {item["id"] for item in active_all["items"]} == {"task-1", "task-3", "user-1"}
    assert active_all["has_more"] is False

    # Entity filter excludes tombstones by default
    active_tasks = client.get("/api/v1/records", params={"entity_type": "task"}).json()
    assert active_tasks["total"] == 2
    assert [item["id"] for item in active_tasks["items"]] == ["task-1", "task-3"]

    # Entity filter with include_deleted=true includes tombstone
    all_tasks = client.get(
        "/api/v1/records",
        params={"entity_type": "task", "include_deleted": "true"},
    ).json()
    assert all_tasks["total"] == 3
    deleted_flags = {item["id"]: item["is_deleted"] for item in all_tasks["items"]}
    assert deleted_flags == {"task-1": False, "task-2": True, "task-3": False}

    # Pagination
    page1 = client.get(
        "/api/v1/records",
        params={"include_deleted": "true", "limit": 2, "offset": 0},
    ).json()
    assert page1["total"] == 4
    assert len(page1["items"]) == 2
    assert page1["has_more"] is True

    page2 = client.get(
        "/api/v1/records",
        params={"include_deleted": "true", "limit": 2, "offset": 2},
    ).json()
    assert len(page2["items"]) == 2
    assert page2["has_more"] is False
    assert {i["id"] for i in page1["items"]}.isdisjoint({i["id"] for i in page2["items"]})


def test_update_lifecycle_immutable_snapshots_tombstone_and_audit_trail(
    client: TestClient,
) -> None:
    """Create (v1) -> Update (v2) -> Delete (v3) preserves snapshots, sequences, and audits."""
    # v1 CREATE
    r1 = client.post(
        "/api/v1/records",
        headers={"X-Correlation-ID": "corr-v1"},
        json={
            "id": "order-1",
            "entity_type": "order",
            "client_id": "client-1",
            "payload": {"status": "draft", "total": 100},
        },
    )
    assert r1.status_code == 201
    assert r1.json()["version"] == 1

    # v2 UPDATE
    r2 = client.put(
        "/api/v1/records/order-1",
        headers={"X-Correlation-ID": "corr-v2"},
        json={
            "client_id": "client-2",
            "base_version": 1,
            "payload": {"status": "confirmed", "total": 125},
        },
    )
    assert r2.status_code == 200
    body2 = r2.json()
    assert body2["version"] == 2
    assert body2["payload"] == {"status": "confirmed", "total": 125}
    assert body2["updated_by"] == "client-2"
    assert body2["last_sync_seq"] > r1.json()["last_sync_seq"]

    # v3 DELETE (tombstone)
    r3 = client.request(
        "DELETE",
        "/api/v1/records/order-1",
        headers={"X-Correlation-ID": "corr-v3"},
        json={"client_id": "client-3", "base_version": 2},
    )
    assert r3.status_code == 200
    body3 = r3.json()
    assert body3["version"] == 3
    assert body3["is_deleted"] is True
    assert body3["deleted_by"] == "client-3"
    assert body3["deleted_at"] is not None
    assert body3["last_sync_seq"] > body2["last_sync_seq"]

    # Re-deleting at current tombstone version returns 410 and does not bump version
    re_del = client.request(
        "DELETE",
        "/api/v1/records/order-1",
        json={"client_id": "client-3", "base_version": 3},
    )
    assert re_del.status_code == 410
    assert re_del.json()["error_code"] == "RECORD_ALREADY_DELETED"

    # Inspect database directly: physical record retained, 3 immutable snapshots,
    # 3 strictly ordered change_log rows, 3 audit events.
    db = _get_db(client)
    session = db.session_factory()
    try:
        db_record = session.get(Record, "order-1")
        assert db_record is not None
        assert db_record.version == 3
        assert db_record.is_deleted is True
        assert db_record.last_sync_seq == body3["last_sync_seq"]

        versions = list(
            session.execute(
                select(RecordVersion)
                .where(RecordVersion.record_id == "order-1")
                .order_by(RecordVersion.version.asc())
            ).scalars()
        )
        assert len(versions) == 3
        assert [(v.version, v.operation_type, v.is_deleted) for v in versions] == [
            (1, "CREATE", False),
            (2, "UPDATE", False),
            (3, "DELETE", True),
        ]
        # Verify v1 snapshot remained completely immutable after v2 and v3
        assert versions[0].payload_json == {"status": "draft", "total": 100}
        assert versions[1].payload_json == {"status": "confirmed", "total": 125}
        assert versions[2].payload_json == {"status": "confirmed", "total": 125}

        changes = list(
            session.execute(
                select(ChangeLog)
                .where(ChangeLog.record_id == "order-1")
                .order_by(ChangeLog.sync_seq.asc())
            ).scalars()
        )
        assert [c.operation_type for c in changes] == ["CREATE", "UPDATE", "DELETE"]
        assert changes[0].sync_seq < changes[1].sync_seq < changes[2].sync_seq
        assert [c.sync_seq for c in changes] == [v.sync_seq for v in versions]

        audits = list(
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.record_id == "order-1")
                .order_by(AuditEvent.id.asc())
            ).scalars()
        )
        assert [(a.event_type, a.outcome, a.resulting_version) for a in audits] == [
            ("RECORD_CREATED", "APPLIED", 1),
            ("RECORD_UPDATED", "APPLIED", 2),
            ("RECORD_DELETED", "APPLIED", 3),
        ]
        assert [a.correlation_id for a in audits] == ["corr-v1", "corr-v2", "corr-v3"]
        assert audits[1].details_json == {
            "before_payload": {"status": "draft", "total": 100},
            "after_payload": {"status": "confirmed", "total": 125},
        }
    finally:
        session.close()
