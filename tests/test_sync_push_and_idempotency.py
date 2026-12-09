"""Unit, integration, and concurrency tests for Phase 4D push and Phase 4E idempotency."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import select

from syncguard.db.models import AuditEvent, ChangeLog, Conflict, IdempotencyKey, Record
from syncguard.db.session import DatabaseManager
from syncguard.domain.hashing import compute_request_hash


def test_canonical_request_hash_is_key_order_invariant_and_type_strict() -> None:
    """compute_request_hash ignores dict key order but distinguishes values and types."""
    h1 = compute_request_hash({"a": 1, "b": {"x": True, "y": "ok"}})
    h2 = compute_request_hash({"b": {"y": "ok", "x": True}, "a": 1})
    h3 = compute_request_hash({"a": 1, "b": {"x": 1, "y": "ok"}})
    assert h1 == h2
    assert len(h1) == 64
    assert h1 != h3


def test_push_create_update_delete_and_mixed_success_batch(client: TestClient) -> None:
    """Batch push processes operations independently without corrupting valid siblings."""
    client.post("/api/v1/clients/register", json={"client_id": "push-client-1"})

    # Seed an existing record at v2 to test a stale update inside a mixed batch
    client.post(
        "/api/v1/records",
        json={"id": "existing-1", "entity_type": "task", "client_id": "seed", "payload": {"v": 1}},
    )
    client.put(
        "/api/v1/records/existing-1",
        json={"client_id": "seed", "base_version": 1, "payload": {"v": 2}},
    )

    resp = client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "push-client-1",
            "operations": [
                {
                    "operation_id": "op-1",
                    "operation_type": "CREATE",
                    "record_id": "batch-rec-1",
                    "entity_type": "task",
                    "payload": {"title": "Created in batch"},
                },
                {
                    "operation_id": "op-2-invalid",
                    "operation_type": "CREATE",
                    "record_id": "bad-no-entity",
                    "payload": {"title": "Missing entity_type"},
                },
                {
                    "operation_id": "op-3-stale",
                    "operation_type": "UPDATE",
                    "record_id": "existing-1",
                    "base_version": 1,
                    "payload": {"v": 999},
                },
                {
                    "operation_id": "op-4-update",
                    "operation_type": "UPDATE",
                    "record_id": "batch-rec-1",
                    "base_version": 1,
                    "payload": {"title": "Updated in same batch"},
                },
                {
                    "operation_id": "op-5-delete",
                    "operation_type": "DELETE",
                    "record_id": "batch-rec-1",
                    "base_version": 2,
                },
                {
                    "operation_id": "op-6-dup-create",
                    "operation_type": "CREATE",
                    "record_id": "existing-1",
                    "entity_type": "task",
                    "payload": {"v": 0},
                },
            ],
        },
    )
    assert resp.status_code == 200
    body = resp.json()
    assert body["batch_mode"] == "PARTIAL_PER_OPERATION"
    assert body["total_operations"] == 6
    assert body["applied_count"] == 3
    assert body["conflict_count"] == 2
    assert body["error_count"] == 1
    assert body["replayed_count"] == 0

    by_id = {item["operation_id"]: item for item in body["results"]}
    assert by_id["op-1"]["status"] == "APPLIED"
    assert by_id["op-1"]["version"] == 1
    assert by_id["op-2-invalid"]["status"] == "VALIDATION_ERROR"
    assert by_id["op-3-stale"]["status"] == "CONFLICT"
    assert by_id["op-3-stale"]["conflict_type"] == "STALE_UPDATE"
    assert by_id["op-3-stale"]["conflict_id"] is not None
    assert by_id["op-4-update"]["status"] == "APPLIED"
    assert by_id["op-4-update"]["version"] == 2
    assert by_id["op-5-delete"]["status"] == "APPLIED"
    assert by_id["op-5-delete"]["version"] == 3
    assert by_id["op-5-delete"]["is_deleted"] is True
    assert by_id["op-6-dup-create"]["status"] == "CONFLICT"
    assert by_id["op-6-dup-create"]["conflict_type"] == "CREATE_COLLISION"

    # Verify DB: batch-rec-1 is tombstoned at v3, conflicts persisted, invalid op left no key
    db: DatabaseManager = client.app.state.db
    session = db.session_factory()
    try:
        rec = session.get(Record, "batch-rec-1")
        assert rec is not None
        assert rec.version == 3
        assert rec.is_deleted is True

        conflicts = list(
            session.execute(select(Conflict).where(Conflict.record_id == "existing-1")).scalars()
        )
        assert len(conflicts) == 2

        bad_key = session.execute(
            select(IdempotencyKey).where(
                IdempotencyKey.client_id == "push-client-1",
                IdempotencyKey.idempotency_key == "op-2-invalid",
            )
        ).scalar_one_or_none()
        assert bad_key is None
    finally:
        session.close()


def test_push_rejects_unknown_client(client: TestClient) -> None:
    """POST /api/v1/sync/push rejects unregistered clients with 404 CLIENT_NOT_FOUND."""
    resp = client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "unregistered-pusher",
            "operations": [
                {
                    "operation_id": "op-1",
                    "operation_type": "CREATE",
                    "entity_type": "task",
                    "payload": {"a": 1},
                }
            ],
        },
    )
    assert resp.status_code == 404
    assert resp.json()["error_code"] == "CLIENT_NOT_FOUND"


def test_idempotency_replay_mismatch_cross_client_and_failed_op_safety(
    client: TestClient,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Verify replay, 409 payload mismatch, cross-client isolation, and failed-op rollback."""
    # 1. Direct POST /api/v1/records with Idempotency-Key (auto-generated UUID)
    r1 = client.post(
        "/api/v1/records",
        headers={"Idempotency-Key": "idem-create-1"},
        json={
            "entity_type": "task",
            "client_id": "client-x",
            "payload": {"a": 1, "b": 2},
        },
    )
    assert r1.status_code == 201
    assert "X-Idempotent-Replay" not in r1.headers
    created_id = r1.json()["id"]

    # Exact retry with reversed JSON key order -> replays identical 201 + same UUID!
    r1_replay = client.post(
        "/api/v1/records",
        headers={"Idempotency-Key": "idem-create-1"},
        json={
            "entity_type": "task",
            "client_id": "client-x",
            "payload": {"b": 2, "a": 1},
        },
    )
    assert r1_replay.status_code == 201
    assert r1_replay.headers.get("X-Idempotent-Replay") == "true"
    assert r1_replay.json() == r1.json()

    # Same client + same key + different payload -> 409 IDEMPOTENCY_PAYLOAD_MISMATCH
    r1_mismatch = client.post(
        "/api/v1/records",
        headers={"Idempotency-Key": "idem-create-1"},
        json={
            "entity_type": "task",
            "client_id": "client-x",
            "payload": {"a": 1, "b": 999},
        },
    )
    assert r1_mismatch.status_code == 409
    assert r1_mismatch.json()["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"

    # Different client reusing the exact same key string succeeds independently
    r_other_client = client.post(
        "/api/v1/records",
        headers={"Idempotency-Key": "idem-create-1"},
        json={
            "entity_type": "task",
            "client_id": "client-y",
            "payload": {"a": 1, "b": 999},
        },
    )
    assert r_other_client.status_code == 201
    assert r_other_client.json()["id"] != created_id

    # 2. Failed operation (404 RECORD_NOT_FOUND) must NOT leave a completed idempotency key
    r_missing = client.put(
        "/api/v1/records/nonexistent-rec",
        headers={"Idempotency-Key": "idem-fail-then-ok"},
        json={"client_id": "client-x", "base_version": 1, "payload": {"k": "v"}},
    )
    assert r_missing.status_code == 404

    # Reusing that key on a valid update must succeed cleanly
    r_ok_after_fail = client.put(
        f"/api/v1/records/{created_id}",
        headers={"Idempotency-Key": "idem-fail-then-ok"},
        json={"client_id": "client-x", "base_version": 1, "payload": {"a": 10, "b": 20}},
    )
    assert r_ok_after_fail.status_code == 200
    assert r_ok_after_fail.json()["version"] == 2

    # 3. Persisted 409 conflict replays cleanly without creating duplicate conflict rows
    r_stale_1 = client.put(
        f"/api/v1/records/{created_id}",
        headers={"Idempotency-Key": "idem-conflict-1"},
        json={"client_id": "client-y", "base_version": 1, "payload": {"a": 77}},
    )
    assert r_stale_1.status_code == 409
    conflict_id_1 = r_stale_1.json()["details"]["conflict_id"]

    r_stale_replay = client.put(
        f"/api/v1/records/{created_id}",
        headers={"Idempotency-Key": "idem-conflict-1"},
        json={"client_id": "client-y", "base_version": 1, "payload": {"a": 77}},
    )
    assert r_stale_replay.status_code == 409
    assert r_stale_replay.headers.get("X-Idempotent-Replay") == "true"
    assert r_stale_replay.json()["details"]["conflict_id"] == conflict_id_1

    # 4. Mid-transaction crash rolls back idempotency key too
    sync_engine = client.app.state.sync_engine
    orig_append = sync_engine._audit_repo.append

    def _crash(*_args: object, **_kwargs: object) -> None:
        raise RuntimeError("boom")

    monkeypatch.setattr(sync_engine._audit_repo, "append", _crash)
    safe_client = TestClient(client.app, raise_server_exceptions=False)
    r_boom = safe_client.put(
        f"/api/v1/records/{created_id}",
        headers={"Idempotency-Key": "idem-crash-key"},
        json={"client_id": "client-x", "base_version": 2, "payload": {"a": 30}},
    )
    assert r_boom.status_code == 500
    monkeypatch.setattr(sync_engine._audit_repo, "append", orig_append)

    # After recovery, same key executes cleanly
    r_recovered = client.put(
        f"/api/v1/records/{created_id}",
        headers={"Idempotency-Key": "idem-crash-key"},
        json={"client_id": "client-x", "base_version": 2, "payload": {"a": 30}},
    )
    assert r_recovered.status_code == 200
    assert r_recovered.json()["version"] == 3


def test_push_idempotency_replay_and_payload_mismatch(client: TestClient) -> None:
    """Re-pushing same operation_id replays; mutating payload returns IDEMPOTENCY_CONFLICT."""
    client.post("/api/v1/clients/register", json={"client_id": "retry-pusher"})

    batch_req = {
        "client_id": "retry-pusher",
        "operations": [
            {
                "operation_id": "push-op-1",
                "operation_type": "CREATE",
                "record_id": "retry-rec-1",
                "entity_type": "item",
                "payload": {"price": 10},
            }
        ],
    }
    first = client.post("/api/v1/sync/push", json=batch_req).json()
    assert first["applied_count"] == 1
    assert first["replayed_count"] == 0
    assert first["results"][0]["replayed"] is False

    # Retry identical push
    second = client.post("/api/v1/sync/push", json=batch_req).json()
    assert second["applied_count"] == 1
    assert second["replayed_count"] == 1
    assert second["results"][0]["replayed"] is True
    assert second["results"][0]["version"] == 1

    # Reuse operation_id with modified payload
    mutated = {
        "client_id": "retry-pusher",
        "operations": [
            {
                "operation_id": "push-op-1",
                "operation_type": "CREATE",
                "record_id": "retry-rec-1",
                "entity_type": "item",
                "payload": {"price": 999},
            }
        ],
    }
    mismatch = client.post("/api/v1/sync/push", json=mutated).json()
    assert mismatch["error_count"] == 1
    assert mismatch["results"][0]["status"] == "IDEMPOTENCY_CONFLICT"
    assert mismatch["results"][0]["error_code"] == "IDEMPOTENCY_PAYLOAD_MISMATCH"


def test_concurrent_duplicate_idempotency_requests_execute_only_once(client: TestClient) -> None:
    """Simultaneous identical requests with the same Idempotency-Key mutate DB exactly once."""
    client.post(
        "/api/v1/records",
        json={"id": "idem-race", "entity_type": "task", "client_id": "c1", "payload": {"n": 0}},
    )

    worker_count = 6
    barrier = Barrier(worker_count)

    def _fire(_idx: int) -> tuple[int, int, str | None]:
        thread_client = TestClient(client.app)
        barrier.wait()
        resp = thread_client.put(
            "/api/v1/records/idem-race",
            headers={"Idempotency-Key": "same-concurrent-key"},
            json={"client_id": "c1", "base_version": 1, "payload": {"n": 1}},
        )
        return resp.status_code, resp.json()["version"], resp.headers.get("X-Idempotent-Replay")

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        outcomes = list(pool.map(_fire, range(worker_count)))

    assert all(code == 200 and ver == 2 for code, ver, _ in outcomes)
    replay_flags = [flag for _, _, flag in outcomes]
    assert replay_flags.count(None) == 1
    assert replay_flags.count("true") == worker_count - 1

    db: DatabaseManager = client.app.state.db
    session = db.session_factory()
    try:
        rec = session.get(Record, "idem-race")
        assert rec is not None
        assert rec.version == 2

        changes = list(
            session.execute(select(ChangeLog).where(ChangeLog.record_id == "idem-race")).scalars()
        )
        assert len(changes) == 2  # CREATE + single UPDATE

        audits = list(
            session.execute(
                select(AuditEvent).where(
                    AuditEvent.record_id == "idem-race",
                    AuditEvent.event_type == "RECORD_UPDATED",
                )
            ).scalars()
        )
        assert len(audits) == 1
    finally:
        session.close()


def test_concurrent_pushes_from_multiple_clients_serialize_safely(client: TestClient) -> None:
    """Simultaneous batch pushes targeting the same record produce 1 winner and N-1 conflicts."""
    client.post("/api/v1/clients/register", json={"client_id": "seed-c"})
    client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "seed-c",
            "operations": [
                {
                    "operation_id": "seed-op",
                    "operation_type": "CREATE",
                    "record_id": "shared-push-rec",
                    "entity_type": "task",
                    "payload": {"winner": "none"},
                }
            ],
        },
    )

    worker_count = 5
    for idx in range(worker_count):
        client.post("/api/v1/clients/register", json={"client_id": f"pusher-{idx}"})

    barrier = Barrier(worker_count)

    def _push(idx: int) -> str:
        thread_client = TestClient(client.app)
        barrier.wait()
        resp = thread_client.post(
            "/api/v1/sync/push",
            json={
                "client_id": f"pusher-{idx}",
                "operations": [
                    {
                        "operation_id": f"concurrent-op-{idx}",
                        "operation_type": "UPDATE",
                        "record_id": "shared-push-rec",
                        "base_version": 1,
                        "payload": {"winner": f"pusher-{idx}"},
                    }
                ],
            },
        )
        assert resp.status_code == 200
        return str(resp.json()["results"][0]["status"])

    with ThreadPoolExecutor(max_workers=worker_count) as pool:
        item_statuses = list(pool.map(_push, range(worker_count)))

    assert item_statuses.count("APPLIED") == 1
    assert item_statuses.count("CONFLICT") == worker_count - 1
    assert client.get("/api/v1/records/shared-push-rec").json()["version"] == 2
