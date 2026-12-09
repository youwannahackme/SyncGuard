"""Conflict resolution orchestration service for LWW, Three-Way Merge, and Manual flows."""

from __future__ import annotations

import json
from copy import deepcopy
from typing import Any

from fastapi import status

from syncguard.config import Settings
from syncguard.db.base import utc_now
from syncguard.db.session import DatabaseManager
from syncguard.domain.merge import ThreeWayMergeResult, three_way_merge
from syncguard.errors import (
    ConcurrentWriteError,
    ConflictAlreadyResolvedError,
    ConflictNotFoundError,
    ConflictNotResolvableError,
    InvalidPayloadError,
    RecordNotFoundError,
    StaleConflictError,
)
from syncguard.repositories.audit_repo import AuditRepository
from syncguard.repositories.changelog_repo import ChangeLogRepository
from syncguard.repositories.conflict_repo import ConflictRepository
from syncguard.repositories.record_repo import RecordRepository
from syncguard.schemas.common import (
    AuditEventType,
    AuditOutcome,
    ConflictResolveStrategy,
    ConflictStatus,
    ConflictType,
    OperationType,
)
from syncguard.schemas.conflict import (
    ConflictResolveRequest,
    ConflictResolveResponse,
    FieldConflictDetail,
)


class ConflictResolutionService:
    """Executes atomic conflict resolution strategies with version revalidation."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        settings: Settings,
        *,
        record_repo: RecordRepository | None = None,
        changelog_repo: ChangeLogRepository | None = None,
        conflict_repo: ConflictRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self._db = db_manager
        self._settings = settings
        self._record_repo = record_repo or RecordRepository()
        self._changelog_repo = changelog_repo or ChangeLogRepository()
        self._conflict_repo = conflict_repo or ConflictRepository()
        self._audit_repo = audit_repo or AuditRepository()

    def _validate_payload(self, payload: dict[str, Any]) -> None:
        """Ensure payload is valid JSON without NaN/Infinity and within byte limit."""
        try:
            encoded = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise InvalidPayloadError(
                "Merged payload must be a valid JSON object without NaN or Infinity values."
            ) from exc

        byte_len = len(encoded)
        if byte_len > self._settings.max_payload_bytes:
            raise InvalidPayloadError(
                f"Merged payload size ({byte_len} bytes) exceeds maximum allowed "
                f"({self._settings.max_payload_bytes} bytes).",
                details={
                    "payload_bytes": byte_len,
                    "max_payload_bytes": self._settings.max_payload_bytes,
                },
            )

    def resolve_conflict(
        self,
        conflict_id: str,
        request: ConflictResolveRequest,
        *,
        correlation_id: str | None = None,
    ) -> tuple[int, ConflictResolveResponse]:
        """Resolve an OPEN conflict atomically using LWW, Three-Way Merge, or Manual payload.

        Returns `(http_status_code, ConflictResolveResponse)`:
        - `200 OK` when the conflict transitions to `RESOLVED` and a new record version is created.
        - `409 Conflict` when `THREE_WAY_MERGE` detects genuine same-field conflicts and keeps
          the conflict `OPEN` (after durably committing the audit event and conflict field list).
        """
        if request.strategy is ConflictResolveStrategy.MANUAL:
            assert request.merged_payload is not None
            self._validate_payload(request.merged_payload)

        now = utc_now()
        http_status = status.HTTP_200_OK
        response: ConflictResolveResponse | None = None

        with self._db.write_transaction() as session:
            conflict = self._conflict_repo.get_by_id(session, conflict_id)
            if conflict is None:
                raise ConflictNotFoundError(conflict_id)

            if conflict.status != ConflictStatus.OPEN.value:
                raise ConflictAlreadyResolvedError(
                    conflict_id=conflict.id,
                    current_status=conflict.status,
                )

            record = self._record_repo.get_by_id(session, conflict.record_id)
            if record is None:
                raise RecordNotFoundError(conflict.record_id)

            if record.is_deleted:
                raise ConflictNotResolvableError(
                    error_code="RECORD_DELETED",
                    message=(
                        f"Cannot resolve conflict '{conflict.id}' because record "
                        f"'{record.id}' is deleted (tombstone at version {record.version})."
                    ),
                    details={
                        "conflict_id": conflict.id,
                        "record_id": record.id,
                        "server_version": record.version,
                        "is_deleted": True,
                    },
                )

            if record.version != conflict.server_version:
                raise StaleConflictError(
                    conflict_id=conflict.id,
                    record_id=record.id,
                    conflict_server_version=conflict.server_version,
                    current_server_version=record.version,
                )

            previous_server_version = record.version
            previous_server_payload = deepcopy(record.payload_json)
            merge_result: ThreeWayMergeResult | None = None
            winning_payload: dict[str, Any] | None = None
            default_notes = ""

            if request.strategy is ConflictResolveStrategy.LATEST_WRITE_WINS:
                if (
                    conflict.conflict_type != ConflictType.STALE_UPDATE.value
                    or conflict.client_payload_json is None
                ):
                    raise ConflictNotResolvableError(
                        error_code="UNSUPPORTED_CONFLICT_STRATEGY",
                        message=(
                            f"LATEST_WRITE_WINS only applies to STALE_UPDATE conflicts with "
                            f"an incoming payload (got conflict_type='{conflict.conflict_type}')."
                        ),
                        details={
                            "conflict_id": conflict.id,
                            "conflict_type": conflict.conflict_type,
                            "strategy": request.strategy.value,
                        },
                    )
                # Full-record LWW using server-accepted resolution order (never client clocks).
                winning_payload = deepcopy(conflict.client_payload_json)
                self._validate_payload(winning_payload)
                default_notes = (
                    "Resolved via full-record LATEST_WRITE_WINS using server-accepted order."
                )

            elif request.strategy is ConflictResolveStrategy.THREE_WAY_MERGE:
                if (
                    conflict.conflict_type != ConflictType.STALE_UPDATE.value
                    or conflict.client_payload_json is None
                ):
                    raise ConflictNotResolvableError(
                        error_code="UNSUPPORTED_CONFLICT_STRATEGY",
                        message=(
                            f"THREE_WAY_MERGE only applies to STALE_UPDATE conflicts with "
                            f"an incoming payload (got conflict_type='{conflict.conflict_type}')."
                        ),
                        details={
                            "conflict_id": conflict.id,
                            "conflict_type": conflict.conflict_type,
                            "strategy": request.strategy.value,
                        },
                    )

                base_snapshot = self._record_repo.get_version_snapshot(
                    session, record.id, conflict.base_version
                )
                base_payload = (
                    deepcopy(base_snapshot.payload_json)
                    if base_snapshot is not None
                    else (
                        deepcopy(conflict.base_payload_json)
                        if conflict.base_payload_json is not None
                        else None
                    )
                )
                if base_payload is None:
                    raise ConflictNotResolvableError(
                        error_code="MISSING_BASE_SNAPSHOT",
                        message=(
                            f"Base snapshot for record '{record.id}' version "
                            f"{conflict.base_version} is unavailable for THREE_WAY_MERGE."
                        ),
                        details={
                            "conflict_id": conflict.id,
                            "record_id": record.id,
                            "base_version": conflict.base_version,
                        },
                    )

                merge_result = three_way_merge(
                    base_payload,
                    previous_server_payload,
                    deepcopy(conflict.client_payload_json),
                )

                if merge_result.has_conflicts:
                    serialized_field_conflicts = {
                        path: fc.to_dict() for path, fc in merge_result.field_conflicts.items()
                    }
                    notes = (
                        request.resolution_notes
                        or "THREE_WAY_MERGE detected genuine same-field conflicts; "
                        "conflict remains OPEN for manual resolution."
                    )
                    self._conflict_repo.update_open_conflict_details(
                        session,
                        conflict_id=conflict.id,
                        conflicting_fields_json=merge_result.conflicting_fields,
                        resolution_notes=notes,
                    )
                    self._audit_repo.append(
                        session,
                        correlation_id=correlation_id,
                        record_id=record.id,
                        entity_type=record.entity_type,
                        client_id=request.resolved_by,
                        event_type=AuditEventType.CONFLICT_RESOLUTION_BLOCKED.value,
                        outcome=AuditOutcome.UNRESOLVED.value,
                        base_version=conflict.base_version,
                        previous_version=previous_server_version,
                        resulting_version=previous_server_version,
                        sync_seq=record.last_sync_seq,
                        conflict_id=conflict.id,
                        details_json={
                            "resolution_strategy": request.strategy.value,
                            "conflict_type": conflict.conflict_type,
                            "conflicting_fields": merge_result.conflicting_fields,
                            "field_conflicts": serialized_field_conflicts,
                        },
                        now=now,
                    )
                    http_status = status.HTTP_409_CONFLICT
                    response = ConflictResolveResponse(
                        conflict_id=conflict.id,
                        record_id=record.id,
                        conflict_type=conflict.conflict_type,
                        strategy=request.strategy,
                        status=ConflictStatus.OPEN.value,
                        previous_server_version=previous_server_version,
                        new_version=None,
                        sync_seq=None,
                        merged_payload=None,
                        conflicting_fields=merge_result.conflicting_fields,
                        field_conflicts={
                            path: FieldConflictDetail(**detail)
                            for path, detail in serialized_field_conflicts.items()
                        },
                        resolved_by=None,
                        resolved_at=None,
                    )
                else:
                    assert merge_result.merged_payload is not None
                    winning_payload = deepcopy(merge_result.merged_payload)
                    self._validate_payload(winning_payload)
                    default_notes = (
                        "Resolved via field-level THREE_WAY_MERGE without field conflicts."
                    )

            else:  # ConflictResolveStrategy.MANUAL
                assert request.merged_payload is not None
                winning_payload = deepcopy(request.merged_payload)
                default_notes = "Resolved manually with an explicit merged payload."

            if winning_payload is not None:
                new_version = previous_server_version + 1
                notes = request.resolution_notes or default_notes

                updated = self._record_repo.update_guarded(
                    session,
                    record_id=record.id,
                    expected_version=previous_server_version,
                    new_version=new_version,
                    payload_json=winning_payload,
                    client_id=request.resolved_by,
                    now=now,
                )
                if not updated:
                    raise ConcurrentWriteError(
                        f"Concurrent modification prevented resolving conflict '{conflict.id}'."
                    )

                marked = self._conflict_repo.mark_resolved_guarded(
                    session,
                    conflict_id=conflict.id,
                    expected_status=ConflictStatus.OPEN.value,
                    new_status=ConflictStatus.RESOLVED.value,
                    resolution_strategy=request.strategy.value,
                    resulting_version=new_version,
                    resolved_payload_json=winning_payload,
                    resolution_notes=notes,
                    resolved_by=request.resolved_by,
                    resolved_at=now,
                )
                if not marked:
                    raise ConflictAlreadyResolvedError(
                        conflict_id=conflict.id,
                        current_status=ConflictStatus.RESOLVED.value,
                    )

                change = self._changelog_repo.append(
                    session,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    version=new_version,
                    operation_type=OperationType.UPDATE.value,
                    payload_json=winning_payload,
                    is_deleted=False,
                    client_id=request.resolved_by,
                    now=now,
                )
                self._record_repo.set_last_sync_seq(
                    session, record_id=record.id, sync_seq=change.sync_seq
                )
                self._record_repo.create_version_snapshot(
                    session,
                    record_id=record.id,
                    version=new_version,
                    payload_json=winning_payload,
                    is_deleted=False,
                    operation_type=OperationType.UPDATE.value,
                    client_id=request.resolved_by,
                    sync_seq=change.sync_seq,
                    now=now,
                )

                audit_details: dict[str, Any] = {
                    "resolution_strategy": request.strategy.value,
                    "conflict_type": conflict.conflict_type,
                    "original_client_id": conflict.client_id,
                    "resolved_by": request.resolved_by,
                    "before_payload": previous_server_payload,
                    "incoming_payload": deepcopy(conflict.client_payload_json),
                    "after_payload": deepcopy(winning_payload),
                    "resolution_notes": notes,
                }
                if merge_result is not None:
                    audit_details["applied_client_fields"] = merge_result.applied_client_fields
                    audit_details["preserved_server_fields"] = merge_result.preserved_server_fields
                    audit_details["convergent_fields"] = merge_result.convergent_fields

                event_type = (
                    AuditEventType.CONFLICT_MANUALLY_RESOLVED.value
                    if request.strategy is ConflictResolveStrategy.MANUAL
                    else AuditEventType.CONFLICT_RESOLVED.value
                )
                outcome = (
                    AuditOutcome.MANUALLY_RESOLVED.value
                    if request.strategy is ConflictResolveStrategy.MANUAL
                    else AuditOutcome.RESOLVED.value
                )

                self._audit_repo.append(
                    session,
                    correlation_id=correlation_id,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    client_id=request.resolved_by,
                    event_type=event_type,
                    outcome=outcome,
                    base_version=conflict.base_version,
                    previous_version=previous_server_version,
                    resulting_version=new_version,
                    sync_seq=change.sync_seq,
                    conflict_id=conflict.id,
                    details_json=audit_details,
                    now=now,
                )

                http_status = status.HTTP_200_OK
                response = ConflictResolveResponse(
                    conflict_id=conflict.id,
                    record_id=record.id,
                    conflict_type=conflict.conflict_type,
                    strategy=request.strategy,
                    status=ConflictStatus.RESOLVED.value,
                    previous_server_version=previous_server_version,
                    new_version=new_version,
                    sync_seq=change.sync_seq,
                    merged_payload=deepcopy(winning_payload),
                    conflicting_fields=[],
                    field_conflicts=None,
                    resolved_by=request.resolved_by,
                    resolved_at=now,
                )

        assert response is not None
        return http_status, response
