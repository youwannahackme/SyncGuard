"""Repository for registered synchronization clients and durable cursors."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import func, select, update
from sqlalchemy.orm import Session

from syncguard.db.models import SyncClient


class ClientRepository:
    """Persistence layer for `sync_clients` with conditional cursor guards."""

    def get_by_id(self, session: Session, client_id: str) -> SyncClient | None:
        """Fetch a client by primary key."""
        return session.get(SyncClient, client_id)

    def list_filtered(
        self,
        session: Session,
        *,
        is_active: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> tuple[list[SyncClient], int]:
        """Return paginated registered clients ordered deterministically by (created_at, id)."""
        filters = []
        if is_active is not None:
            filters.append(SyncClient.is_active.is_(is_active))

        count_stmt = select(func.count()).select_from(SyncClient)
        items_stmt = select(SyncClient)
        if filters:
            count_stmt = count_stmt.where(*filters)
            items_stmt = items_stmt.where(*filters)

        total = int(session.execute(count_stmt).scalar_one())
        items = list(
            session.execute(
                items_stmt.order_by(SyncClient.created_at.asc(), SyncClient.client_id.asc())
                .limit(limit)
                .offset(offset)
            ).scalars()
        )
        return items, total

    def create(
        self,
        session: Session,
        *,
        client_id: str,
        name: str | None,
        metadata_json: dict[str, Any] | None,
        now: datetime,
    ) -> SyncClient:
        """Register a new active client with cursors safely initialized to zero."""
        client = SyncClient(
            client_id=client_id,
            name=name,
            is_active=True,
            deactivated_at=None,
            last_synced_seq=0,
            last_offered_seq=0,
            last_synced_at=None,
            metadata_json=deepcopy(metadata_json) if metadata_json is not None else None,
            created_at=now,
            updated_at=now,
        )
        session.add(client)
        session.flush()
        return client

    def deactivate_guarded(self, session: Session, *, client_id: str, now: datetime) -> bool:
        """Mark an active client inactive without deleting synchronization history."""
        stmt = (
            update(SyncClient)
            .where(SyncClient.client_id == client_id, SyncClient.is_active.is_(True))
            .values(is_active=False, deactivated_at=now, updated_at=now)
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def advance_offered_seq_monotonic(
        self,
        session: Session,
        *,
        client_id: str,
        offered_seq: int,
        now: datetime,
    ) -> bool:
        """Monotonically advance last_offered_seq only when offered_seq exceeds current value."""
        stmt = (
            update(SyncClient)
            .where(
                SyncClient.client_id == client_id,
                SyncClient.is_active.is_(True),
                SyncClient.last_offered_seq < offered_seq,
            )
            .values(last_offered_seq=offered_seq, updated_at=now)
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1

    def advance_synced_seq_guarded(
        self,
        session: Session,
        *,
        client_id: str,
        ack_seq: int,
        now: datetime,
    ) -> bool:
        """Atomically advance last_synced_seq strictly forward and bounded by last_offered_seq."""
        stmt = (
            update(SyncClient)
            .where(
                SyncClient.client_id == client_id,
                SyncClient.is_active.is_(True),
                SyncClient.last_synced_seq < ack_seq,
                SyncClient.last_offered_seq >= ack_seq,
            )
            .values(last_synced_seq=ack_seq, last_synced_at=now, updated_at=now)
        )
        result = session.execute(stmt)
        return int(result.rowcount or 0) == 1
