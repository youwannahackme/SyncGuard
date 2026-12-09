"""Service for sync client registration, retrieval, and deactivation."""

from __future__ import annotations

from fastapi import status

from syncguard.db.base import utc_now
from syncguard.db.session import DatabaseManager
from syncguard.errors import ClientNotFoundError
from syncguard.repositories.audit_repo import AuditRepository
from syncguard.repositories.client_repo import ClientRepository
from syncguard.schemas.client import ClientListResponse, ClientRegisterRequest, ClientResponse
from syncguard.schemas.common import AuditEventType, AuditOutcome


class ClientService:
    """Manages synchronization client identities and durable cursor initialization."""

    def __init__(
        self,
        db_manager: DatabaseManager,
        *,
        client_repo: ClientRepository | None = None,
        audit_repo: AuditRepository | None = None,
    ) -> None:
        self._db = db_manager
        self._client_repo = client_repo or ClientRepository()
        self._audit_repo = audit_repo or AuditRepository()

    def register_client(
        self,
        request: ClientRegisterRequest,
        *,
        correlation_id: str | None = None,
    ) -> tuple[int, ClientResponse]:
        """Register a new client (201) or deterministically return existing state (200).

        Duplicate registration never resets `last_synced_seq`, `last_offered_seq`, or
        `is_active`.
        """
        now = utc_now()
        with self._db.write_transaction() as session:
            existing = self._client_repo.get_by_id(session, request.client_id)
            if existing is not None:
                return (
                    status.HTTP_200_OK,
                    ClientResponse.from_orm_client(existing, already_registered=True),
                )

            client = self._client_repo.create(
                session,
                client_id=request.client_id,
                name=request.name,
                metadata_json=request.metadata,
                now=now,
            )
            self._audit_repo.append(
                session,
                correlation_id=correlation_id,
                record_id=None,
                entity_type=None,
                client_id=client.client_id,
                event_type=AuditEventType.CLIENT_REGISTERED.value,
                outcome=AuditOutcome.REGISTERED.value,
                sync_seq=0,
                details_json={"name": client.name, "metadata": client.metadata_json},
                now=now,
            )
            session.refresh(client)
            return (
                status.HTTP_201_CREATED,
                ClientResponse.from_orm_client(client, already_registered=False),
            )

    def get_client(self, client_id: str) -> ClientResponse:
        """Retrieve a registered client's status and cursor watermarks."""
        session = self._db.session_factory()
        try:
            client = self._client_repo.get_by_id(session, client_id)
            if client is None:
                raise ClientNotFoundError(client_id)
            return ClientResponse.from_orm_client(client)
        finally:
            session.close()

    def list_clients(
        self,
        *,
        is_active: bool | None = None,
        limit: int = 50,
        offset: int = 0,
    ) -> ClientListResponse:
        """Return paginated registered clients without mutating database state."""
        session = self._db.session_factory()
        try:
            rows, total = self._client_repo.list_filtered(
                session, is_active=is_active, limit=limit, offset=offset
            )
            items = [ClientResponse.from_orm_client(row) for row in rows]
            return ClientListResponse(
                items=items,
                total=total,
                limit=limit,
                offset=offset,
                has_more=(offset + len(items)) < total,
            )
        finally:
            session.close()

    def deactivate_client(
        self,
        client_id: str,
        *,
        correlation_id: str | None = None,
    ) -> ClientResponse:
        """Deactivate a registered client without deleting any synchronization history."""
        now = utc_now()
        with self._db.write_transaction() as session:
            client = self._client_repo.get_by_id(session, client_id)
            if client is None:
                raise ClientNotFoundError(client_id)

            if client.is_active:
                deactivated = self._client_repo.deactivate_guarded(
                    session, client_id=client_id, now=now
                )
                if deactivated:
                    self._audit_repo.append(
                        session,
                        correlation_id=correlation_id,
                        record_id=None,
                        entity_type=None,
                        client_id=client.client_id,
                        event_type=AuditEventType.CLIENT_DEACTIVATED.value,
                        outcome=AuditOutcome.DEACTIVATED.value,
                        sync_seq=client.last_synced_seq,
                        details_json={
                            "last_synced_seq": client.last_synced_seq,
                            "last_offered_seq": client.last_offered_seq,
                        },
                        now=now,
                    )
                session.refresh(client)
            return ClientResponse.from_orm_client(client)
