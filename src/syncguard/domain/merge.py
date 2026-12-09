"""Pure recursive three-way JSON merge engine.

Merge Policy Summary:
- Operates on three JSON object snapshots: `base` (client's starting version),
  `server` (current authoritative record), and `client` (incoming payload).
- Distinguishes absent keys (`_MISSING`) from explicit JSON `null` (`None`), and
  enforces JSON type equality so `bool` and `int` (e.g., `True` vs `1`) are never
  treated as equal.
- Independent changes (additions, modifications, removals) on disjoint fields are
  merged automatically.
- Identical concurrent changes by both server and client are treated as
  non-conflicting.
- Nested JSON objects (`dict`) are merged recursively with dotted field paths
  (e.g., `profile.address.city`).
- JSON arrays (`list`) are treated as atomic values: single-sided or identical
  list edits succeed, while divergent concurrent edits to the same array produce
  an explicit field conflict rather than silently dropping or reordering elements.
- Genuine same-field conflicts are never silently overwritten; they are collected
  with full base/server/client evidence for manual resolution.
"""

from __future__ import annotations

from copy import deepcopy
from dataclasses import dataclass, field
from typing import Any

_MISSING = object()


@dataclass(frozen=True)
class FieldConflict:
    """Forensic details for a genuine same-field conflict."""

    path: str
    base_present: bool
    base_value: Any
    server_present: bool
    server_value: Any
    client_present: bool
    client_value: Any

    def to_dict(self) -> dict[str, Any]:
        """Serialize conflict details for JSON API responses and audit logs."""
        return {
            "base_present": self.base_present,
            "base": deepcopy(self.base_value) if self.base_present else None,
            "server_present": self.server_present,
            "server": deepcopy(self.server_value) if self.server_present else None,
            "client_present": self.client_present,
            "client": deepcopy(self.client_value) if self.client_present else None,
        }


@dataclass(frozen=True)
class ThreeWayMergeResult:
    """Outcome of a pure three-way JSON merge."""

    merged_payload: dict[str, Any] | None
    conflicting_fields: list[str] = field(default_factory=list)
    field_conflicts: dict[str, FieldConflict] = field(default_factory=dict)
    applied_client_fields: list[str] = field(default_factory=list)
    preserved_server_fields: list[str] = field(default_factory=list)
    convergent_fields: list[str] = field(default_factory=list)

    @property
    def has_conflicts(self) -> bool:
        """True when one or more genuine field-level conflicts were detected."""
        return len(self.conflicting_fields) > 0


def json_equal(left: Any, right: Any) -> bool:
    """Strict JSON-aware equality that separates `bool` from `int` and `_MISSING`."""
    if left is _MISSING or right is _MISSING:
        return left is right
    if isinstance(left, bool) or isinstance(right, bool):
        return type(left) is type(right) and left == right
    if isinstance(left, dict) and isinstance(right, dict):
        if left.keys() != right.keys():
            return False
        return all(json_equal(left[k], right[k]) for k in left)
    if isinstance(left, list) and isinstance(right, list):
        if len(left) != len(right):
            return False
        return all(json_equal(a, b) for a, b in zip(left, right, strict=True))
    if isinstance(left, (int, float)) and isinstance(right, (int, float)):
        return left == right
    return type(left) is type(right) and left == right


def _merge_objects(
    base: dict[str, Any],
    server: dict[str, Any],
    client: dict[str, Any],
    *,
    prefix: str,
    conflicts: dict[str, FieldConflict],
    applied_client: list[str],
    preserved_server: list[str],
    convergent: list[str],
) -> dict[str, Any]:
    """Recursively merge three JSON dicts and accumulate field conflicts."""
    merged: dict[str, Any] = {}
    all_keys = sorted(set(base.keys()) | set(server.keys()) | set(client.keys()))

    for key in all_keys:
        path = f"{prefix}.{key}" if prefix else key
        b_val = base.get(key, _MISSING)
        s_val = server.get(key, _MISSING)
        c_val = client.get(key, _MISSING)

        server_same_as_base = json_equal(s_val, b_val)
        client_same_as_base = json_equal(c_val, b_val)
        server_same_as_client = json_equal(s_val, c_val)

        if server_same_as_client:
            # Either unchanged by both, or both performed the exact same edit/removal.
            if not server_same_as_base:
                convergent.append(path)
            if s_val is not _MISSING:
                merged[key] = deepcopy(s_val)
            continue

        if server_same_as_base and not client_same_as_base:
            # Client-only addition, modification, or removal.
            applied_client.append(path)
            if c_val is not _MISSING:
                merged[key] = deepcopy(c_val)
            continue

        if client_same_as_base and not server_same_as_base:
            # Server-only addition, modification, or removal.
            preserved_server.append(path)
            if s_val is not _MISSING:
                merged[key] = deepcopy(s_val)
            continue

        # Both server and client changed this key in different ways.
        # If both sides hold JSON objects and base was either an object or absent,
        # recurse field-by-field into the nested object.
        if (
            isinstance(s_val, dict)
            and isinstance(c_val, dict)
            and (isinstance(b_val, dict) or b_val is _MISSING)
        ):
            nested_base = b_val if isinstance(b_val, dict) else {}
            merged[key] = _merge_objects(
                nested_base,
                s_val,
                c_val,
                prefix=path,
                conflicts=conflicts,
                applied_client=applied_client,
                preserved_server=preserved_server,
                convergent=convergent,
            )
            continue

        # Genuine same-field conflict (scalar mismatch, array divergence, type change,
        # or modify-vs-remove collision). Preserve full evidence and never overwrite.
        conflicts[path] = FieldConflict(
            path=path,
            base_present=b_val is not _MISSING,
            base_value=deepcopy(b_val) if b_val is not _MISSING else None,
            server_present=s_val is not _MISSING,
            server_value=deepcopy(s_val) if s_val is not _MISSING else None,
            client_present=c_val is not _MISSING,
            client_value=deepcopy(c_val) if c_val is not _MISSING else None,
        )

    return merged


def three_way_merge(
    base: dict[str, Any],
    server: dict[str, Any],
    client: dict[str, Any],
) -> ThreeWayMergeResult:
    """Perform a pure field-level three-way merge over JSON object snapshots."""
    conflicts: dict[str, FieldConflict] = {}
    applied_client: list[str] = []
    preserved_server: list[str] = []
    convergent: list[str] = []

    merged = _merge_objects(
        base,
        server,
        client,
        prefix="",
        conflicts=conflicts,
        applied_client=applied_client,
        preserved_server=preserved_server,
        convergent=convergent,
    )

    conflicting_fields = sorted(conflicts.keys())
    return ThreeWayMergeResult(
        merged_payload=None if conflicting_fields else merged,
        conflicting_fields=conflicting_fields,
        field_conflicts=conflicts,
        applied_client_fields=sorted(applied_client),
        preserved_server_fields=sorted(preserved_server),
        convergent_fields=sorted(convergent),
    )
