"""Read-only query service for inspecting persisted conflicts and audit history."""

from __future__ import annotations

from datetime import UTC, datetime

from sqlalchemy import func, select

from syncguard.db.base import utc_now
from syncguard.db.models import Conflict, Record, SyncClient
from syncguard.db.session import DatabaseManager
from syncguard.errors import InvalidFilterError
from syncguard.repositories.audit_repo import AuditRepository
from syncguard.repositories.changelog_repo import ChangeLogRepository
from syncguard.repositories.conflict_repo import ConflictRepository
from syncguard.schemas.common import AuditEventType, AuditOutcome, ConflictStatus, ConflictType
from syncguard.schemas.dashboard import DashboardSummaryResponse
from syncguard.schemas.query import (
    AuditEventResponse,
    AuditListResponse,
    ConflictItemResponse,
    ConflictListResponse,
)
from syncguard.schemas.sync import SyncChangeItem


def _as_naive_utc(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


def _validate_date_range(created_from: datetime | None, created_to: datetime | None) -> None:
    if created_from is not None and created_to is not None:
        if _as_naive_utc(created_from) > _as_naive_utc(created_to):
            raise InvalidFilterError("created_from must be earlier than or equal to created_to.")


class QueryService:
    """Strictly read-only query service for conflicts and immutable audit logs."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        *,
        conflict_repo: ConflictRepository | None = None,
        audit_repo: AuditRepository | None = None,
        changelog_repo: ChangeLogRepository | None = None,
    ) -> None:
        self._db = db_manager
        self._conflict_repo = conflict_repo or ConflictRepository()
        self._audit_repo = audit_repo or AuditRepository()
        self._changelog_repo = changelog_repo or ChangeLogRepository()

    def list_conflicts(
        self,
        *,
        status: ConflictStatus | None = None,
        record_id: str | None = None,
        client_id: str | None = None,
        conflict_type: ConflictType | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ConflictListResponse:
        """Return paginated, filtered conflicts without mutating database state."""
        _validate_date_range(created_from, created_to)
        session = self._db.session_factory()
        try:
            rows, total = self._conflict_repo.list_filtered(
                session,
                status=status.value if status is not None else None,
                record_id=record_id,
                client_id=client_id,
                conflict_type=conflict_type.value if conflict_type is not None else None,
                created_from=created_from,
                created_to=created_to,
                limit=limit,
                offset=offset,
            )
            items = [ConflictItemResponse.from_orm_conflict(row) for row in rows]
            return ConflictListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
                has_more=(offset + len(items)) < total,
            )
        finally:
            session.close()

    def list_audit_events(
        self,
        *,
        record_id: str | None = None,
        client_id: str | None = None,
        event_type: AuditEventType | None = None,
        outcome: AuditOutcome | None = None,
        conflict_id: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> AuditListResponse:
        """Return paginated, filtered immutable audit events."""
        _validate_date_range(created_from, created_to)
        session = self._db.session_factory()
        try:
            rows, total = self._audit_repo.list_filtered(
                session,
                record_id=record_id,
                client_id=client_id,
                event_type=event_type.value if event_type is not None else None,
                outcome=outcome.value if outcome is not None else None,
                conflict_id=conflict_id,
                created_from=created_from,
                created_to=created_to,
                limit=limit,
                offset=offset,
            )
            items = [AuditEventResponse.from_orm_audit(row) for row in rows]
            return AuditListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
                has_more=(offset + len(items)) < total,
            )
        finally:
            session.close()

    def get_dashboard_summary(self, *, recent_limit: int = 8) -> DashboardSummaryResponse:
        """Compute live operational counts and recent activity from one read snapshot."""
        session = self._db.session_factory()
        try:
            active_clients = int(
                session.execute(
                    select(func.count())
                    .select_from(SyncClient)
                    .where(SyncClient.is_active.is_(True))
                ).scalar_one()
            )
            total_clients = int(
                session.execute(select(func.count()).select_from(SyncClient)).scalar_one()
            )
            active_records = int(
                session.execute(
                    select(func.count()).select_from(Record).where(Record.is_deleted.is_(False))
                ).scalar_one()
            )
            total_records = int(
                session.execute(select(func.count()).select_from(Record)).scalar_one()
            )
            open_conflicts = int(
                session.execute(
                    select(func.count())
                    .select_from(Conflict)
                    .where(Conflict.status == ConflictStatus.OPEN.value)
                ).scalar_one()
            )
            resolved_conflicts = int(
                session.execute(
                    select(func.count())
                    .select_from(Conflict)
                    .where(Conflict.status == ConflictStatus.RESOLVED.value)
                ).scalar_one()
            )
            total_conflicts = int(
                session.execute(select(func.count()).select_from(Conflict)).scalar_one()
            )
            latest_sync_seq = self._changelog_repo.get_latest_seq(session)
            recent_changes = [
                SyncChangeItem.from_orm_change(row)
                for row in self._changelog_repo.list_recent(session, limit=recent_limit)
            ]
            recent_audit_events = [
                AuditEventResponse.from_orm_audit(row)
                for row in self._audit_repo.list_recent(session, limit=recent_limit)
            ]
            return DashboardSummaryResponse(
                active_clients=active_clients,
                inactive_clients=total_clients - active_clients,
                total_clients=total_clients,
                active_records=active_records,
                deleted_records=total_records - active_records,
                total_records=total_records,
                open_conflicts=open_conflicts,
                resolved_conflicts=resolved_conflicts,
                total_conflicts=total_conflicts,
                latest_sync_seq=latest_sync_seq,
                recent_changes=recent_changes,
                recent_audit_events=recent_audit_events,
                generated_at=utc_now(),
            )
        finally:
            session.close()
