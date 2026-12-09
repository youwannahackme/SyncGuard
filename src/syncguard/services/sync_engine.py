"""Centralized core record synchronization service with transactional idempotency."""

from __future__ import annotations

import json
import uuid
from copy import deepcopy
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import status
from fastapi.encoders import jsonable_encoder
from sqlalchemy.orm import Session

from syncguard.config import Settings
from syncguard.db.base import utc_now
from syncguard.db.models import Record
from syncguard.db.session import DatabaseManager
from syncguard.domain.hashing import compute_request_hash
from syncguard.errors import (
    ClientInactiveError,
    ClientNotFoundError,
    ConcurrentWriteError,
    ConflictDetectedError,
    IdempotencyPayloadMismatchError,
    InvalidBaseVersionError,
    InvalidPayloadError,
    RecordDeletedError,
    RecordNotFoundError,
)
from syncguard.repositories.audit_repo import AuditRepository
from syncguard.repositories.changelog_repo import ChangeLogRepository
from syncguard.repositories.client_repo import ClientRepository
from syncguard.repositories.conflict_repo import ConflictRepository
from syncguard.repositories.idempotency_repo import IdempotencyRepository
from syncguard.repositories.record_repo import RecordRepository
from syncguard.schemas.common import (
    AuditEventType,
    AuditOutcome,
    ConflictStatus,
    ConflictType,
    OperationType,
    ResolutionStrategy,
)
from syncguard.schemas.record import (
    RecordCreateRequest,
    RecordDeleteRequest,
    RecordListResponse,
    RecordResponse,
    RecordUpdateRequest,
)


@dataclass(frozen=True)
class MutationResult:
    """Result envelope carrying the RecordResponse, HTTP status, and replay flag."""

    record: RecordResponse
    http_status: int
    replayed: bool = False


def _compute_differing_fields(
    server_payload: dict[str, Any] | None,
    client_payload: dict[str, Any] | None,
) -> list[str]:
    """Return sorted top-level keys that differ between server and incoming payloads."""
    left = server_payload or {}
    right = client_payload or {}
    all_keys = set(left.keys()) | set(right.keys())
    return sorted(
        key
        for key in all_keys
        if left.get(key) != right.get(key) or (key in left) != (key in right)
    )


def _format_utc_iso(dt: datetime | None) -> str | None:
    if dt is None:
        return None
    normalized = dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)
    return normalized.isoformat()


def _as_utc(dt: datetime) -> datetime:
    return dt.replace(tzinfo=UTC) if dt.tzinfo is None else dt.astimezone(UTC)


def _normalize_idempotency_key(idempotency_key: str | None) -> str | None:
    if idempotency_key is None:
        return None
    cleaned = idempotency_key.strip()
    if not cleaned:
        raise InvalidPayloadError("Idempotency-Key header must not be empty or whitespace.")
    if len(cleaned) > 255:
        raise InvalidPayloadError("Idempotency-Key must not exceed 255 characters.")
    return cleaned


class SyncEngineService:
    """Authoritative orchestrator for versioned CREATE, UPDATE, DELETE, and reads."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        settings: Settings,
        *,
        record_repo: RecordRepository | None = None,
        changelog_repo: ChangeLogRepository | None = None,
        conflict_repo: ConflictRepository | None = None,
        audit_repo: AuditRepository | None = None,
        idempotency_repo: IdempotencyRepository | None = None,
        client_repo: ClientRepository | None = None,
    ) -> None:
        self._db = db_manager
        self._settings = settings
        self._record_repo = record_repo or RecordRepository()
        self._changelog_repo = changelog_repo or ChangeLogRepository()
        self._conflict_repo = conflict_repo or ConflictRepository()
        self._audit_repo = audit_repo or AuditRepository()
        self._idempotency_repo = idempotency_repo or IdempotencyRepository()
        self._client_repo = client_repo or ClientRepository()

    def _validate_payload(self, payload: dict[str, Any]) -> None:
        """Ensure payload is strictly JSON-serializable and within configured size bounds."""
        try:
            encoded = json.dumps(payload, allow_nan=False, separators=(",", ":")).encode("utf-8")
        except (TypeError, ValueError) as exc:
            raise InvalidPayloadError(
                "Payload must be a valid JSON object without NaN or Infinity values."
            ) from exc

        byte_len = len(encoded)
        if byte_len > self._settings.max_payload_bytes:
            raise InvalidPayloadError(
                f"Payload size ({byte_len} bytes) exceeds maximum allowed "
                f"({self._settings.max_payload_bytes} bytes).",
                details={
                    "payload_bytes": byte_len,
                    "max_payload_bytes": self._settings.max_payload_bytes,
                },
            )

    def _enforce_active_client_in_tx(self, session: Session, client_id: str) -> None:
        """Verify that a client is registered and active inside the write transaction."""
        client = self._client_repo.get_by_id(session, client_id)
        if client is None:
            raise ClientNotFoundError(client_id)
        if not client.is_active:
            raise ClientInactiveError(client_id)

    def _lookup_idempotency_in_tx(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str,
        request_hash: str,
        now: datetime,
    ) -> tuple[MutationResult | None, ConflictDetectedError | None]:
        """Check for an existing unexpired idempotency record inside the active transaction."""
        existing = self._idempotency_repo.get(
            session, client_id=client_id, idempotency_key=idempotency_key
        )
        if existing is None:
            return None, None

        if _as_utc(existing.expires_at) <= now:
            self._idempotency_repo.delete_key(
                session, client_id=client_id, idempotency_key=idempotency_key
            )
            return None, None

        if existing.request_hash != request_hash:
            raise IdempotencyPayloadMismatchError(
                client_id=client_id,
                idempotency_key=idempotency_key,
            )

        stored_body = existing.response_body_json
        if existing.http_status == status.HTTP_409_CONFLICT:
            return None, ConflictDetectedError(
                error_code=str(stored_body["error_code"]),
                message=str(stored_body["message"]),
                details=deepcopy(stored_body.get("details") or {}),
                is_idempotent_replay=True,
            )

        replayed_record = RecordResponse.model_validate(stored_body)
        return (
            MutationResult(
                record=replayed_record,
                http_status=existing.http_status,
                replayed=True,
            ),
            None,
        )

    def _store_idempotency_success_in_tx(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str | None,
        request_hash: str | None,
        http_status: int,
        record_response: RecordResponse,
        now: datetime,
    ) -> None:
        if idempotency_key is None or request_hash is None:
            return
        self._idempotency_repo.create(
            session,
            client_id=client_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            http_status=http_status,
            response_body_json=jsonable_encoder(record_response.model_dump(mode="json")),
            now=now,
            expires_at=now + timedelta(hours=self._settings.idempotency_ttl_hours),
        )

    def _store_idempotency_conflict_in_tx(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str | None,
        request_hash: str | None,
        conflict_error: ConflictDetectedError,
        now: datetime,
    ) -> None:
        if idempotency_key is None or request_hash is None:
            return
        self._idempotency_repo.create(
            session,
            client_id=client_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            http_status=conflict_error.status_code,
            response_body_json=jsonable_encoder(
                {
                    "error_code": conflict_error.error_code,
                    "message": conflict_error.message,
                    "details": conflict_error.details,
                }
            ),
            now=now,
            expires_at=now + timedelta(hours=self._settings.idempotency_ttl_hours),
        )

    def _record_conflict_in_tx(
        self,
        session: Session,
        *,
        record: Record,
        conflict_type: ConflictType,
        error_code: str,
        message: str,
        client_id: str,
        base_version: int,
        client_payload: dict[str, Any] | None,
        resolution_notes: str,
        correlation_id: str | None,
        idempotency_key: str | None,
        now: datetime,
    ) -> ConflictDetectedError:
        """Persist conflict and audit records inside the active transaction.

        Returns the exception object instead of raising it so the caller exits
        `write_transaction()` cleanly and commits the conflict before raising.
        """
        base_payload: dict[str, Any] | None = None
        if base_version >= 1:
            base_snapshot = self._record_repo.get_version_snapshot(session, record.id, base_version)
            if base_snapshot is not None:
                base_payload = deepcopy(base_snapshot.payload_json)

        conflicting_fields = (
            _compute_differing_fields(record.payload_json, client_payload)
            if client_payload is not None
            else []
        )

        conflict = self._conflict_repo.create(
            session,
            record_id=record.id,
            conflict_type=conflict_type.value,
            status=ConflictStatus.OPEN.value,
            resolution_strategy=ResolutionStrategy.OPTIMISTIC_REJECT.value,
            client_id=client_id,
            base_version=base_version,
            server_version=record.version,
            base_payload_json=base_payload,
            server_payload_json=deepcopy(record.payload_json),
            client_payload_json=deepcopy(client_payload) if client_payload is not None else None,
            conflicting_fields_json=conflicting_fields,
            resolution_notes=resolution_notes,
            now=now,
        )

        self._audit_repo.append(
            session,
            correlation_id=correlation_id,
            record_id=record.id,
            entity_type=record.entity_type,
            client_id=client_id,
            idempotency_key=idempotency_key,
            event_type=AuditEventType.CONFLICT_DETECTED.value,
            outcome=AuditOutcome.REJECTED.value,
            base_version=base_version,
            previous_version=record.version,
            resulting_version=record.version,
            sync_seq=record.last_sync_seq,
            conflict_id=conflict.id,
            details_json={
                "conflict_type": conflict_type.value,
                "resolution_strategy": ResolutionStrategy.OPTIMISTIC_REJECT.value,
                "server_is_deleted": record.is_deleted,
                "server_payload": deepcopy(record.payload_json),
                "incoming_payload": deepcopy(client_payload)
                if client_payload is not None
                else None,
                "conflicting_fields": conflicting_fields,
            },
            now=now,
        )

        return ConflictDetectedError(
            error_code=error_code,
            message=message,
            details={
                "conflict_id": conflict.id,
                "conflict_type": conflict_type.value,
                "status": conflict.status,
                "record_id": record.id,
                "base_version": base_version,
                "server_version": record.version,
                "server_is_deleted": record.is_deleted,
                "server_payload": deepcopy(record.payload_json),
                "incoming_payload": deepcopy(client_payload)
                if client_payload is not None
                else None,
                "conflicting_fields": conflicting_fields,
            },
        )

    def create_record_idempotent(
        self,
        request: RecordCreateRequest,
        *,
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
        require_active_client: bool = False,
    ) -> MutationResult:
        """Create a version-1 record atomically with optional client-scoped idempotency."""
        self._validate_payload(request.payload)
        clean_key = _normalize_idempotency_key(idempotency_key)
        request_hash = (
            compute_request_hash(
                {
                    "operation_type": OperationType.CREATE.value,
                    "record_id": request.id,
                    "entity_type": request.entity_type,
                    "payload": request.payload,
                }
            )
            if clean_key is not None
            else None
        )
        now = utc_now()

        conflict_error: ConflictDetectedError | None = None
        result: MutationResult | None = None

        with self._db.write_transaction() as session:
            if require_active_client:
                self._enforce_active_client_in_tx(session, request.client_id)

            if clean_key is not None and request_hash is not None:
                replayed, replayed_conflict = self._lookup_idempotency_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    now=now,
                )
                if replayed is not None:
                    return replayed
                if replayed_conflict is not None:
                    raise replayed_conflict

            record_id = request.id or str(uuid.uuid4())
            existing = self._record_repo.get_by_id(session, record_id)
            if existing is not None:
                conflict_error = self._record_conflict_in_tx(
                    session,
                    record=existing,
                    conflict_type=ConflictType.CREATE_COLLISION,
                    error_code="DUPLICATE_RECORD_ID",
                    message=(f"Record '{record_id}' already exists at version {existing.version}."),
                    client_id=request.client_id,
                    base_version=0,
                    client_payload=request.payload,
                    resolution_notes="Duplicate record ID submitted during CREATE.",
                    correlation_id=correlation_id,
                    idempotency_key=clean_key,
                    now=now,
                )
                self._store_idempotency_conflict_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    conflict_error=conflict_error,
                    now=now,
                )
            else:
                record = self._record_repo.create(
                    session,
                    record_id=record_id,
                    entity_type=request.entity_type,
                    payload_json=request.payload,
                    client_id=request.client_id,
                    now=now,
                )
                change = self._changelog_repo.append(
                    session,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    version=1,
                    operation_type=OperationType.CREATE.value,
                    payload_json=request.payload,
                    is_deleted=False,
                    client_id=request.client_id,
                    now=now,
                )
                self._record_repo.set_last_sync_seq(
                    session, record_id=record.id, sync_seq=change.sync_seq
                )
                self._record_repo.create_version_snapshot(
                    session,
                    record_id=record.id,
                    version=1,
                    payload_json=request.payload,
                    is_deleted=False,
                    operation_type=OperationType.CREATE.value,
                    client_id=request.client_id,
                    sync_seq=change.sync_seq,
                    now=now,
                )
                self._audit_repo.append(
                    session,
                    correlation_id=correlation_id,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    event_type=AuditEventType.RECORD_CREATED.value,
                    outcome=AuditOutcome.APPLIED.value,
                    base_version=0,
                    previous_version=None,
                    resulting_version=1,
                    sync_seq=change.sync_seq,
                    details_json={"after_payload": deepcopy(request.payload)},
                    now=now,
                )
                session.refresh(record)
                record_dto = RecordResponse.from_orm_record(record)
                self._store_idempotency_success_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    http_status=status.HTTP_201_CREATED,
                    record_response=record_dto,
                    now=now,
                )
                result = MutationResult(
                    record=record_dto,
                    http_status=status.HTTP_201_CREATED,
                    replayed=False,
                )

        if conflict_error is not None:
            raise conflict_error
        assert result is not None
        return result

    def create_record(
        self,
        request: RecordCreateRequest,
        *,
        correlation_id: str | None = None,
    ) -> RecordResponse:
        """Create a version-1 record atomically or persist a create-collision conflict."""
        return self.create_record_idempotent(request, correlation_id=correlation_id).record

    def get_record(self, record_id: str, *, include_deleted: bool = False) -> RecordResponse:
        """Retrieve a single record using an independent read session."""
        session = self._db.session_factory()
        try:
            record = self._record_repo.get_by_id(session, record_id)
            if record is None:
                raise RecordNotFoundError(record_id)
            if record.is_deleted and not include_deleted:
                raise RecordDeletedError(
                    record_id=record.id,
                    version=record.version,
                    last_sync_seq=record.last_sync_seq,
                    deleted_at=_format_utc_iso(record.deleted_at),
                    deleted_by=record.deleted_by,
                )
            return RecordResponse.from_orm_record(record)
        finally:
            session.close()

    def list_records(
        self,
        *,
        entity_type: str | None = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> RecordListResponse:
        """List records with optional entity filtering, tombstone flag, and pagination."""
        session = self._db.session_factory()
        try:
            records, total = self._record_repo.list_records(
                session,
                entity_type=entity_type,
                include_deleted=include_deleted,
                limit=limit,
                offset=offset,
            )
            items = [RecordResponse.from_orm_record(item) for item in records]
            return RecordListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
                has_more=(offset + len(items)) < total,
            )
        finally:
            session.close()

    def update_record_idempotent(
        self,
        record_id: str,
        request: RecordUpdateRequest,
        *,
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
        require_active_client: bool = False,
    ) -> MutationResult:
        """Apply a version-guarded UPDATE atomically with optional idempotency."""
        self._validate_payload(request.payload)
        clean_key = _normalize_idempotency_key(idempotency_key)
        request_hash = (
            compute_request_hash(
                {
                    "operation_type": OperationType.UPDATE.value,
                    "record_id": record_id,
                    "base_version": request.base_version,
                    "payload": request.payload,
                }
            )
            if clean_key is not None
            else None
        )
        now = utc_now()

        conflict_error: ConflictDetectedError | None = None
        result: MutationResult | None = None

        with self._db.write_transaction() as session:
            if require_active_client:
                self._enforce_active_client_in_tx(session, request.client_id)

            if clean_key is not None and request_hash is not None:
                replayed, replayed_conflict = self._lookup_idempotency_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    now=now,
                )
                if replayed is not None:
                    return replayed
                if replayed_conflict is not None:
                    raise replayed_conflict

            record = self._record_repo.get_by_id(session, record_id)
            if record is None:
                raise RecordNotFoundError(record_id)

            if request.base_version > record.version:
                raise InvalidBaseVersionError(
                    record_id=record.id,
                    base_version=request.base_version,
                    current_version=record.version,
                )

            if record.is_deleted:
                conflict_error = self._record_conflict_in_tx(
                    session,
                    record=record,
                    conflict_type=ConflictType.UPDATE_ON_DELETED,
                    error_code="UPDATE_ON_DELETED",
                    message=(
                        f"Cannot update deleted record '{record.id}' "
                        f"(tombstone at version {record.version})."
                    ),
                    client_id=request.client_id,
                    base_version=request.base_version,
                    client_payload=request.payload,
                    resolution_notes="Update attempted against a tombstoned record.",
                    correlation_id=correlation_id,
                    idempotency_key=clean_key,
                    now=now,
                )
                self._store_idempotency_conflict_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    conflict_error=conflict_error,
                    now=now,
                )
            elif request.base_version < record.version:
                conflict_error = self._record_conflict_in_tx(
                    session,
                    record=record,
                    conflict_type=ConflictType.STALE_UPDATE,
                    error_code="STALE_UPDATE",
                    message=(
                        f"Stale update for record '{record.id}': client base_version "
                        f"{request.base_version} is behind server version {record.version}."
                    ),
                    client_id=request.client_id,
                    base_version=request.base_version,
                    client_payload=request.payload,
                    resolution_notes="Stale update rejected; conflict preserved for review.",
                    correlation_id=correlation_id,
                    idempotency_key=clean_key,
                    now=now,
                )
                self._store_idempotency_conflict_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    conflict_error=conflict_error,
                    now=now,
                )
            else:
                before_payload = deepcopy(record.payload_json)
                new_version = record.version + 1
                updated = self._record_repo.update_guarded(
                    session,
                    record_id=record.id,
                    expected_version=request.base_version,
                    new_version=new_version,
                    payload_json=request.payload,
                    client_id=request.client_id,
                    now=now,
                )
                if not updated:
                    raise ConcurrentWriteError(
                        f"Concurrent modification detected while updating record '{record.id}'."
                    )

                change = self._changelog_repo.append(
                    session,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    version=new_version,
                    operation_type=OperationType.UPDATE.value,
                    payload_json=request.payload,
                    is_deleted=False,
                    client_id=request.client_id,
                    now=now,
                )
                self._record_repo.set_last_sync_seq(
                    session, record_id=record.id, sync_seq=change.sync_seq
                )
                self._record_repo.create_version_snapshot(
                    session,
                    record_id=record.id,
                    version=new_version,
                    payload_json=request.payload,
                    is_deleted=False,
                    operation_type=OperationType.UPDATE.value,
                    client_id=request.client_id,
                    sync_seq=change.sync_seq,
                    now=now,
                )
                self._audit_repo.append(
                    session,
                    correlation_id=correlation_id,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    event_type=AuditEventType.RECORD_UPDATED.value,
                    outcome=AuditOutcome.APPLIED.value,
                    base_version=request.base_version,
                    previous_version=request.base_version,
                    resulting_version=new_version,
                    sync_seq=change.sync_seq,
                    details_json={
                        "before_payload": before_payload,
                        "after_payload": deepcopy(request.payload),
                    },
                    now=now,
                )
                session.refresh(record)
                record_dto = RecordResponse.from_orm_record(record)
                self._store_idempotency_success_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    http_status=status.HTTP_200_OK,
                    record_response=record_dto,
                    now=now,
                )
                result = MutationResult(
                    record=record_dto,
                    http_status=status.HTTP_200_OK,
                    replayed=False,
                )

        if conflict_error is not None:
            raise conflict_error
        assert result is not None
        return result

    def update_record(
        self,
        record_id: str,
        request: RecordUpdateRequest,
        *,
        correlation_id: str | None = None,
    ) -> RecordResponse:
        """Apply a version-guarded UPDATE atomically or commit a conflict before 409."""
        return self.update_record_idempotent(
            record_id, request, correlation_id=correlation_id
        ).record

    def delete_record_idempotent(
        self,
        record_id: str,
        request: RecordDeleteRequest,
        *,
        correlation_id: str | None = None,
        idempotency_key: str | None = None,
        require_active_client: bool = False,
    ) -> MutationResult:
        """Soft-delete a record as a versioned tombstone with optional idempotency."""
        clean_key = _normalize_idempotency_key(idempotency_key)
        request_hash = (
            compute_request_hash(
                {
                    "operation_type": OperationType.DELETE.value,
                    "record_id": record_id,
                    "base_version": request.base_version,
                }
            )
            if clean_key is not None
            else None
        )
        now = utc_now()

        conflict_error: ConflictDetectedError | None = None
        result: MutationResult | None = None

        with self._db.write_transaction() as session:
            if require_active_client:
                self._enforce_active_client_in_tx(session, request.client_id)

            if clean_key is not None and request_hash is not None:
                replayed, replayed_conflict = self._lookup_idempotency_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    now=now,
                )
                if replayed is not None:
                    return replayed
                if replayed_conflict is not None:
                    raise replayed_conflict

            record = self._record_repo.get_by_id(session, record_id)
            if record is None:
                raise RecordNotFoundError(record_id)

            if request.base_version > record.version:
                raise InvalidBaseVersionError(
                    record_id=record.id,
                    base_version=request.base_version,
                    current_version=record.version,
                )

            if record.is_deleted:
                if request.base_version < record.version:
                    conflict_error = self._record_conflict_in_tx(
                        session,
                        record=record,
                        conflict_type=ConflictType.CONCURRENT_DELETE,
                        error_code="CONCURRENT_DELETE",
                        message=(
                            f"Stale delete for already-deleted record '{record.id}': "
                            f"base_version {request.base_version} is behind tombstone "
                            f"version {record.version}."
                        ),
                        client_id=request.client_id,
                        base_version=request.base_version,
                        client_payload=None,
                        resolution_notes="Stale delete received for an existing tombstone.",
                        correlation_id=correlation_id,
                        idempotency_key=clean_key,
                        now=now,
                    )
                    self._store_idempotency_conflict_in_tx(
                        session,
                        client_id=request.client_id,
                        idempotency_key=clean_key,
                        request_hash=request_hash,
                        conflict_error=conflict_error,
                        now=now,
                    )
                else:
                    raise RecordDeletedError(
                        record_id=record.id,
                        version=record.version,
                        last_sync_seq=record.last_sync_seq,
                        deleted_at=_format_utc_iso(record.deleted_at),
                        deleted_by=record.deleted_by,
                        error_code="RECORD_ALREADY_DELETED",
                        message=(
                            f"Record '{record.id}' is already deleted at version {record.version}."
                        ),
                    )
            elif request.base_version < record.version:
                conflict_error = self._record_conflict_in_tx(
                    session,
                    record=record,
                    conflict_type=ConflictType.DELETE_ON_UPDATED,
                    error_code="DELETE_ON_UPDATED",
                    message=(
                        f"Stale delete for record '{record.id}': client base_version "
                        f"{request.base_version} is behind server version {record.version}."
                    ),
                    client_id=request.client_id,
                    base_version=request.base_version,
                    client_payload=None,
                    resolution_notes="Stale delete rejected because a newer active version exists.",
                    correlation_id=correlation_id,
                    idempotency_key=clean_key,
                    now=now,
                )
                self._store_idempotency_conflict_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    conflict_error=conflict_error,
                    now=now,
                )
            else:
                before_payload = deepcopy(record.payload_json)
                new_version = record.version + 1
                deleted = self._record_repo.soft_delete_guarded(
                    session,
                    record_id=record.id,
                    expected_version=request.base_version,
                    new_version=new_version,
                    client_id=request.client_id,
                    now=now,
                )
                if not deleted:
                    raise ConcurrentWriteError(
                        f"Concurrent modification detected while deleting record '{record.id}'."
                    )

                change = self._changelog_repo.append(
                    session,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    version=new_version,
                    operation_type=OperationType.DELETE.value,
                    payload_json=before_payload,
                    is_deleted=True,
                    client_id=request.client_id,
                    now=now,
                )
                self._record_repo.set_last_sync_seq(
                    session, record_id=record.id, sync_seq=change.sync_seq
                )
                self._record_repo.create_version_snapshot(
                    session,
                    record_id=record.id,
                    version=new_version,
                    payload_json=before_payload,
                    is_deleted=True,
                    operation_type=OperationType.DELETE.value,
                    client_id=request.client_id,
                    sync_seq=change.sync_seq,
                    now=now,
                )
                self._audit_repo.append(
                    session,
                    correlation_id=correlation_id,
                    record_id=record.id,
                    entity_type=record.entity_type,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    event_type=AuditEventType.RECORD_DELETED.value,
                    outcome=AuditOutcome.APPLIED.value,
                    base_version=request.base_version,
                    previous_version=request.base_version,
                    resulting_version=new_version,
                    sync_seq=change.sync_seq,
                    details_json={
                        "before_payload": before_payload,
                        "deleted_at": now.isoformat(),
                    },
                    now=now,
                )
                session.refresh(record)
                record_dto = RecordResponse.from_orm_record(record)
                self._store_idempotency_success_in_tx(
                    session,
                    client_id=request.client_id,
                    idempotency_key=clean_key,
                    request_hash=request_hash,
                    http_status=status.HTTP_200_OK,
                    record_response=record_dto,
                    now=now,
                )
                result = MutationResult(
                    record=record_dto,
                    http_status=status.HTTP_200_OK,
                    replayed=False,
                )

        if conflict_error is not None:
            raise conflict_error
        assert result is not None
        return result

    def delete_record(
        self,
        record_id: str,
        request: RecordDeleteRequest,
        *,
        correlation_id: str | None = None,
    ) -> RecordResponse:
        """Soft-delete a record as a versioned tombstone or commit a conflict before 409."""
        return self.delete_record_idempotent(
            record_id, request, correlation_id=correlation_id
        ).record
