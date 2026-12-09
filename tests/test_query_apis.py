"""Integration tests for Phase 4F read-only conflict and audit query APIs."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta

from fastapi.testclient import TestClient


def test_list_conflicts_filtering_pagination_and_validation(client: TestClient) -> None:
    """GET /api/v1/conflicts supports filters, pagination, deterministic order, and empty pages."""
    # Empty baseline
    empty = client.get("/api/v1/conflicts").json()
    assert empty == {"items": [], "total": 0, "limit": 50, "offset": 0, "has_more": False}

    # Create two conflicts: one resolved, one open
    client.post(
        "/api/v1/records",
        json={"id": "q-rec-1", "entity_type": "task", "client_id": "c1", "payload": {"k": "v1"}},
    )
    client.put(
        "/api/v1/records/q-rec-1",
        json={"client_id": "c1", "base_version": 1, "payload": {"k": "v2"}},
    )
    conf1_id = client.put(
        "/api/v1/records/q-rec-1",
        json={"client_id": "c2", "base_version": 1, "payload": {"k": "stale-1"}},
    ).json()["details"]["conflict_id"]

    # Resolve conf1 via LWW (record moves to v3)
    client.post(
        f"/api/v1/conflicts/{conf1_id}/resolve",
        json={"strategy": "LATEST_WRITE_WINS", "resolved_by": "c2"},
    )

    # Create second conflict (OPEN) on another record
    client.post(
        "/api/v1/records",
        json={"id": "q-rec-2", "entity_type": "task", "client_id": "c1", "payload": {"x": 1}},
    )
    conf2_id = client.post(
        "/api/v1/records",
        json={"id": "q-rec-2", "entity_type": "task", "client_id": "c3", "payload": {"x": 2}},
    ).json()["details"]["conflict_id"]

    # List all with pagination (limit=1)
    p1 = client.get("/api/v1/conflicts", params={"limit": 1, "offset": 0}).json()
    assert p1["total"] == 2
    assert len(p1["items"]) == 1
    assert p1["items"][0]["id"] == conf1_id
    assert p1["has_more"] is True
    # Preserves original evidence
    assert p1["items"][0]["server_payload"] == {"k": "v2"}
    assert p1["items"][0]["client_payload"] == {"k": "stale-1"}
    assert p1["items"][0]["resolved_payload"] == {"k": "stale-1"}

    p2 = client.get("/api/v1/conflicts", params={"limit": 1, "offset": 1}).json()
    assert len(p2["items"]) == 1
    assert p2["items"][0]["id"] == conf2_id
    assert p2["has_more"] is False

    # Filter by status, record_id, client_id, conflict_type
    open_only = client.get("/api/v1/conflicts", params={"status": "OPEN"}).json()
    assert [c["id"] for c in open_only["items"]] == [conf2_id]

    resolved_only = client.get(
        "/api/v1/conflicts",
        params={"status": "RESOLVED", "record_id": "q-rec-1", "client_id": "c2"},
    ).json()
    assert [c["id"] for c in resolved_only["items"]] == [conf1_id]

    create_collisions = client.get(
        "/api/v1/conflicts", params={"conflict_type": "CREATE_COLLISION"}
    ).json()
    assert [c["id"] for c in create_collisions["items"]] == [conf2_id]

    # Future date window returns empty cleanly
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert client.get("/api/v1/conflicts", params={"created_from": future}).json()["total"] == 0

    # Invalid filters -> 422
    past = (datetime.now(UTC) - timedelta(days=1)).isoformat()
    assert (
        client.get(
            "/api/v1/conflicts", params={"created_from": future, "created_to": past}
        ).status_code
        == 422
    )
    assert client.get("/api/v1/conflicts", params={"status": "INVALID_ENUM"}).status_code == 422
    assert client.get("/api/v1/conflicts", params={"limit": 500}).status_code == 422


def test_list_audit_events_filtering_pagination_and_immutability(client: TestClient) -> None:
    """GET /api/v1/audit paginates deterministically by id and supports all filters."""
    assert client.get("/api/v1/audit").json()["total"] == 0

    client.post("/api/v1/clients/register", json={"client_id": "audit-c1"})
    client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "audit-c1",
            "operations": [
                {
                    "operation_id": "aud-op-1",
                    "operation_type": "CREATE",
                    "record_id": "aud-rec-1",
                    "entity_type": "task",
                    "payload": {"title": "Audit Me"},
                },
                {
                    "operation_id": "aud-op-2",
                    "operation_type": "UPDATE",
                    "record_id": "aud-rec-1",
                    "base_version": 1,
                    "payload": {"title": "Audited v2"},
                },
            ],
        },
    )
    client.get("/api/v1/sync/pull", params={"client_id": "audit-c1"})
    client.post("/api/v1/sync/ack", json={"client_id": "audit-c1", "ack_seq": 2})

    # Querying audit does not mutate client cursors or create extra audit events
    before_client = client.get("/api/v1/clients/audit-c1").json()
    all_events = client.get("/api/v1/audit").json()
    after_client = client.get("/api/v1/clients/audit-c1").json()
    assert before_client == after_client
    assert all_events["total"] == 4  # CLIENT_REGISTERED, CREATED, UPDATED, SYNC_ACKED

    # Strictly ascending id ordering
    ids = [e["id"] for e in all_events["items"]]
    assert ids == sorted(ids)
    assert [e["event_type"] for e in all_events["items"]] == [
        "CLIENT_REGISTERED",
        "RECORD_CREATED",
        "RECORD_UPDATED",
        "SYNC_ACKED",
    ]

    # Filter by record_id, event_type, outcome, client_id
    by_rec = client.get("/api/v1/audit", params={"record_id": "aud-rec-1"}).json()
    assert by_rec["total"] == 2
    assert by_rec["items"][0]["idempotency_key"] == "aud-op-1"

    by_event = client.get(
        "/api/v1/audit",
        params={"client_id": "audit-c1", "event_type": "SYNC_ACKED", "outcome": "ACKED"},
    ).json()
    assert by_event["total"] == 1
    assert by_event["items"][0]["sync_seq"] == 2

    # Pagination
    p1 = client.get("/api/v1/audit", params={"limit": 2, "offset": 0}).json()
    p2 = client.get("/api/v1/audit", params={"limit": 2, "offset": 2}).json()
    assert len(p1["items"]) == 2 and p1["has_more"] is True
    assert len(p2["items"]) == 2 and p2["has_more"] is False
    assert [i["id"] for i in p1["items"]] + [i["id"] for i in p2["items"]] == ids

    # Invalid filters -> 422
    assert client.get("/api/v1/audit", params={"event_type": "NOT_A_TYPE"}).status_code == 422
    assert client.get("/api/v1/audit", params={"limit": 0}).status_code == 422
    now = datetime.now(UTC)
    assert (
        client.get(
            "/api/v1/audit",
            params={
                "created_from": (now + timedelta(hours=1)).isoformat(),
                "created_to": (now - timedelta(hours=1)).isoformat(),
            },
        ).status_code
        == 422
    )
