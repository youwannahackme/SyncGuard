"""Repository for the globally ordered synchronization change log."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from syncguard.db.models import ChangeLog


class ChangeLogRepository:
    """Append-only persistence layer for `change_log`."""

    def append(
        self,
        session: Session,
        *,
        record_id: str,
        entity_type: str,
        version: int,
        operation_type: str,
        payload_json: dict[str, Any],
        is_deleted: bool,
        client_id: str,
        now: datetime,
    ) -> ChangeLog:
        """Append a state transition and flush to allocate the monotonic sync_seq."""
        entry = ChangeLog(
            record_id=record_id,
            entity_type=entity_type,
            version=version,
            operation_type=operation_type,
            payload_json=deepcopy(payload_json),
            is_deleted=is_deleted,
            client_id=client_id,
            created_at=now,
        )
        session.add(entry)
        session.flush()
        return entry

    def get_latest_seq(self, session: Session) -> int:
        """Return the highest committed sync_seq in change_log (0 if empty)."""
        latest = session.execute(select(func.max(ChangeLog.sync_seq))).scalar_one()
        return int(latest or 0)

    def list_after_seq(
        self,
        session: Session,
        *,
        after_seq: int,
        limit: int,
    ) -> tuple[list[ChangeLog], bool]:
        """Return strictly ordered changes after `after_seq` plus exact `has_more` flag.

        Fetches `limit + 1` rows in a single SQL statement inside the active read
        snapshot so concurrent writes cannot cause skipped or duplicated pages.
        """
        stmt = (
            select(ChangeLog)
            .where(ChangeLog.sync_seq > after_seq)
            .order_by(ChangeLog.sync_seq.asc())
            .limit(limit + 1)
        )
        rows = list(session.execute(stmt).scalars())
        has_more = len(rows) > limit
        return rows[:limit], has_more

    def list_for_record(self, session: Session, record_id: str) -> list[ChangeLog]:
        """Return change-log entries for a single record ordered by sync_seq."""
        stmt = (
            select(ChangeLog)
            .where(ChangeLog.record_id == record_id)
            .order_by(ChangeLog.sync_seq.asc())
        )
        return list(session.execute(stmt).scalars())

    def list_recent(self, session: Session, *, limit: int = 10) -> list[ChangeLog]:
        """Return the most recent change-log entries in descending sync_seq order."""
        stmt = select(ChangeLog).order_by(ChangeLog.sync_seq.desc()).limit(limit)
        return list(session.execute(stmt).scalars())
