"""Repository for persisted synchronization conflicts."""

from __future__ import annotations

import uuid
from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from syncguard.db.models import Conflict


def _normalize_filter_dt(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


class ConflictRepository:
    """Persistence layer for the `conflicts` table."""

    def get_by_id(self, session: Session, conflict_id: str) -> Conflict | None:
        """Fetch a conflict record by primary key."""
        return session.get(Conflict, conflict_id)

    def create(
        self,
        session: Session,
        *,
        record_id: str,
        conflict_type: str,
        status: str,
        resolution_strategy: str,
        client_id: str,
        base_version: int,
        server_version: int,
        base_payload_json: dict[str, Any] | None,
        server_payload_json: dict[str, Any] | None,
        client_payload_json: dict[str, Any] | None,
        conflicting_fields_json: list[str] | dict[str, Any] | None,
        resolution_notes: str | None,
        now: datetime,
    ) -> Conflict:
        """Persist a detected conflict record and flush to allocate its ID."""
        conflict = Conflict(
            id=str(uuid.uuid4()),
            record_id=record_id,
            conflict_type=conflict_type,
            status=status,
            resolution_strategy=resolution_strategy,
            client_id=client_id,
            base_version=base_version,
            server_version=server_version,
            resulting_version=None,
            base_payload_json=deepcopy(base_payload_json)
            if base_payload_json is not None
            else None,
            server_payload_json=deepcopy(server_payload_json)
            if server_payload_json is not None
            else None,
            client_payload_json=deepcopy(client_payload_json)
            if client_payload_json is not None
            else None,
            resolved_payload_json=None,
            conflicting_fields_json=deepcopy(conflicting_fields_json)
            if conflicting_fields_json is not None
            else None,
            resolution_notes=resolution_notes,
            resolved_by=None,
            resolved_at=None,
            created_at=now,
        )
        session.add(conflict)
        session.flush()
        return conflict

    def mark_resolved_guarded(
        self,
        session: Session,
        *,
        conflict_id: str,
        expected_status: str,
        new_status: str,
        resolution_strategy: str,
        resulting_version: int,
        resolved_payload_json: dict[str, Any],
        resolution_notes: str,
        resolved_by: str,
        resolved_at: datetime,
    ) -> bool:
        """Transition an OPEN conflict to RESOLVED while preserving original evidence."""
        stmt = (
            update(Conflict)
            .where(
                Conflict.id == conflict_id,
                Conflict.status == expected_status,
            )
            .values(
                status=new_status,
                resolution_strategy=resolution_strategy,
                resulting_version=resulting_version,
                resolved_payload_json=deepcopy(resolved_payload_json),
                resolution_notes=resolution_notes,
                resolved_by=resolved_by,
                resolved_at=resolved_at,
            )
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def update_open_conflict_details(
        self,
        session: Session,
        *,
        conflict_id: str,
        conflicting_fields_json: list[str],
        resolution_notes: str,
    ) -> None:
        """Update field-conflict metadata on an OPEN conflict without altering snapshots."""
        stmt = (
            update(Conflict)
            .where(Conflict.id == conflict_id)
            .values(
                conflicting_fields_json=deepcopy(conflicting_fields_json),
                resolution_notes=resolution_notes,
            )
        )
        session.execute(stmt)

    def list_for_record(self, session: Session, record_id: str) -> list[Conflict]:
        """Return conflicts for a specific record ordered chronologically."""
        stmt = (
            select(Conflict)
            .where(Conflict.record_id == record_id)
            .order_by(Conflict.created_at.asc())
        )
        return list(session.execute(stmt).scalars())

    def list_filtered(
        self,
        session: Session,
        *,
        status: str | None = None,
        record_id: str | None = None,
        client_id: str | None = None,
        conflict_type: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[Conflict], int]:
        """Return filtered conflicts ordered deterministically by (created_at, id)."""
        filters = []
        if status is not None:
            filters.append(Conflict.status == status)
        if record_id is not None:
            filters.append(Conflict.record_id == record_id)
        if client_id is not None:
            filters.append(Conflict.client_id == client_id)
        if conflict_type is not None:
            filters.append(Conflict.conflict_type == conflict_type)
        if created_from is not None:
            filters.append(Conflict.created_at >= _normalize_filter_dt(created_from))
        if created_to is not None:
            filters.append(Conflict.created_at <= _normalize_filter_dt(created_to))

        count_stmt = select(func.count()).select_from(Conflict)
        items_stmt = select(Conflict)
        if filters:
            count_stmt = count_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int(session.execute(count_stmt).scalar_one())
        items = list(
            session.execute(
                items_stmt.order_by(Conflict.created_at.asc(), Conflict.id.asc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total
