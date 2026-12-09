"""Repository for client-scoped retry-safe idempotency keys."""

from __future__ import annotations

from copy import deepcopy
from datetime import datetime
from typing import Any

from sqlalchemy import delete, select
from sqlalchemy.orm import Session

from syncguard.db.models import IdempotencyKey


class IdempotencyRepository:
    """Persistence layer for `idempotency_keys`."""

    def get(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str,
    ) -> IdempotencyKey | None:
        """Look up an idempotency record by its unique (client_id, idempotency_key) pair."""
        stmt = select(IdempotencyKey).where(
            IdempotencyKey.client_id == client_id,
            IdempotencyKey.idempotency_key == idempotency_key,
        )
        return session.execute(stmt).scalar_one_or_none()

    def delete_key(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str,
    ) -> None:
        """Remove an expired idempotency record prior to reusing the key."""
        stmt = delete(IdempotencyKey).where(
            IdempotencyKey.client_id == client_id,
            IdempotencyKey.idempotency_key == idempotency_key,
        )
        session.execute(stmt)
        session.flush()

    def create(
        self,
        session: Session,
        *,
        client_id: str,
        idempotency_key: str,
        request_hash: str,
        http_status: int,
        response_body_json: dict[str, Any],
        now: datetime,
        expires_at: datetime,
    ) -> IdempotencyKey:
        """Persist a completed operation result under (client_id, idempotency_key)."""
        entry = IdempotencyKey(
            client_id=client_id,
            idempotency_key=idempotency_key,
            request_hash=request_hash,
            http_status=http_status,
            response_body_json=deepcopy(response_body_json),
            created_at=now,
            expires_at=expires_at,
        )
        session.add(entry)
        session.flush()
        return entry
