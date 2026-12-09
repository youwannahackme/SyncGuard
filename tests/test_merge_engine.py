"""Pure unit tests for the recursive three-way JSON merge engine."""

from __future__ import annotations

from syncguard.domain.merge import json_equal, three_way_merge


def test_merge_independent_server_and_client_changes() -> None:
    """Server-only changes are preserved and client-only changes are applied."""
    base = {"title": "Spec", "status": "draft", "owner": "alice"}
    server = {"title": "Spec", "status": "review", "owner": "alice"}
    client = {"title": "SyncGuard Spec", "status": "draft", "owner": "alice"}

    result = three_way_merge(base, server, client)
    assert result.has_conflicts is False
    assert result.merged_payload == {
        "title": "SyncGuard Spec",
        "status": "review",
        "owner": "alice",
    }
    assert result.preserved_server_fields == ["status"]
    assert result.applied_client_fields == ["title"]
    assert result.convergent_fields == []


def test_merge_identical_concurrent_changes_are_non_conflicting() -> None:
    """When both server and client change a field to the exact same value, no conflict occurs."""
    base = {"status": "draft", "priority": 1}
    server = {"status": "approved", "priority": 1}
    client = {"status": "approved", "priority": 2}

    result = three_way_merge(base, server, client)
    assert result.has_conflicts is False
    assert result.merged_payload == {"status": "approved", "priority": 2}
    assert result.convergent_fields == ["status"]
    assert result.applied_client_fields == ["priority"]


def test_merge_detects_same_field_conflict_without_overwriting() -> None:
    """Divergent concurrent edits to the same field produce explicit conflict evidence."""
    base = {"status": "draft", "title": "Spec"}
    server = {"status": "review", "title": "Spec"}
    client = {"status": "archived", "title": "Spec V2"}

    result = three_way_merge(base, server, client)
    assert result.has_conflicts is True
    assert result.merged_payload is None
    assert result.conflicting_fields == ["status"]
    fc = result.field_conflicts["status"]
    assert fc.base_value == "draft"
    assert fc.server_value == "review"
    assert fc.client_value == "archived"


def test_merge_added_and_removed_fields() -> None:
    """Disjoint field additions/removals merge cleanly; modify-vs-remove raises a conflict."""
    base = {"keep": 1, "drop_server": "s", "drop_client": "c"}
    server = {"keep": 1, "drop_client": "c", "added_server": True}
    client = {"keep": 1, "drop_server": "s", "added_client": "yes"}

    result = three_way_merge(base, server, client)
    assert result.has_conflicts is False
    assert result.merged_payload == {
        "keep": 1,
        "added_server": True,
        "added_client": "yes",
    }

    # Modify vs remove on the same key must conflict
    conflict_result = three_way_merge(
        base={"note": "old"},
        server={},
        client={"note": "edited"},
    )
    assert conflict_result.has_conflicts is True
    assert conflict_result.conflicting_fields == ["note"]
    fc = conflict_result.field_conflicts["note"]
    assert fc.base_present is True
    assert fc.server_present is False
    assert fc.client_present is True
    assert fc.client_value == "edited"


def test_merge_nested_json_objects_recursively() -> None:
    """Nested JSON dicts merge disjoint subfields and report dotted paths on nested conflicts."""
    base = {
        "profile": {
            "name": "Alice",
            "address": {"city": "NYC", "zip": "10001"},
        }
    }
    server = {
        "profile": {
            "name": "Alice",
            "address": {"city": "Boston", "zip": "10001"},
        }
    }
    client = {
        "profile": {
            "name": "Alicia",
            "address": {"city": "NYC", "zip": "10001", "country": "US"},
        }
    }

    clean = three_way_merge(base, server, client)
    assert clean.has_conflicts is False
    assert clean.merged_payload == {
        "profile": {
            "name": "Alicia",
            "address": {"city": "Boston", "zip": "10001", "country": "US"},
        }
    }

    # Nested conflict on profile.address.city
    client_conflict = {
        "profile": {
            "name": "Alicia",
            "address": {"city": "Austin", "zip": "10001"},
        }
    }
    nested_conflict = three_way_merge(base, server, client_conflict)
    assert nested_conflict.has_conflicts is True
    assert nested_conflict.merged_payload is None
    assert nested_conflict.conflicting_fields == ["profile.address.city"]
    fc = nested_conflict.field_conflicts["profile.address.city"]
    assert fc.base_value == "NYC"
    assert fc.server_value == "Boston"
    assert fc.client_value == "Austin"


def test_merge_array_atomic_behavior() -> None:
    """Arrays merge on single-sided or identical edits and conflict on divergent edits."""
    base = {"tags": ["alpha"], "count": 1}

    # Client-only array change + server-only scalar change -> merges cleanly
    single_sided = three_way_merge(
        base=base,
        server={"tags": ["alpha"], "count": 2},
        client={"tags": ["alpha", "beta"], "count": 1},
    )
    assert single_sided.has_conflicts is False
    assert single_sided.merged_payload == {"tags": ["alpha", "beta"], "count": 2}

    # Identical array edit -> non-conflicting
    identical = three_way_merge(
        base=base,
        server={"tags": ["alpha", "beta"], "count": 1},
        client={"tags": ["alpha", "beta"], "count": 1},
    )
    assert identical.has_conflicts is False
    assert identical.merged_payload == {"tags": ["alpha", "beta"], "count": 1}

    # Divergent concurrent array edits -> genuine field conflict (never silently overwritten)
    divergent = three_way_merge(
        base=base,
        server={"tags": ["alpha", "server-tag"], "count": 1},
        client={"tags": ["alpha", "client-tag"], "count": 1},
    )
    assert divergent.has_conflicts is True
    assert divergent.merged_payload is None
    assert divergent.conflicting_fields == ["tags"]
    assert divergent.field_conflicts["tags"].server_value == ["alpha", "server-tag"]
    assert divergent.field_conflicts["tags"].client_value == ["alpha", "client-tag"]


def test_json_equal_distinguishes_bool_from_int_and_null_from_missing() -> None:
    """Strict JSON comparison separates True/1, False/0, and explicit null vs missing key."""
    assert json_equal(True, 1) is False
    assert json_equal(False, 0) is False
    assert json_equal(1, 1) is True

    # Server sets flag=1, client sets flag=True -> must conflict, not look equal
    res = three_way_merge(base={"flag": 0}, server={"flag": 1}, client={"flag": True})
    assert res.has_conflicts is True
    assert res.conflicting_fields == ["flag"]

    # Explicit null vs absent key -> must conflict
    null_vs_missing = three_way_merge(base={"opt": "x"}, server={"opt": None}, client={})
    assert null_vs_missing.has_conflicts is True
    assert null_vs_missing.conflicting_fields == ["opt"]
    fc = null_vs_missing.field_conflicts["opt"]
    assert fc.server_present is True and fc.server_value is None
    assert fc.client_present is False
