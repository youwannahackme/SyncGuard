"""Append-only repository for the immutable audit ledger."""

from __future__ import annotations

from copy import deepcopy
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from syncguard.db.models import AuditEvent


def _normalize_filter_dt(value: datetime) -> datetime:
    if value.tzinfo is None:
        return value
    return value.astimezone(UTC).replace(tzinfo=None)


class AuditRepository:
    """Strictly append-only persistence layer for `audit_events`."""

    def append(
        self,
        session: Session,
        *,
        correlation_id: str | None,
        record_id: str | None,
        entity_type: str | None,
        client_id: str | None,
        event_type: str,
        outcome: str,
        base_version: int | None = None,
        previous_version: int | None = None,
        resulting_version: int | None = None,
        sync_seq: int | None = None,
        conflict_id: str | None = None,
        idempotency_key: str | None = None,
        details_json: dict[str, Any] | None = None,
        now: datetime,
    ) -> AuditEvent:
        """Append an immutable audit event and flush."""
        event = AuditEvent(
            correlation_id=correlation_id,
            record_id=record_id,
            entity_type=entity_type,
            client_id=client_id,
            idempotency_key=idempotency_key,
            event_type=event_type,
            outcome=outcome,
            base_version=base_version,
            previous_version=previous_version,
            resulting_version=resulting_version,
            sync_seq=sync_seq,
            conflict_id=conflict_id,
            details_json=deepcopy(details_json) if details_json is not None else None,
            created_at=now,
        )
        session.add(event)
        session.flush()
        return event

    def list_for_record(self, session: Session, record_id: str) -> list[AuditEvent]:
        """List audit events for a specific record in chronological order."""
        stmt = (
            select(AuditEvent)
            .where(AuditEvent.record_id == record_id)
            .order_by(AuditEvent.id.asc())
        )
        return list(session.execute(stmt).scalars())

    def list_filtered(
        self,
        session: Session,
        *,
        record_id: str | None = None,
        client_id: str | None = None,
        event_type: str | None = None,
        outcome: str | None = None,
        conflict_id: str | None = None,
        created_from: datetime | None = None,
        created_to: datetime | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[AuditEvent], int]:
        """Return filtered audit events ordered deterministically by monotonic id."""
        filters = []
        if record_id is not None:
            filters.append(AuditEvent.record_id == record_id)
        if client_id is not None:
            filters.append(AuditEvent.client_id == client_id)
        if event_type is not None:
            filters.append(AuditEvent.event_type == event_type)
        if outcome is not None:
            filters.append(AuditEvent.outcome == outcome)
        if conflict_id is not None:
            filters.append(AuditEvent.conflict_id == conflict_id)
        if created_from is not None:
            filters.append(AuditEvent.created_at >= _normalize_filter_dt(created_from))
        if created_to is not None:
            filters.append(AuditEvent.created_at <= _normalize_filter_dt(created_to))

        count_stmt = select(func.count()).select_from(AuditEvent)
        items_stmt = select(AuditEvent)
        if filters:
            count_stmt = count_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int(session.execute(count_stmt).scalar_one())
        items = list(
            session.execute(
                items_stmt.order_by(AuditEvent.id.asc()).limit(limit).offset(offset)
            ).scalars()
        )
        return items, total

    def list_recent(self, session: Session, *, limit: int = 10) -> list[AuditEvent]:
        """Return the most recent immutable audit events in descending id order."""
        stmt = select(AuditEvent).order_by(AuditEvent.id.desc()).limit(limit)
        return list(session.execute(stmt).scalars())
