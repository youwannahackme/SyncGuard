"""Tests for Phase 5 dashboard routes, static assets, and read-only summary/client list APIs."""

from __future__ import annotations

from fastapi.testclient import TestClient


def test_dashboard_routes_and_all_static_assets_served(client: TestClient) -> None:
    """GET / and GET /dashboard serve the console HTML and all CSS/JS modules load cleanly."""
    for route in ("/", "/dashboard"):
        resp = client.get(route)
        assert resp.status_code == 200
        assert "text/html" in resp.headers["content-type"]
        html = resp.text
        assert "SyncGuard" in html
        assert "Local Dev / Demo Console (No Auth)" in html
        for nav_hash in ("#overview", "#clients", "#records", "#sync", "#conflicts", "#audit"):
            assert nav_hash in html

    static_assets = [
        ("/static/styles/main.css", "text/css"),
        ("/static/js/app.js", "javascript"),
        ("/static/js/api.js", "javascript"),
        ("/static/js/ui.js", "javascript"),
        ("/static/js/views/overview.js", "javascript"),
        ("/static/js/views/clients.js", "javascript"),
        ("/static/js/views/records.js", "javascript"),
        ("/static/js/views/syncConsole.js", "javascript"),
        ("/static/js/views/conflicts.js", "javascript"),
        ("/static/js/views/audit.js", "javascript"),
    ]
    for path, expected_mime in static_assets:
        res = client.get(path)
        assert res.status_code == 200, f"Asset failed to load: {path}"
        assert expected_mime in res.headers["content-type"]
        assert len(res.text) > 50


def test_list_clients_read_only_pagination_and_active_filter(client: TestClient) -> None:
    """GET /api/v1/clients paginates deterministically and filters by active status."""
    empty = client.get("/api/v1/clients").json()
    assert empty == {"items": [], "total": 0, "limit": 50, "offset": 0, "has_more": False}

    for cid in ("alpha-1", "beta-2", "gamma-3"):
        assert client.post("/api/v1/clients/register", json={"client_id": cid}).status_code == 201
    assert client.post("/api/v1/clients/beta-2/deactivate").status_code == 200

    # Paginated full list
    p1 = client.get("/api/v1/clients", params={"limit": 2, "offset": 0}).json()
    assert p1["total"] == 3
    assert [c["client_id"] for c in p1["items"]] == ["alpha-1", "beta-2"]
    assert p1["has_more"] is True

    p2 = client.get("/api/v1/clients", params={"limit": 2, "offset": 2}).json()
    assert [c["client_id"] for c in p2["items"]] == ["gamma-3"]
    assert p2["has_more"] is False

    # Filter active vs deactivated
    active = client.get("/api/v1/clients", params={"is_active": "true"}).json()
    assert [c["client_id"] for c in active["items"]] == ["alpha-1", "gamma-3"]

    inactive = client.get("/api/v1/clients", params={"is_active": "false"}).json()
    assert [c["client_id"] for c in inactive["items"]] == ["beta-2"]

    # Invalid pagination rejected
    assert client.get("/api/v1/clients", params={"limit": 999}).status_code == 422
    assert client.get("/api/v1/clients", params={"offset": -1}).status_code == 422


def test_dashboard_summary_reflects_exact_live_backend_state(client: TestClient) -> None:
    """GET /api/v1/dashboard/summary returns accurate real-time metrics without mutating state."""
    # Empty baseline
    empty = client.get("/api/v1/dashboard/summary").json()
    assert empty["active_clients"] == 0
    assert empty["inactive_clients"] == 0
    assert empty["active_records"] == 0
    assert empty["deleted_records"] == 0
    assert empty["open_conflicts"] == 0
    assert empty["resolved_conflicts"] == 0
    assert empty["latest_sync_seq"] == 0
    assert empty["recent_changes"] == []
    assert empty["recent_audit_events"] == []

    # Populate real backend activity across clients, records, tombstones, conflicts, and ack
    client.post("/api/v1/clients/register", json={"client_id": "ui-client-1"})
    client.post("/api/v1/clients/register", json={"client_id": "ui-client-2"})
    client.post("/api/v1/clients/ui-client-2/deactivate")

    # Push 2 creates + 1 update + 1 tombstone delete + 1 stale conflict
    push = client.post(
        "/api/v1/sync/push",
        json={
            "client_id": "ui-client-1",
            "operations": [
                {
                    "operation_id": "dash-op-1",
                    "operation_type": "CREATE",
                    "record_id": "dash-rec-1",
                    "entity_type": "task",
                    "payload": {"title": "v1", "status": "open"},
                },
                {
                    "operation_id": "dash-op-2",
                    "operation_type": "CREATE",
                    "record_id": "dash-rec-2",
                    "entity_type": "task",
                    "payload": {"title": "To Delete"},
                },
                {
                    "operation_id": "dash-op-3",
                    "operation_type": "UPDATE",
                    "record_id": "dash-rec-1",
                    "base_version": 1,
                    "payload": {"title": "v2", "status": "review"},
                },
                {
                    "operation_id": "dash-op-4",
                    "operation_type": "DELETE",
                    "record_id": "dash-rec-2",
                    "base_version": 1,
                },
                {
                    "operation_id": "dash-op-5-stale",
                    "operation_type": "UPDATE",
                    "record_id": "dash-rec-1",
                    "base_version": 1,
                    "payload": {"title": "v1-stale", "status": "open"},
                },
            ],
        },
    ).json()
    assert push["applied_count"] == 4
    assert push["conflict_count"] == 1

    # Also trigger a second conflict and resolve it via THREE_WAY_MERGE
    client.post(
        "/api/v1/records",
        json={
            "id": "dash-rec-3",
            "entity_type": "task",
            "client_id": "ui-client-1",
            "payload": {"a": 1, "b": 1},
        },
    )
    client.put(
        "/api/v1/records/dash-rec-3",
        json={"client_id": "ui-client-1", "base_version": 1, "payload": {"a": 2, "b": 1}},
    )
    conf2 = client.put(
        "/api/v1/records/dash-rec-3",
        json={"client_id": "ui-client-1", "base_version": 1, "payload": {"a": 1, "b": 2}},
    ).json()["details"]["conflict_id"]
    assert (
        client.post(
            f"/api/v1/conflicts/{conf2}/resolve",
            json={"strategy": "THREE_WAY_MERGE", "resolved_by": "operator"},
        ).status_code
        == 200
    )

    summary = client.get("/api/v1/dashboard/summary", params={"recent_limit": 5}).json()
    assert summary["active_clients"] == 1
    assert summary["inactive_clients"] == 1
    assert summary["total_clients"] == 2
    assert summary["active_records"] == 2
    assert summary["deleted_records"] == 1
    assert summary["total_records"] == 3
    assert summary["open_conflicts"] == 1
    assert summary["resolved_conflicts"] == 1
    assert summary["total_conflicts"] == 2
    assert summary["latest_sync_seq"] == 7
    assert len(summary["recent_changes"]) == 5
    # Recent changes returned descending by sync_seq
    seqs = [c["sync_seq"] for c in summary["recent_changes"]]
    assert seqs == sorted(seqs, reverse=True)
    assert seqs[0] == 7
    assert len(summary["recent_audit_events"]) == 5

    # Validation check on recent_limit
    assert client.get("/api/v1/dashboard/summary", params={"recent_limit": 0}).status_code == 422
    assert client.get("/api/v1/dashboard/summary", params={"recent_limit": 100}).status_code == 422
