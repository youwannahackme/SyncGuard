"""Incremental pull, bounded acknowledgement, and batch push synchronization service."""

from __future__ import annotations

from fastapi import status
from fastapi.encoders import jsonable_encoder
from pydantic import ValidationError

from syncguard.config import Settings
from syncguard.db.base import utc_now
from syncguard.db.session import DatabaseManager
from syncguard.errors import (
    AckBeyondOfferedError,
    BackwardAckError,
    ClientInactiveError,
    ClientNotFoundError,
    ConcurrentWriteError,
    ConflictDetectedError,
    IdempotencyPayloadMismatchError,
    InvalidFilterError,
    InvalidSyncCursorError,
    SyncGuardError,
)
from syncguard.repositories.audit_repo import AuditRepository
from syncguard.repositories.changelog_repo import ChangeLogRepository
from syncguard.repositories.client_repo import ClientRepository
from syncguard.schemas.common import AuditEventType, AuditOutcome, OperationType
from syncguard.schemas.record import (
    RecordCreateRequest,
    RecordDeleteRequest,
    RecordUpdateRequest,
    _ensure_utc,
    _normalize_non_empty_identifier,
)
from syncguard.schemas.sync import (
    PushItemStatus,
    SyncAckRequest,
    SyncAckResponse,
    SyncChangeItem,
    SyncPullResponse,
    SyncPushOperation,
    SyncPushOperationResult,
    SyncPushRequest,
    SyncPushResponse,
)
from syncguard.services.sync_engine import SyncEngineService


class SyncProtocolService:
    """Implements SyncGuard's pull, ack, and push synchronization protocol."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        settings: Settings,
        sync_engine: SyncEngineService,
        *,
        client_repo: ClientRepository | None = None,
        changelog_repo: ChangeLogRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self._db = db_manager
        self._settings = settings
        self._sync_engine = sync_engine
        self._client_repo = client_repo or ClientRepository()
        self._changelog_repo = changelog_repo or ChangeLogRepository()
        self._audit_repo = audit_repo or AuditRepository()

    def pull(
        self,
        *,
        client_id: str,
        cursor: int | None = None,
        limit: int | None = None,
    ) -> SyncPullResponse:
        """Deliver ordered incremental changes using a consistent SQLite WAL snapshot.

        Guarantees:
        - Never advances `last_synced_seq` (pull is never acknowledgement).
        - Updates `last_offered_seq` monotonically ONLY to the highest sequence actually
          delivered in this response (empty pages never advance `last_offered_seq`).
        - Rejects cursors beyond `last_offered_seq` so clients cannot skip unoffered changes.
        """
        try:
            clean_client_id = _normalize_non_empty_identifier(client_id, "client_id")
        except ValueError as exc:
            raise InvalidFilterError(str(exc)) from exc

        effective_limit = self._settings.default_pull_limit if limit is None else limit
        if effective_limit < 1 or effective_limit > self._settings.max_pull_limit:
            raise InvalidFilterError(
                f"limit must be between 1 and {self._settings.max_pull_limit}.",
                details={"limit": effective_limit, "max_limit": self._settings.max_pull_limit},
            )

        if cursor is not None and cursor < 0:
            raise InvalidSyncCursorError(
                client_id=clean_client_id,
                cursor=cursor,
                last_offered_seq=0,
                message="Sync cursor must be a non-negative integer.",
            )

        # Phase 1: Single consistent read snapshot across sync_clients + change_log
        session = self._db.session_factory()
        try:
            client = self._client_repo.get_by_id(session, clean_client_id)
            if client is None:
                raise ClientNotFoundError(clean_client_id)
            if not client.is_active:
                raise ClientInactiveError(clean_client_id)

            start_cursor = client.last_synced_seq if cursor is None else cursor
            if start_cursor > client.last_offered_seq:
                raise InvalidSyncCursorError(
                    client_id=clean_client_id,
                    cursor=start_cursor,
                    last_offered_seq=client.last_offered_seq,
                )

            rows, has_more = self._changelog_repo.list_after_seq(
                session, after_seq=start_cursor, limit=effective_limit
            )
            changes = [SyncChangeItem.from_orm_change(row) for row in rows]
            current_synced_seq = client.last_synced_seq
            current_offered_seq = client.last_offered_seq
        finally:
            session.close()

        # Phase 2: Advance last_offered_seq ONLY if changes were actually delivered
        if not changes:
            return SyncPullResponse(
                client_id=clean_client_id,
                cursor=start_cursor,
                next_cursor=start_cursor,
                highest_delivered_seq=None,
                has_more=False,
                last_synced_seq=current_synced_seq,
                last_offered_seq=current_offered_seq,
                changes=[],
            )

        highest_delivered_seq = changes[-1].sync_seq
        effective_offered_seq = current_offered_seq
        effective_synced_seq = current_synced_seq

        if highest_delivered_seq > current_offered_seq:
            now = utc_now()
            with self._db.write_transaction() as write_session:
                fresh_client = self._client_repo.get_by_id(write_session, clean_client_id)
                if fresh_client is None:
                    raise ClientNotFoundError(clean_client_id)
                if not fresh_client.is_active:
                    raise ClientInactiveError(clean_client_id)

                self._client_repo.advance_offered_seq_monotonic(
                    write_session,
                    client_id=clean_client_id,
                    offered_seq=highest_delivered_seq,
                    now=now,
                )
                write_session.refresh(fresh_client)
                effective_offered_seq = fresh_client.last_offered_seq
                effective_synced_seq = fresh_client.last_synced_seq

        return SyncPullResponse(
            client_id=clean_client_id,
            cursor=start_cursor,
            next_cursor=highest_delivered_seq,
            highest_delivered_seq=highest_delivered_seq,
            has_more=has_more,
            last_synced_seq=effective_synced_seq,
            last_offered_seq=effective_offered_seq,
            changes=changes,
        )

    def acknowledge(
        self,
        request: SyncAckRequest,
        *,
        correlation_id: str | None = None,
    ) -> SyncAckResponse:
        """Atomically advance last_synced_seq up to (and never beyond) last_offered_seq."""
        now = utc_now()
        with self._db.write_transaction() as session:
            client = self._client_repo.get_by_id(session, request.client_id)
            if client is None:
                raise ClientNotFoundError(request.client_id)
            if not client.is_active:
                raise ClientInactiveError(request.client_id)

            if request.ack_seq > client.last_offered_seq:
                raise AckBeyondOfferedError(
                    client_id=client.client_id,
                    ack_seq=request.ack_seq,
                    last_offered_seq=client.last_offered_seq,
                    last_synced_seq=client.last_synced_seq,
                )

            if request.ack_seq < client.last_synced_seq:
                raise BackwardAckError(
                    client_id=client.client_id,
                    ack_seq=request.ack_seq,
                    last_synced_seq=client.last_synced_seq,
                    last_offered_seq=client.last_offered_seq,
                )

            if request.ack_seq == client.last_synced_seq:
                return SyncAckResponse(
                    client_id=client.client_id,
                    previous_synced_seq=client.last_synced_seq,
                    last_synced_seq=client.last_synced_seq,
                    last_offered_seq=client.last_offered_seq,
                    last_synced_at=_ensure_utc(client.last_synced_at),
                    advanced=False,
                )

            previous_synced = client.last_synced_seq
            updated = self._client_repo.advance_synced_seq_guarded(
                session,
                client_id=client.client_id,
                ack_seq=request.ack_seq,
                now=now,
            )
            if not updated:
                raise ConcurrentWriteError(
                    "Concurrent acknowledgement prevented advancing cursor for "
                    f"'{client.client_id}'."
                )

            self._audit_repo.append(
                session,
                correlation_id=correlation_id,
                record_id=None,
                entity_type=None,
                client_id=client.client_id,
                event_type=AuditEventType.SYNC_ACKED.value,
                outcome=AuditOutcome.ACKED.value,
                sync_seq=request.ack_seq,
                details_json={
                    "previous_synced_seq": previous_synced,
                    "ack_seq": request.ack_seq,
                    "last_offered_seq": client.last_offered_seq,
                },
                now=now,
            )
            session.refresh(client)
            return SyncAckResponse(
                client_id=client.client_id,
                previous_synced_seq=previous_synced,
                last_synced_seq=client.last_synced_seq,
                last_offered_seq=client.last_offered_seq,
                last_synced_at=_ensure_utc(client.last_synced_at),
                advanced=True,
            )

    def _execute_single_push_operation(
        self,
        *,
        client_id: str,
        op: SyncPushOperation,
        correlation_id: str | None,
    ) -> SyncPushOperationResult:
        """Validate and execute one push operation independently via SyncEngineService."""
        try:
            if op.operation_type is OperationType.CREATE:
                if op.base_version is not None:
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=op.record_id,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="CREATE operations must not specify base_version.",
                    )
                if not isinstance(op.payload, dict):
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=op.record_id,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="CREATE operations require a JSON object payload.",
                    )
                if op.entity_type is None:
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=op.record_id,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="CREATE operations require entity_type.",
                    )
                create_req = RecordCreateRequest(
                    id=op.record_id,
                    entity_type=op.entity_type,
                    client_id=client_id,
                    payload=op.payload,
                )
                mutation = self._sync_engine.create_record_idempotent(
                    create_req,
                    correlation_id=correlation_id,
                    idempotency_key=op.operation_id,
                    require_active_client=True,
                )
            elif op.operation_type is OperationType.UPDATE:
                if op.record_id is None:
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=None,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="UPDATE operations require record_id.",
                    )
                clean_record_id = _normalize_non_empty_identifier(op.record_id, "record_id")
                if not isinstance(op.payload, dict):
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=clean_record_id,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="UPDATE operations require a JSON object payload.",
                    )
                update_req = RecordUpdateRequest(
                    client_id=client_id,
                    base_version=op.base_version,
                    payload=op.payload,
                )
                mutation = self._sync_engine.update_record_idempotent(
                    clean_record_id,
                    update_req,
                    correlation_id=correlation_id,
                    idempotency_key=op.operation_id,
                    require_active_client=True,
                )
            else:  # OperationType.DELETE
                if op.record_id is None:
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=None,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="DELETE operations require record_id.",
                    )
                if op.payload is not None:
                    return SyncPushOperationResult(
                        operation_id=op.operation_id,
                        operation_type=op.operation_type,
                        record_id=op.record_id,
                        status=PushItemStatus.VALIDATION_ERROR,
                        http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                        error_code="VALIDATION_ERROR",
                        message="DELETE operations must not include a payload.",
                    )
                clean_record_id = _normalize_non_empty_identifier(op.record_id, "record_id")
                delete_req = RecordDeleteRequest(
                    client_id=client_id,
                    base_version=op.base_version,
                )
                mutation = self._sync_engine.delete_record_idempotent(
                    clean_record_id,
                    delete_req,
                    correlation_id=correlation_id,
                    idempotency_key=op.operation_id,
                    require_active_client=True,
                )

            return SyncPushOperationResult(
                operation_id=op.operation_id,
                operation_type=op.operation_type,
                record_id=mutation.record.id,
                status=PushItemStatus.APPLIED,
                replayed=mutation.replayed,
                http_status=mutation.http_status,
                version=mutation.record.version,
                sync_seq=mutation.record.last_sync_seq,
                is_deleted=mutation.record.is_deleted,
            )

        except (ValidationError, ValueError) as exc:
            details = (
                {"errors": jsonable_encoder(exc.errors())}
                if isinstance(exc, ValidationError)
                else None
            )
            return SyncPushOperationResult(
                operation_id=op.operation_id,
                operation_type=op.operation_type,
                record_id=op.record_id,
                status=PushItemStatus.VALIDATION_ERROR,
                http_status=status.HTTP_422_UNPROCESSABLE_CONTENT,
                error_code="VALIDATION_ERROR",
                message="Operation failed input validation.",
                details=details,
            )
        except (ClientNotFoundError, ClientInactiveError):
            raise
        except ConflictDetectedError as exc:
            conflict_details = exc.details or {}
            return SyncPushOperationResult(
                operation_id=op.operation_id,
                operation_type=op.operation_type,
                record_id=conflict_details.get("record_id") or op.record_id,
                status=PushItemStatus.CONFLICT,
                replayed=exc.is_idempotent_replay,
                http_status=exc.status_code,
                conflict_id=conflict_details.get("conflict_id"),
                conflict_type=conflict_details.get("conflict_type"),
                error_code=exc.error_code,
                message=exc.message,
                details=conflict_details,
            )
        except IdempotencyPayloadMismatchError as exc:
            return SyncPushOperationResult(
                operation_id=op.operation_id,
                operation_type=op.operation_type,
                record_id=op.record_id,
                status=PushItemStatus.IDEMPOTENCY_CONFLICT,
                http_status=exc.status_code,
                error_code=exc.error_code,
                message=exc.message,
                details=exc.details,
            )
        except SyncGuardError as exc:
            item_status = (
                PushItemStatus.VALIDATION_ERROR
                if exc.status_code == status.HTTP_422_UNPROCESSABLE_CONTENT
                else PushItemStatus.ERROR
            )
            return SyncPushOperationResult(
                operation_id=op.operation_id,
                operation_type=op.operation_type,
                record_id=op.record_id,
                status=item_status,
                http_status=exc.status_code,
                error_code=exc.error_code,
                message=exc.message,
                details=exc.details,
            )

    def push(
        self,
        request: SyncPushRequest,
        *,
        correlation_id: str | None = None,
    ) -> SyncPushResponse:
        """Process a batch of client operations with independent per-operation atomicity.

        Each operation commits or rolls back independently via SyncEngineService so one
        conflict or validation failure never corrupts valid sibling operations.
        """
        # Enforce client registration and active status up front
        check_session = self._db.session_factory()
        try:
            client = self._client_repo.get_by_id(check_session, request.client_id)
            if client is None:
                raise ClientNotFoundError(request.client_id)
            if not client.is_active:
                raise ClientInactiveError(request.client_id)
        finally:
            check_session.close()

        results: list[SyncPushOperationResult] = []
        for op in request.operations:
            item_result = self._execute_single_push_operation(
                client_id=request.client_id,
                op=op,
                correlation_id=correlation_id,
            )
            results.append(item_result)

        seq_session = self._db.session_factory()
        try:
            latest_server_seq = self._changelog_repo.get_latest_seq(seq_session)
        finally:
            seq_session.close()

        applied_count = sum(1 for r in results if r.status is PushItemStatus.APPLIED)
        replayed_count = sum(1 for r in results if r.replayed)
        conflict_count = sum(1 for r in results if r.status is PushItemStatus.CONFLICT)
        error_count = sum(
            1
            for r in results
            if r.status
            in {
                PushItemStatus.VALIDATION_ERROR,
                PushItemStatus.IDEMPOTENCY_CONFLICT,
                PushItemStatus.ERROR,
            }
        )

        return SyncPushResponse(
            client_id=request.client_id,
            total_operations=len(results),
            applied_count=applied_count,
            replayed_count=replayed_count,
            conflict_count=conflict_count,
            error_count=error_count,
            latest_server_seq=latest_server_seq,
            results=results,
        )
