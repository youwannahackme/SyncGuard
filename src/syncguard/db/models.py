"""SQLAlchemy 2.0 ORM models for SyncGuard's seven core tables."""

from __future__ import annotations

from datetime import datetime
from typing import Any

from sqlalchemy import (
    JSON,
    Boolean,
    CheckConstraint,
    DateTime,
    ForeignKey,
    Index,
    Integer,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from syncguard.db.base import Base, utc_now


class SyncClient(Base):
    """Registered synchronization client and durable cursor watermarks."""

    __tablename__ = "sync_clients"
    __table_args__ = (
        CheckConstraint("last_synced_seq >= 0", name="ck_sync_clients_last_synced_non_negative"),
        CheckConstraint("last_offered_seq >= 0", name="ck_sync_clients_last_offered_non_negative"),
        CheckConstraint(
            "last_synced_seq <= last_offered_seq",
            name="ck_sync_clients_synced_lte_offered",
        ),
        Index("ix_sync_clients_is_active", "is_active"),
    )

    client_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    name: Mapped[str | None] = mapped_column(String(255), nullable=True)
    is_active: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=True, server_default="1"
    )
    deactivated_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    last_synced_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_offered_seq: Mapped[int] = mapped_column(
        Integer, nullable=False, default=0, server_default="0"
    )
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    metadata_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )


class Record(Base):
    """Current authoritative state of a synchronized record (including tombstones)."""

    __tablename__ = "records"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_records_version_positive"),
        CheckConstraint("last_sync_seq >= 0", name="ck_records_last_sync_seq_non_negative"),
        Index("ix_records_entity_type_is_deleted", "entity_type", "is_deleted"),
        Index("ix_records_last_sync_seq", "last_sync_seq"),
    )

    id: Mapped[str] = mapped_column(String(128), primary_key=True)
    entity_type: Mapped[str] = mapped_column(String(128), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    deleted_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    deleted_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    created_by: Mapped[str] = mapped_column(String(128), nullable=False)
    updated_by: Mapped[str] = mapped_column(String(128), nullable=False)
    last_sync_seq: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    versions: Mapped[list[RecordVersion]] = relationship(
        back_populates="record",
        order_by="RecordVersion.version",
    )
    changes: Mapped[list[ChangeLog]] = relationship(
        back_populates="record",
        order_by="ChangeLog.sync_seq",
    )
    conflicts: Mapped[list[Conflict]] = relationship(
        back_populates="record",
        order_by="Conflict.created_at",
    )


class RecordVersion(Base):
    """Immutable per-version snapshot used for history inspection and 3-way merges."""

    __tablename__ = "record_versions"
    __table_args__ = (
        UniqueConstraint("record_id", "version", name="uq_record_versions_record_id_version"),
        CheckConstraint("version >= 1", name="ck_record_versions_version_positive"),
        Index("ix_record_versions_record_id_sync_seq", "record_id", "sync_seq"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("records.id", ondelete="RESTRICT"), nullable=False
    )
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    sync_seq: Mapped[int] = mapped_column(Integer, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    record: Mapped[Record] = relationship(back_populates="versions")


class ChangeLog(Base):
    """Append-only globally ordered synchronization change stream."""

    __tablename__ = "change_log"
    __table_args__ = (
        CheckConstraint("version >= 1", name="ck_change_log_version_positive"),
        Index("ix_change_log_entity_type_sync_seq", "entity_type", "sync_seq"),
        Index("ix_change_log_record_id_sync_seq", "record_id", "sync_seq"),
        {"sqlite_autoincrement": True},
    )

    sync_seq: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    record_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("records.id", ondelete="RESTRICT"), nullable=False
    )
    entity_type: Mapped[str] = mapped_column(String(128), nullable=False)
    version: Mapped[int] = mapped_column(Integer, nullable=False)
    operation_type: Mapped[str] = mapped_column(String(32), nullable=False)
    payload_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    is_deleted: Mapped[bool] = mapped_column(
        Boolean, nullable=False, default=False, server_default="0"
    )
    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    record: Mapped[Record] = relationship(back_populates="changes")


class Conflict(Base):
    """Persisted conflict record preserving server, base, client, and resolved states."""

    __tablename__ = "conflicts"
    __table_args__ = (
        CheckConstraint("base_version >= 0", name="ck_conflicts_base_version_non_negative"),
        CheckConstraint("server_version >= 1", name="ck_conflicts_server_version_positive"),
        Index("ix_conflicts_record_id_status", "record_id", "status"),
        Index("ix_conflicts_client_id_created_at", "client_id", "created_at"),
        Index("ix_conflicts_status_created_at", "status", "created_at"),
    )

    id: Mapped[str] = mapped_column(String(64), primary_key=True)
    record_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("records.id", ondelete="RESTRICT"), nullable=False
    )
    conflict_type: Mapped[str] = mapped_column(String(64), nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    resolution_strategy: Mapped[str] = mapped_column(String(64), nullable=False)
    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    base_version: Mapped[int] = mapped_column(Integer, nullable=False)
    server_version: Mapped[int] = mapped_column(Integer, nullable=False)
    resulting_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    base_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    server_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    client_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    resolved_payload_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    conflicting_fields_json: Mapped[list[str] | dict[str, Any] | None] = mapped_column(
        JSON, nullable=True
    )
    resolution_notes: Mapped[str | None] = mapped_column(Text, nullable=True)
    resolved_by: Mapped[str | None] = mapped_column(String(128), nullable=True)
    resolved_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    record: Mapped[Record] = relationship(back_populates="conflicts")
    audit_events: Mapped[list[AuditEvent]] = relationship(back_populates="conflict")


class IdempotencyKey(Base):
    """Retry-safe idempotency cache scoped per (client_id, idempotency_key)."""

    __tablename__ = "idempotency_keys"
    __table_args__ = (
        UniqueConstraint("client_id", "idempotency_key", name="uq_idempotency_keys_client_key"),
        Index("ix_idempotency_keys_expires_at", "expires_at"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    client_id: Mapped[str] = mapped_column(String(128), nullable=False)
    idempotency_key: Mapped[str] = mapped_column(String(255), nullable=False)
    request_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    http_status: Mapped[int] = mapped_column(Integer, nullable=False)
    response_body_json: Mapped[dict[str, Any]] = mapped_column(JSON, nullable=False)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class AuditEvent(Base):
    """Immutable append-only ledger of mutations, conflicts, and sync milestones."""

    __tablename__ = "audit_events"
    __table_args__ = (
        Index("ix_audit_events_record_id_created_at", "record_id", "created_at"),
        Index("ix_audit_events_client_id_created_at", "client_id", "created_at"),
        Index("ix_audit_events_event_type_created_at", "event_type", "created_at"),
        Index("ix_audit_events_conflict_id", "conflict_id"),
        {"sqlite_autoincrement": True},
    )

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=True)
    correlation_id: Mapped[str | None] = mapped_column(String(64), nullable=True)
    record_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    entity_type: Mapped[str | None] = mapped_column(String(128), nullable=True)
    client_id: Mapped[str | None] = mapped_column(String(128), nullable=True)
    idempotency_key: Mapped[str | None] = mapped_column(String(255), nullable=True)
    event_type: Mapped[str] = mapped_column(String(64), nullable=False)
    outcome: Mapped[str] = mapped_column(String(32), nullable=False)
    base_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    previous_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    resulting_version: Mapped[int | None] = mapped_column(Integer, nullable=True)
    sync_seq: Mapped[int | None] = mapped_column(Integer, nullable=True)
    conflict_id: Mapped[str | None] = mapped_column(
        String(64), ForeignKey("conflicts.id", ondelete="RESTRICT"), nullable=True
    )
    details_json: Mapped[dict[str, Any] | None] = mapped_column(JSON, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    conflict: Mapped[Conflict | None] = relationship(back_populates="audit_events")


EXPECTED_TABLES: frozenset[str] = frozenset(
    {
        "sync_clients",
        "records",
        "record_versions",
        "change_log",
        "conflicts",
        "idempotency_keys",
        "audit_events",
    }
)
