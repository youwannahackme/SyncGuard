"""Integration and concurrency tests for Phase 3 conflict resolution strategies."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier
from typing import Any

from fastapi.testclient import TestClient
from sqlalchemy import select

from syncguard.db.models import AuditEvent, ChangeLog, Conflict, Record, RecordVersion
from syncguard.db.session import DatabaseManager


def _get_db(client: TestClient) -> DatabaseManager:
    return client.app.state.db


def _create_stale_update_conflict(
    client: TestClient,
    *,
    record_id: str,
    base_payload: dict[str, Any],
    server_payload: dict[str, Any],
    client_payload: dict[str, Any],
) -> str:
    """Helper: create v1, advance server to v2, submit stale v1 update -> return conflict_id."""
    r1 = client.post(
        "/api/v1/records",
        json={
            "id": record_id,
            "entity_type": "task",
            "client_id": "client-a",
            "payload": base_payload,
        },
    )
    assert r1.status_code == 201

    r2 = client.put(
        f"/api/v1/records/{record_id}",
        json={
            "client_id": "client-a",
            "base_version": 1,
            "payload": server_payload,
        },
    )
    assert r2.status_code == 200

    stale = client.put(
        f"/api/v1/records/{record_id}",
        json={
            "client_id": "client-b",
            "base_version": 1,
            "payload": client_payload,
        },
    )
    assert stale.status_code == 409
    return str(stale.json()["details"]["conflict_id"])


# ---------------------------------------------------------------------------
# LATEST_WRITE_WINS tests
# ---------------------------------------------------------------------------


def test_lww_resolves_stale_update_and_preserves_evidence_and_audit(client: TestClient) -> None:
    """LATEST_WRITE_WINS applies full incoming payload, bumps v2->v3, snapshots, and audits."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="lww-1",
        base_payload={"title": "Base", "status": "draft", "owner": "alice"},
        server_payload={"title": "Server Title", "status": "review", "owner": "alice"},
        client_payload={"title": "Client Full Payload", "status": "draft", "owner": "bob"},
    )

    resp = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        headers={"X-Correlation-ID": "corr-lww-1"},
        json={
            "strategy": "LATEST_WRITE_WINS",
            "resolved_by": "client-b",
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["conflict_id"] == conflict_id
    assert body["record_id"] == "lww-1"
    assert body["strategy"] == "LATEST_WRITE_WINS"
    assert body["status"] == "RESOLVED"
    assert body["previous_server_version"] == 2
    assert body["new_version"] == 3
    assert body["sync_seq"] == 3
    assert body["merged_payload"] == {
        "title": "Client Full Payload",
        "status": "draft",
        "owner": "bob",
    }
    assert body["conflicting_fields"] == []
    assert body["resolved_by"] == "client-b"
    assert body["resolved_at"] is not None

    # Verify DB state directly: record v3, 3 immutable snapshots, 3 change_log rows,
    # preserved original conflict payloads, and CONFLICT_RESOLVED audit event.
    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "lww-1")
        assert record is not None
        assert record.version == 3
        assert record.last_sync_seq == 3
        assert record.payload_json == {
            "title": "Client Full Payload",
            "status": "draft",
            "owner": "bob",
        }

        versions = list(
            session.execute(
                select(RecordVersion)
                .where(RecordVersion.record_id == "lww-1")
                .order_by(RecordVersion.version.asc())
            ).scalars()
        )
        assert [v.version for v in versions] == [1, 2, 3]
        assert versions[0].payload_json["title"] == "Base"
        assert versions[1].payload_json["title"] == "Server Title"
        assert versions[2].payload_json["title"] == "Client Full Payload"

        changes = list(
            session.execute(
                select(ChangeLog)
                .where(ChangeLog.record_id == "lww-1")
                .order_by(ChangeLog.sync_seq.asc())
            ).scalars()
        )
        assert [(c.version, c.operation_type) for c in changes] == [
            (1, "CREATE"),
            (2, "UPDATE"),
            (3, "UPDATE"),
        ]
        assert changes[0].sync_seq < changes[1].sync_seq < changes[2].sync_seq

        conflict = session.get(Conflict, conflict_id)
        assert conflict is not None
        assert conflict.status == "RESOLVED"
        assert conflict.resolution_strategy == "LATEST_WRITE_WINS"
        assert conflict.resulting_version == 3
        # Original evidence preserved completely
        assert conflict.base_payload_json == {"title": "Base", "status": "draft", "owner": "alice"}
        assert conflict.server_payload_json == {
            "title": "Server Title",
            "status": "review",
            "owner": "alice",
        }
        assert conflict.client_payload_json == {
            "title": "Client Full Payload",
            "status": "draft",
            "owner": "bob",
        }
        assert conflict.resolved_payload_json == {
            "title": "Client Full Payload",
            "status": "draft",
            "owner": "bob",
        }

        audits = list(
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.conflict_id == conflict_id)
                .order_by(AuditEvent.id.asc())
            ).scalars()
        )
        assert [(a.event_type, a.outcome) for a in audits] == [
            ("CONFLICT_DETECTED", "REJECTED"),
            ("CONFLICT_RESOLVED", "RESOLVED"),
        ]
        assert audits[1].correlation_id == "corr-lww-1"
        assert audits[1].previous_version == 2
        assert audits[1].resulting_version == 3
        assert audits[1].details_json is not None
        assert audits[1].details_json["resolution_strategy"] == "LATEST_WRITE_WINS"
        assert audits[1].details_json["before_payload"]["title"] == "Server Title"
        assert audits[1].details_json["incoming_payload"]["title"] == "Client Full Payload"
    finally:
        session.close()


def test_lww_rejects_stale_conflict_when_server_version_moved_ahead(client: TestClient) -> None:
    """If the server record advances after conflict detection, resolution is rejected (409)."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="lww-stale-server",
        base_payload={"title": "v1"},
        server_payload={"title": "v2"},
        client_payload={"title": "stale-from-v1"},
    )

    # Server advances again to v3 before conflict resolution
    r3 = client.put(
        "/api/v1/records/lww-stale-server",
        json={"client_id": "client-a", "base_version": 2, "payload": {"title": "v3-newer"}},
    )
    assert r3.status_code == 200

    # Attempting to resolve old conflict recorded against server_version=2 must fail
    resolve_resp = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={"strategy": "LATEST_WRITE_WINS", "resolved_by": "client-b"},
    )
    assert resolve_resp.status_code == 409
    err = resolve_resp.json()
    assert err["error_code"] == "STALE_CONFLICT"
    assert err["details"]["conflict_server_version"] == 2
    assert err["details"]["current_server_version"] == 3

    # Record must remain intact at v3 and conflict stays OPEN
    current = client.get("/api/v1/records/lww-stale-server").json()
    assert current["version"] == 3
    assert current["payload"] == {"title": "v3-newer"}


def test_lww_rejects_repeated_resolution(client: TestClient) -> None:
    """Resolving an already-resolved conflict returns 409 CONFLICT_ALREADY_RESOLVED."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="lww-repeat",
        base_payload={"v": 1},
        server_payload={"v": 2},
        client_payload={"v": 99},
    )

    first = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={"strategy": "LATEST_WRITE_WINS", "resolved_by": "client-b"},
    )
    assert first.status_code == 200

    second = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={"strategy": "LATEST_WRITE_WINS", "resolved_by": "client-b"},
    )
    assert second.status_code == 409
    assert second.json()["error_code"] == "CONFLICT_ALREADY_RESOLVED"
    assert client.get("/api/v1/records/lww-repeat").json()["version"] == 3


# ---------------------------------------------------------------------------
# THREE_WAY_MERGE API & DB integration tests
# ---------------------------------------------------------------------------


def test_three_way_merge_combines_independent_nested_added_removed_and_identical_fields(
    client: TestClient,
) -> None:
    """THREE_WAY_MERGE merges disjoint, nested, added, removed, array, and identical edits."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="merge-clean",
        base_payload={
            "title": "Draft",
            "status": "open",
            "shared": "old",
            "drop_by_server": "bye-s",
            "drop_by_client": "bye-c",
            "tags": ["v1"],
            "meta": {"owner": "alice", "region": "us-east"},
        },
        server_payload={
            "title": "Draft",
            "status": "in_review",
            "shared": "same-new",
            "drop_by_client": "bye-c",
            "added_by_server": 42,
            "tags": ["v1"],
            "meta": {"owner": "alice", "region": "eu-west"},
        },
        client_payload={
            "title": "Final Spec",
            "status": "open",
            "shared": "same-new",
            "drop_by_server": "bye-s",
            "added_by_client": True,
            "tags": ["v1", "sync"],
            "meta": {"owner": "bob", "region": "us-east"},
        },
    )

    resp = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={"strategy": "THREE_WAY_MERGE", "resolved_by": "merger-svc"},
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["strategy"] == "THREE_WAY_MERGE"
    assert body["status"] == "RESOLVED"
    assert body["previous_server_version"] == 2
    assert body["new_version"] == 3
    assert body["conflicting_fields"] == []
    expected_merged = {
        "title": "Final Spec",
        "status": "in_review",
        "shared": "same-new",
        "added_by_server": 42,
        "added_by_client": True,
        "tags": ["v1", "sync"],
        "meta": {"owner": "bob", "region": "eu-west"},
    }
    assert body["merged_payload"] == expected_merged
    assert client.get("/api/v1/records/merge-clean").json()["payload"] == expected_merged


def test_three_way_merge_keeps_conflict_open_on_same_field_and_array_collisions(
    client: TestClient,
) -> None:
    """Genuine same-field and array conflicts stay OPEN (409) and allow later MANUAL resolution."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="merge-conflict",
        base_payload={"status": "draft", "tags": ["a"], "nested": {"x": 1, "y": 2}},
        server_payload={"status": "approved", "tags": ["a", "s"], "nested": {"x": 10, "y": 2}},
        client_payload={"status": "rejected", "tags": ["a", "c"], "nested": {"x": 20, "y": 3}},
    )

    resp = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={"strategy": "THREE_WAY_MERGE", "resolved_by": "merger-svc"},
    )
    assert resp.status_code == 409
    body = resp.json()
    assert body["conflict_id"] == conflict_id
    assert body["strategy"] == "THREE_WAY_MERGE"
    assert body["status"] == "OPEN"
    assert body["previous_server_version"] == 2
    assert body["new_version"] is None
    assert body["sync_seq"] is None
    assert body["merged_payload"] is None
    assert body["conflicting_fields"] == ["nested.x", "status", "tags"]
    assert body["field_conflicts"]["status"]["base"] == "draft"
    assert body["field_conflicts"]["status"]["server"] == "approved"
    assert body["field_conflicts"]["status"]["client"] == "rejected"
    assert body["field_conflicts"]["tags"]["server"] == ["a", "s"]
    assert body["field_conflicts"]["tags"]["client"] == ["a", "c"]
    assert body["field_conflicts"]["nested.x"]["server"] == 10
    assert body["field_conflicts"]["nested.x"]["client"] == 20

    # Verify DB: record untouched at v2, conflict still OPEN with original snapshots intact,
    # and CONFLICT_RESOLUTION_BLOCKED audit event committed.
    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "merge-conflict")
        assert record is not None
        assert record.version == 2
        assert record.payload_json["status"] == "approved"

        conflict = session.get(Conflict, conflict_id)
        assert conflict is not None
        assert conflict.status == "OPEN"
        assert conflict.conflicting_fields_json == ["nested.x", "status", "tags"]
        assert conflict.base_payload_json["status"] == "draft"
        assert conflict.server_payload_json["status"] == "approved"
        assert conflict.client_payload_json["status"] == "rejected"

        audits = list(
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.conflict_id == conflict_id)
                .order_by(AuditEvent.id.asc())
            ).scalars()
        )
        assert [(a.event_type, a.outcome) for a in audits] == [
            ("CONFLICT_DETECTED", "REJECTED"),
            ("CONFLICT_RESOLUTION_BLOCKED", "UNRESOLVED"),
        ]
    finally:
        session.close()

    # Follow up with explicit MANUAL resolution on the still-OPEN conflict
    manual = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={
            "strategy": "MANUAL",
            "resolved_by": "operator-1",
            "merged_payload": {
                "status": "approved",
                "tags": ["a", "s", "c"],
                "nested": {"x": 15, "y": 3},
            },
            "resolution_notes": "Combined tags and chose reviewed nested.x value.",
        },
    )
    assert manual.status_code == 200
    manual_body = manual.json()
    assert manual_body["status"] == "RESOLVED"
    assert manual_body["strategy"] == "MANUAL"
    assert manual_body["new_version"] == 3
    assert manual_body["merged_payload"]["tags"] == ["a", "s", "c"]


# ---------------------------------------------------------------------------
# MANUAL resolution & safety guardrail tests
# ---------------------------------------------------------------------------


def test_manual_resolution_preserves_conflict_history_and_validates_errors(
    client: TestClient,
) -> None:
    """Manual resolution validates payloads, rejects invalid/missing IDs, and keeps history."""
    # Nonexistent conflict ID -> 404
    missing = client.post(
        "/api/v1/conflicts/does-not-exist/resolve",
        json={"strategy": "MANUAL", "resolved_by": "op-1", "merged_payload": {"a": 1}},
    )
    assert missing.status_code == 404
    assert missing.json()["error_code"] == "CONFLICT_NOT_FOUND"

    conflict_id = _create_stale_update_conflict(
        client,
        record_id="manual-1",
        base_payload={"a": 1, "b": 1},
        server_payload={"a": 2, "b": 1},
        client_payload={"a": 3, "b": 1},
    )

    # Missing merged_payload with MANUAL -> 422
    assert (
        client.post(
            f"/api/v1/conflicts/{conflict_id}/resolve",
            json={"strategy": "MANUAL", "resolved_by": "op-1"},
        ).status_code
        == 422
    )

    # Supplying merged_payload with LATEST_WRITE_WINS -> 422
    assert (
        client.post(
            f"/api/v1/conflicts/{conflict_id}/resolve",
            json={
                "strategy": "LATEST_WRITE_WINS",
                "resolved_by": "op-1",
                "merged_payload": {"a": 4},
            },
        ).status_code
        == 422
    )

    # Oversized manual payload -> 422 INVALID_PAYLOAD
    oversized = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={
            "strategy": "MANUAL",
            "resolved_by": "op-1",
            "merged_payload": {"blob": "x" * 70000},
        },
    )
    assert oversized.status_code == 422
    assert oversized.json()["error_code"] == "INVALID_PAYLOAD"

    # Valid MANUAL resolution -> 200 RESOLVED
    ok = client.post(
        f"/api/v1/conflicts/{conflict_id}/resolve",
        json={
            "strategy": "MANUAL",
            "resolved_by": "op-1",
            "merged_payload": {"a": 23, "b": 1},
        },
    )
    assert ok.status_code == 200
    assert ok.json()["status"] == "RESOLVED"
    assert ok.json()["new_version"] == 3

    # Verify full conflict history remains intact in DB
    db = _get_db(client)
    session = db.session_factory()
    try:
        conflict = session.get(Conflict, conflict_id)
        assert conflict is not None
        assert conflict.status == "RESOLVED"
        assert conflict.base_payload_json == {"a": 1, "b": 1}
        assert conflict.server_payload_json == {"a": 2, "b": 1}
        assert conflict.client_payload_json == {"a": 3, "b": 1}
        assert conflict.resolved_payload_json == {"a": 23, "b": 1}
        assert conflict.resolved_by == "op-1"
        assert conflict.resolved_at is not None

        audits = list(
            session.execute(
                select(AuditEvent)
                .where(AuditEvent.conflict_id == conflict_id)
                .order_by(AuditEvent.id.asc())
            ).scalars()
        )
        assert [(a.event_type, a.outcome) for a in audits] == [
            ("CONFLICT_DETECTED", "REJECTED"),
            ("CONFLICT_MANUALLY_RESOLVED", "MANUALLY_RESOLVED"),
        ]
    finally:
        session.close()


def test_cannot_resolve_conflict_on_deleted_record_or_unsupported_conflict_type(
    client: TestClient,
) -> None:
    """Deleted tombstone records cannot be resurrected; non-stale conflicts reject LWW/3WM."""
    # 1. Conflict against a record that is subsequently deleted -> 409 RECORD_DELETED
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="del-guard",
        base_payload={"title": "v1"},
        server_payload={"title": "v2"},
        client_payload={"title": "client-v1"},
    )
    del_resp = client.request(
        "DELETE",
        "/api/v1/records/del-guard",
        json={"client_id": "client-a", "base_version": 2},
    )
    assert del_resp.status_code == 200

    for payload in (
        {"strategy": "LATEST_WRITE_WINS", "resolved_by": "op-1"},
        {"strategy": "THREE_WAY_MERGE", "resolved_by": "op-1"},
        {"strategy": "MANUAL", "resolved_by": "op-1", "merged_payload": {"title": "resurrect"}},
    ):
        resp = client.post(f"/api/v1/conflicts/{conflict_id}/resolve", json=payload)
        assert resp.status_code == 409
        assert resp.json()["error_code"] == "RECORD_DELETED"

    # Record must remain deleted at version 3
    tombstone = client.get("/api/v1/records/del-guard", params={"include_deleted": "true"}).json()
    assert tombstone["is_deleted"] is True
    assert tombstone["version"] == 3

    # 2. CREATE_COLLISION rejects LWW and THREE_WAY_MERGE cleanly
    client.post(
        "/api/v1/records",
        json={"id": "dup-col", "entity_type": "task", "client_id": "c1", "payload": {"k": 1}},
    )
    dup = client.post(
        "/api/v1/records",
        json={"id": "dup-col", "entity_type": "task", "client_id": "c2", "payload": {"k": 2}},
    )
    assert dup.status_code == 409
    dup_conflict_id = dup.json()["details"]["conflict_id"]

    for strategy in ("LATEST_WRITE_WINS", "THREE_WAY_MERGE"):
        r = client.post(
            f"/api/v1/conflicts/{dup_conflict_id}/resolve",
            json={"strategy": strategy, "resolved_by": "op-1"},
        )
        assert r.status_code == 409
        assert r.json()["error_code"] == "UNSUPPORTED_CONFLICT_STRATEGY"


# ---------------------------------------------------------------------------
# Concurrency test: simultaneous resolution attempts
# ---------------------------------------------------------------------------


def test_simultaneous_conflict_resolutions_allow_only_one_winner(client: TestClient) -> None:
    """Concurrent POST /conflicts/{id}/resolve calls yield exactly 1 success and N-1 409s."""
    conflict_id = _create_stale_update_conflict(
        client,
        record_id="race-resolve",
        base_payload={"title": "Base", "status": "draft"},
        server_payload={"title": "Base", "status": "review"},
        client_payload={"title": "Updated", "status": "draft"},
    )

    worker_count = 6
    barrier = Barrier(worker_count)

    def _resolve(idx: int) -> tuple[int, str | None]:
        thread_client = TestClient(client.app)
        barrier.wait()
        resp = thread_client.post(
            f"/api/v1/conflicts/{conflict_id}/resolve",
            json={
                "strategy": "THREE_WAY_MERGE",
                "resolved_by": f"resolver-{idx}",
            },
        )
        data = resp.json()
        return resp.status_code, data.get("error_code")

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        results = list(pool.map(_resolve, range(worker_count)))

    statuses = [status_code for status_code, _ in results]
    error_codes = [code for status_code, code in results if status_code != 200]

    assert statuses.count(200) == 1
    assert statuses.count(409) == worker_count - 1
    assert all(code == "CONFLICT_ALREADY_RESOLVED" for code in error_codes)

    db = _get_db(client)
    session = db.session_factory()
    try:
        record = session.get(Record, "race-resolve")
        assert record is not None
        assert record.version == 3
        assert record.payload_json == {"title": "Updated", "status": "review"}

        versions = list(
            session.execute(
                select(RecordVersion).where(RecordVersion.record_id == "race-resolve")
            ).scalars()
        )
        assert len(versions) == 3

        resolved_audits = list(
            session.execute(
                select(AuditEvent).where(
                    AuditEvent.conflict_id == conflict_id,
                    AuditEvent.event_type == "CONFLICT_RESOLVED",
                )
            ).scalars()
        )
        assert len(resolved_audits) == 1
    finally:
        session.close()
