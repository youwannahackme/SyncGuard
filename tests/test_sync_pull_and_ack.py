"""Integration and concurrency tests for Phase 4B pull and Phase 4C acknowledgement."""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from threading import Barrier

from fastapi.testclient import TestClient
from sqlalchemy import select

from syncguard.db.models import AuditEvent, SyncClient
from syncguard.db.session import DatabaseManager


def _seed_changes(client: TestClient, count: int) -> None:
    for idx in range(1, count + 1):
        resp = client.post(
            "/api/v1/records",
            json={
                "id": f"seed-{idx}",
                "entity_type": "task",
                "client_id": "writer-seed",
                "payload": {"index": idx},
            },
        )
        assert resp.status_code == 201


def test_pull_pagination_ordering_tombstones_and_offered_cursor(client: TestClient) -> None:
    """Pull delivers ascending pages including tombstones without advancing last_synced_seq."""
    client.post("/api/v1/clients/register", json={"client_id": "reader-1"})

    # Empty pull on empty log must NOT advance offered cursor
    empty_initial = client.get("/api/v1/sync/pull", params={"client_id": "reader-1"})
    assert empty_initial.status_code == 200
    e0 = empty_initial.json()
    assert e0["changes"] == []
    assert e0["highest_delivered_seq"] is None
    assert e0["next_cursor"] == 0
    assert e0["has_more"] is False
    assert e0["last_synced_seq"] == 0
    assert e0["last_offered_seq"] == 0

    # Create 3 records + update seed-1 + soft-delete seed-2 => 5 total change_log entries (1..5)
    _seed_changes(client, 3)
    client.put(
        "/api/v1/records/seed-1",
        json={"client_id": "writer-seed", "base_version": 1, "payload": {"index": 100}},
    )
    client.request(
        "DELETE",
        "/api/v1/records/seed-2",
        json={"client_id": "writer-seed", "base_version": 1},
    )

    # Page 1: limit=2 -> delivers [1, 2], last_offered_seq=2, last_synced_seq still 0
    p1 = client.get("/api/v1/sync/pull", params={"client_id": "reader-1", "limit": 2})
    assert p1.status_code == 200
    b1 = p1.json()
    assert [c["sync_seq"] for c in b1["changes"]] == [1, 2]
    assert b1["cursor"] == 0
    assert b1["next_cursor"] == 2
    assert b1["highest_delivered_seq"] == 2
    assert b1["has_more"] is True
    assert b1["last_synced_seq"] == 0
    assert b1["last_offered_seq"] == 2

    # Page 2: cursor=2, limit=2 -> delivers [3, 4], last_offered_seq=4
    p2 = client.get("/api/v1/sync/pull", params={"client_id": "reader-1", "cursor": 2, "limit": 2})
    assert p2.status_code == 200
    b2 = p2.json()
    assert [c["sync_seq"] for c in b2["changes"]] == [3, 4]
    assert b2["next_cursor"] == 4
    assert b2["has_more"] is True
    assert b2["last_synced_seq"] == 0
    assert b2["last_offered_seq"] == 4

    # Page 3: cursor=4, limit=2 -> delivers [5] (DELETE tombstone), has_more=False
    p3 = client.get("/api/v1/sync/pull", params={"client_id": "reader-1", "cursor": 4, "limit": 2})
    assert p3.status_code == 200
    b3 = p3.json()
    assert [c["sync_seq"] for c in b3["changes"]] == [5]
    assert b3["changes"][0]["operation_type"] == "DELETE"
    assert b3["changes"][0]["is_deleted"] is True
    assert b3["changes"][0]["record_id"] == "seed-2"
    assert b3["changes"][0]["version"] == 2
    assert b3["has_more"] is False
    assert b3["last_synced_seq"] == 0
    assert b3["last_offered_seq"] == 5

    # Empty tail page at cursor=5 does not advance anything
    p4 = client.get("/api/v1/sync/pull", params={"client_id": "reader-1", "cursor": 5, "limit": 2})
    assert p4.status_code == 200
    b4 = p4.json()
    assert b4["changes"] == []
    assert b4["highest_delivered_seq"] is None
    assert b4["next_cursor"] == 5
    assert b4["last_offered_seq"] == 5


def test_pull_empty_page_never_advances_offered_cursor_to_global_latest(
    client: TestClient,
) -> None:
    """When server has global changes but client pulls with cursor at offered limit, no skip."""
    client.post("/api/v1/clients/register", json={"client_id": "client-bounded"})
    _seed_changes(client, 4)

    # Client has only been offered up to 0 -> requesting cursor=3 (future) MUST be rejected!
    future_resp = client.get(
        "/api/v1/sync/pull",
        params={"client_id": "client-bounded", "cursor": 3, "limit": 2},
    )
    assert future_resp.status_code == 400
    assert future_resp.json()["error_code"] == "INVALID_SYNC_CURSOR"

    # Pull page 1 (limit=1) -> offered=1 only
    first = client.get(
        "/api/v1/sync/pull", params={"client_id": "client-bounded", "limit": 1}
    ).json()
    assert first["last_offered_seq"] == 1

    # Requesting cursor=2 when only offered up to 1 MUST still be rejected
    skip = client.get("/api/v1/sync/pull", params={"client_id": "client-bounded", "cursor": 2})
    assert skip.status_code == 400
    assert skip.json()["error_code"] == "INVALID_SYNC_CURSOR"

    # Negative cursor and excessive limit rejected
    assert (
        client.get(
            "/api/v1/sync/pull", params={"client_id": "client-bounded", "cursor": -1}
        ).status_code
        == 422
    )
    assert (
        client.get(
            "/api/v1/sync/pull", params={"client_id": "client-bounded", "limit": 9999}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/sync/pull", params={"client_id": "ghost-client"}).status_code == 404


def test_pull_pagination_remains_consistent_under_concurrent_writes(client: TestClient) -> None:
    """New writes appended concurrently during pagination neither skip nor duplicate changes."""
    client.post("/api/v1/clients/register", json={"client_id": "paginated-reader"})
    _seed_changes(client, 4)

    # Pull page 1 (seqs 1, 2)
    p1 = client.get(
        "/api/v1/sync/pull", params={"client_id": "paginated-reader", "limit": 2}
    ).json()
    seen_seqs = [c["sync_seq"] for c in p1["changes"]]
    assert seen_seqs == [1, 2]

    # Concurrent writers append 3 new changes (seqs 5, 6, 7) before page 2
    for extra in range(5, 8):
        client.post(
            "/api/v1/records",
            json={
                "id": f"concurrent-{extra}",
                "entity_type": "task",
                "client_id": "writer-live",
                "payload": {"n": extra},
            },
        )

    # Continue paginating from p1["next_cursor"] until has_more is False
    cursor = p1["next_cursor"]
    while True:
        page = client.get(
            "/api/v1/sync/pull",
            params={"client_id": "paginated-reader", "cursor": cursor, "limit": 2},
        ).json()
        seen_seqs.extend(c["sync_seq"] for c in page["changes"])
        cursor = page["next_cursor"]
        if not page["has_more"]:
            break

    assert seen_seqs == [1, 2, 3, 4, 5, 6, 7]


def test_ack_valid_repeated_backward_and_beyond_offered_guards(client: TestClient) -> None:
    """Ack advances monotonically within offered bounds, rejects backward/future, audits cleanly."""
    client.post("/api/v1/clients/register", json={"client_id": "ack-client"})
    _seed_changes(client, 4)

    # Ack beyond offered (offered=0, ack=1) -> 400 ACK_BEYOND_OFFERED_SEQ
    too_far = client.post("/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": 1})
    assert too_far.status_code == 400
    assert too_far.json()["error_code"] == "ACK_BEYOND_OFFERED_SEQ"

    # Pull first 2 changes -> last_offered_seq=2
    client.get("/api/v1/sync/pull", params={"client_id": "ack-client", "limit": 2})

    # Still cannot ack 3 (global seq is 4, but only 2 offered!)
    beyond = client.post("/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": 3})
    assert beyond.status_code == 400
    assert beyond.json()["error_code"] == "ACK_BEYOND_OFFERED_SEQ"
    assert client.get("/api/v1/clients/ack-client").json()["last_synced_seq"] == 0

    # Valid forward ack to 2
    ok = client.post(
        "/api/v1/sync/ack",
        headers={"X-Correlation-ID": "corr-ack-2"},
        json={"client_id": "ack-client", "ack_seq": 2},
    )
    assert ok.status_code == 200
    ok_body = ok.json()
    assert ok_body["previous_synced_seq"] == 0
    assert ok_body["last_synced_seq"] == 2
    assert ok_body["last_offered_seq"] == 2
    assert ok_body["advanced"] is True
    assert ok_body["last_synced_at"] is not None

    # Repeated ack of current 2 -> deterministic 200, advanced=False
    repeat = client.post("/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": 2})
    assert repeat.status_code == 200
    assert repeat.json()["advanced"] is False
    assert repeat.json()["last_synced_seq"] == 2

    # Backward ack to 1 -> 409 BACKWARD_ACK_NOT_ALLOWED, cursor untouched
    backward = client.post("/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": 1})
    assert backward.status_code == 409
    assert backward.json()["error_code"] == "BACKWARD_ACK_NOT_ALLOWED"
    assert client.get("/api/v1/clients/ack-client").json()["last_synced_seq"] == 2

    # Negative and boolean ack_seq -> 422
    assert (
        client.post("/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": -1}).status_code
        == 422
    )
    assert (
        client.post(
            "/api/v1/sync/ack", json={"client_id": "ack-client", "ack_seq": True}
        ).status_code
        == 422
    )

    # Verify exactly 1 meaningful SYNC_ACKED audit event
    db: DatabaseManager = client.app.state.db
    session = db.session_factory()
    try:
        ack_audits = list(
            session.execute(
                select(AuditEvent).where(
                    AuditEvent.client_id == "ack-client",
                    AuditEvent.event_type == "SYNC_ACKED",
                )
            ).scalars()
        )
        assert len(ack_audits) == 1
        assert ack_audits[0].sync_seq == 2
        assert ack_audits[0].correlation_id == "corr-ack-2"
    finally:
        session.close()


def test_concurrent_acknowledgements_never_move_cursor_backwards(client: TestClient) -> None:
    """Simultaneous ack requests serialize safely and leave last_synced_seq at the maximum."""
    client.post("/api/v1/clients/register", json={"client_id": "race-ack"})
    _seed_changes(client, 6)
    pull = client.get("/api/v1/sync/pull", params={"client_id": "race-ack", "limit": 6}).json()
    assert pull["last_offered_seq"] == 6

    targets = [2, 5, 3, 6, 4, 6]
    barrier = Barrier(len(targets))

    def _send_ack(seq: int) -> int:
        thread_client = TestClient(client.app)
        barrier.wait()
        resp = thread_client.post(
            "/api/v1/sync/ack",
            json={"client_id": "race-ack", "ack_seq": seq},
        )
        return resp.status_code

    with ThreadPoolExecutor(max_workers=len(targets)) as pool:
        statuses = list(pool.map(_send_ack, targets))

    # Every response must be either 200 (forward/repeat) or 409 (backward after a higher ack won)
    assert all(code in (200, 409) for code in statuses)

    db: DatabaseManager = client.app.state.db
    session = db.session_factory()
    try:
        row = session.get(SyncClient, "race-ack")
        assert row is not None
        assert row.last_synced_seq == 6
        assert row.last_offered_seq == 6
    finally:
        session.close()
