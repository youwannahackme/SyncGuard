"""Repository for authoritative records and immutable version snapshots."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from syncguard.db.models import Record, RecordVersion


class RecordRepository:
    """Encapsulates persistence queries for `records` and `record_versions`."""

    def get_by_id(self, session: Session, record_id: str) -> Record | None:
        """Fetch a record by primary key (including tombstones)."""
        return session.get(Record, record_id)

    def list_records(
        self,
        session: Session,
        *,
        entity_type: str | None = None,
        include_deleted: bool = False,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Record], int]:
        """Return paginated records and total matching count."""
        filters = []
        if entity_type is not None:
            filters.append(Record.entity_type == entity_type)
        if not include_deleted:
            filters.append(Record.is_deleted.is_(False))

        count_stmt = select(func.count()).select_from(Record)
        items_stmt = select(Record)
        if filters:
            count_stmt = count_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int(session.execute(count_stmt).scalar_one())
        items = list(
            session.execute(
                items_stmt.order_by(Record.last_sync_seq.asc(), Record.id.asc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total

    def create(
        self,
        session: Session,
        *,
        record_id: str,
        entity_type: str,
        payload_json: dict[str, Any],
        client_id: str,
        now: datetime,
    ) -> Record:
        """Insert a brand-new authoritative record at version 1 and flush."""
        record = Record(
            id=record_id,
            entity_type=entity_type,
            payload_json=deepcopy(payload_json),
            version=1,
            is_deleted=False,
            deleted_at=None,
            deleted_by=None,
            created_by=client_id,
            updated_by=client_id,
            last_sync_seq=0,
            created_at=now,
            updated_at=now,
        )
        session.add(record)
        session.flush()
        return record

    def update_guarded(
        self,
        session: Session,
        *,
        record_id: str,
        expected_version: int,
        new_version: int,
        payload_json: dict[str, Any],
        client_id: str,
        now: datetime,
    ) -> bool:
        """Conditionally update an active record only if its version still matches."""
        stmt = (
            update(Record)
            .where(
                Record.id == record_id,
                Record.version == expected_version,
                Record.is_deleted.is_(False),
            )
            .values(
                payload_json=deepcopy(payload_json),
                version=new_version,
                updated_by=client_id,
                updated_at=now,
            )
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def soft_delete_guarded(
        self,
        session: Session,
        *,
        record_id: str,
        expected_version: int,
        new_version: int,
        client_id: str,
        now: datetime,
    ) -> bool:
        """Conditionally mark an active record as a tombstone only if version matches."""
        stmt = (
            update(Record)
            .where(
                Record.id == record_id,
                Record.version == expected_version,
                Record.is_deleted.is_(False),
            )
            .values(
                version=new_version,
                is_deleted=True,
                deleted_at=now,
                deleted_by=client_id,
                updated_by=client_id,
                updated_at=now,
            )
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def set_last_sync_seq(self, session: Session, *, record_id: str, sync_seq: int) -> None:
        """Update a record's latest synchronization sequence without altering updated_at."""
        stmt = (
            update(Record)
            .where(Record.id == record_id)
            .values(last_sync_seq=sync_seq, updated_at=Record.updated_at)
        )
        session.execute(stmt)

    def create_version_snapshot(
        self,
        session: Session,
        *,
        record_id: str,
        version: int,
        payload_json: dict[str, Any],
        is_deleted: bool,
        operation_type: str,
        client_id: str,
        sync_seq: int,
        now: datetime,
    ) -> RecordVersion:
        """Append an immutable version snapshot into `record_versions`."""
        snapshot = RecordVersion(
            record_id=record_id,
            version=version,
            payload_json=deepcopy(payload_json),
            is_deleted=is_deleted,
            operation_type=operation_type,
            client_id=client_id,
            sync_seq=sync_seq,
            created_at=now,
        )
        session.add(snapshot)
        session.flush()
        return snapshot

    def get_version_snapshot(
        self, session: Session, record_id: str, version: int
    ) -> RecordVersion | None:
        """Retrieve a specific historical version snapshot for a record."""
        stmt = select(RecordVersion).where(
            RecordVersion.record_id == record_id,
            RecordVersion.version == version,
        )
        return session.execute(stmt).scalar_one_or_none()

    def list_version_snapshots(self, session: Session, record_id: str) -> list[RecordVersion]:
        """List all immutable snapshots for a record in ascending version order."""
        stmt = (
            select(RecordVersion)
            .where(RecordVersion.record_id == record_id)
            .order_by(RecordVersion.version.asc())
        )
        return list(session.execute(stmt).scalars())
