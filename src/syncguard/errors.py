"""Centralized domain exceptions and FastAPI error handlers."""

from __future__ import annotations

import logging
from typing import Any

from fastapi import FastAPI, Request, status
from fastapi.encoders import jsonable_encoder
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from sqlalchemy.exc import IntegrityError, OperationalError

from syncguard.schemas.common import ErrorResponse

logger = logging.getLogger(__name__)


class SyncGuardError(Exception):
    """Base application error translated into a consistent JSON response."""

    def __init__(
        self,
        *,
        status_code: int,
        error_code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(message)
        self.status_code = status_code
        self.error_code = error_code
        self.message = message
        self.details = details


class RecordNotFoundError(SyncGuardError):
    """Raised when a requested record ID does not exist."""

    def __init__(self, record_id: str) -> None:
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="RECORD_NOT_FOUND",
            message=f"Record '{record_id}' was not found.",
            details={"record_id": record_id},
        )


class RecordDeletedError(SyncGuardError):
    """Raised when accessing or re-deleting an already tombstoned record."""

    def __init__(
        self,
        *,
        record_id: str,
        version: int,
        last_sync_seq: int,
        deleted_at: str | None,
        deleted_by: str | None,
        error_code: str = "RECORD_DELETED",
        message: str | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_410_GONE,
            error_code=error_code,
            message=message or f"Record '{record_id}' has been deleted (tombstone).",
            details={
                "record_id": record_id,
                "version": version,
                "is_deleted": True,
                "last_sync_seq": last_sync_seq,
                "deleted_at": deleted_at,
                "deleted_by": deleted_by,
            },
        )


class InvalidBaseVersionError(SyncGuardError):
    """Raised when a client supplies a base_version greater than the server version."""

    def __init__(self, *, record_id: str, base_version: int, current_version: int) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="INVALID_BASE_VERSION",
            message=(
                f"Provided base_version ({base_version}) exceeds current server "
                f"version ({current_version}) for record '{record_id}'."
            ),
            details={
                "record_id": record_id,
                "base_version": base_version,
                "current_version": current_version,
            },
        )


class InvalidPayloadError(SyncGuardError):
    """Raised when a JSON payload fails size or semantic constraints."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="INVALID_PAYLOAD",
            message=message,
            details=details,
        )


class ConflictDetectedError(SyncGuardError):
    """Raised AFTER a detected conflict has been durably committed to the database."""

    def __init__(
        self,
        *,
        error_code: str,
        message: str,
        details: dict[str, Any],
        is_idempotent_replay: bool = False,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code=error_code,
            message=message,
            details=details,
        )
        self.is_idempotent_replay = is_idempotent_replay


class ConflictNotFoundError(SyncGuardError):
    """Raised when a requested conflict ID does not exist."""

    def __init__(self, conflict_id: str) -> None:
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CONFLICT_NOT_FOUND",
            message=f"Conflict '{conflict_id}' was not found.",
            details={"conflict_id": conflict_id},
        )


class ConflictAlreadyResolvedError(SyncGuardError):
    """Raised when attempting to resolve a conflict that is no longer OPEN."""

    def __init__(self, *, conflict_id: str, current_status: str) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code="CONFLICT_ALREADY_RESOLVED",
            message=(
                f"Conflict '{conflict_id}' cannot be resolved because its current "
                f"status is '{current_status}'."
            ),
            details={"conflict_id": conflict_id, "status": current_status},
        )


class StaleConflictError(SyncGuardError):
    """Raised when the authoritative record version advanced after conflict detection."""

    def __init__(
        self,
        *,
        conflict_id: str,
        record_id: str,
        conflict_server_version: int,
        current_server_version: int,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code="STALE_CONFLICT",
            message=(
                f"Conflict '{conflict_id}' targets record '{record_id}' at version "
                f"{conflict_server_version}, but the current server version is "
                f"{current_server_version}. Re-fetch the latest record before resolving."
            ),
            details={
                "conflict_id": conflict_id,
                "record_id": record_id,
                "conflict_server_version": conflict_server_version,
                "current_server_version": current_server_version,
            },
        )


class ConflictNotResolvableError(SyncGuardError):
    """Raised when a conflict cannot safely be resolved with the requested strategy."""

    def __init__(
        self,
        *,
        error_code: str,
        message: str,
        details: dict[str, Any] | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code=error_code,
            message=message,
            details=details,
        )


class ClientNotFoundError(SyncGuardError):
    """Raised when a client_id has not been registered."""

    def __init__(self, client_id: str) -> None:
        super().__init__(
            status_code=status.HTTP_404_NOT_FOUND,
            error_code="CLIENT_NOT_FOUND",
            message=f"Sync client '{client_id}' is not registered.",
            details={"client_id": client_id},
        )


class ClientInactiveError(SyncGuardError):
    """Raised when an inactive client attempts to push, pull, or acknowledge."""

    def __init__(self, client_id: str) -> None:
        super().__init__(
            status_code=status.HTTP_403_FORBIDDEN,
            error_code="CLIENT_INACTIVE",
            message=f"Sync client '{client_id}' is inactive and cannot synchronize.",
            details={"client_id": client_id, "is_active": False},
        )


class InvalidSyncCursorError(SyncGuardError):
    """Raised when a pull cursor is negative or exceeds the client's offered sequence."""

    def __init__(
        self,
        *,
        client_id: str,
        cursor: int,
        last_offered_seq: int,
        message: str | None = None,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="INVALID_SYNC_CURSOR",
            message=message
            or (
                f"Requested cursor ({cursor}) exceeds highest offered sequence "
                f"({last_offered_seq}) for client '{client_id}'."
            ),
            details={
                "client_id": client_id,
                "cursor": cursor,
                "last_offered_seq": last_offered_seq,
            },
        )


class AckBeyondOfferedError(SyncGuardError):
    """Raised when a client attempts to acknowledge a sequence never offered to it."""

    def __init__(
        self,
        *,
        client_id: str,
        ack_seq: int,
        last_offered_seq: int,
        last_synced_seq: int,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_400_BAD_REQUEST,
            error_code="ACK_BEYOND_OFFERED_SEQ",
            message=(
                f"Cannot acknowledge sequence {ack_seq}: highest sequence offered to "
                f"client '{client_id}' is {last_offered_seq}."
            ),
            details={
                "client_id": client_id,
                "ack_seq": ack_seq,
                "last_offered_seq": last_offered_seq,
                "last_synced_seq": last_synced_seq,
            },
        )


class BackwardAckError(SyncGuardError):
    """Raised when an acknowledgement attempts to move last_synced_seq backwards."""

    def __init__(
        self,
        *,
        client_id: str,
        ack_seq: int,
        last_synced_seq: int,
        last_offered_seq: int,
    ) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code="BACKWARD_ACK_NOT_ALLOWED",
            message=(
                f"Cannot move cursor backwards from {last_synced_seq} to {ack_seq} "
                f"for client '{client_id}'."
            ),
            details={
                "client_id": client_id,
                "ack_seq": ack_seq,
                "last_synced_seq": last_synced_seq,
                "last_offered_seq": last_offered_seq,
            },
        )


class IdempotencyPayloadMismatchError(SyncGuardError):
    """Raised when an idempotency key is reused with a different normalized request."""

    def __init__(self, *, client_id: str, idempotency_key: str) -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code="IDEMPOTENCY_PAYLOAD_MISMATCH",
            message=(
                f"Idempotency key '{idempotency_key}' for client '{client_id}' was already "
                "used with a different request payload."
            ),
            details={"client_id": client_id, "idempotency_key": idempotency_key},
        )


class InvalidFilterError(SyncGuardError):
    """Raised when query filter parameters are invalid or contradictory."""

    def __init__(self, message: str, *, details: dict[str, Any] | None = None) -> None:
        super().__init__(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            error_code="INVALID_FILTER",
            message=message,
            details=details,
        )


class ConcurrentWriteError(SyncGuardError):
    """Raised when a concurrent write guard or lock timeout prevents safe mutation."""

    def __init__(self, message: str = "Concurrent write failure; please retry.") -> None:
        super().__init__(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            error_code="CONCURRENT_WRITE_FAILURE",
            message=message,
            details=None,
        )


class DatabaseIntegrityError(SyncGuardError):
    """Raised when a database integrity constraint is violated."""

    def __init__(self, message: str = "Database integrity constraint violation.") -> None:
        super().__init__(
            status_code=status.HTTP_409_CONFLICT,
            error_code="DATABASE_INTEGRITY_ERROR",
            message=message,
            details=None,
        )


def _get_correlation_id(request: Request) -> str | None:
    return getattr(request.state, "correlation_id", None)


def register_exception_handlers(app: FastAPI) -> None:
    """Attach uniform error handlers to the FastAPI application."""

    @app.exception_handler(SyncGuardError)
    async def handle_syncguard_error(request: Request, exc: SyncGuardError) -> JSONResponse:
        body = ErrorResponse(
            error_code=exc.error_code,
            message=exc.message,
            details=jsonable_encoder(exc.details),
            correlation_id=_get_correlation_id(request),
        )
        headers: dict[str, str] = {}
        if getattr(exc, "is_idempotent_replay", False):
            headers["X-Idempotent-Replay"] = "true"
        return JSONResponse(
            status_code=exc.status_code,
            content=body.model_dump(),
            headers=headers or None,
        )

    @app.exception_handler(RequestValidationError)
    async def handle_validation_error(
        request: Request, exc: RequestValidationError
    ) -> JSONResponse:
        body = ErrorResponse(
            error_code="VALIDATION_ERROR",
            message="Request validation failed.",
            details={"errors": jsonable_encoder(exc.errors())},
            correlation_id=_get_correlation_id(request),
        )
        return JSONResponse(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT,
            content=body.model_dump(),
        )

    @app.exception_handler(IntegrityError)
    async def handle_integrity_error(request: Request, exc: IntegrityError) -> JSONResponse:
        correlation_id = _get_correlation_id(request)
        logger.warning(
            "Database integrity violation (correlation_id=%s): %s",
            correlation_id,
            exc.__class__.__name__,
        )
        body = ErrorResponse(
            error_code="DATABASE_INTEGRITY_ERROR",
            message="The operation violated a database integrity constraint.",
            details=None,
            correlation_id=correlation_id,
        )
        return JSONResponse(status_code=status.HTTP_409_CONFLICT, content=body.model_dump())

    @app.exception_handler(OperationalError)
    async def handle_operational_error(request: Request, exc: OperationalError) -> JSONResponse:
        correlation_id = _get_correlation_id(request)
        logger.error("Database operational error (correlation_id=%s)", correlation_id, exc_info=exc)
        body = ErrorResponse(
            error_code="CONCURRENT_WRITE_FAILURE",
            message="Database is temporarily unavailable or locked due to concurrent writes.",
            details=None,
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            content=body.model_dump(),
        )

    @app.exception_handler(Exception)
    async def handle_unexpected_error(request: Request, exc: Exception) -> JSONResponse:
        correlation_id = _get_correlation_id(request)
        logger.exception("Unhandled error (correlation_id=%s)", correlation_id, exc_info=exc)
        body = ErrorResponse(
            error_code="INTERNAL_SERVER_ERROR",
            message="An unexpected internal error occurred.",
            details=None,
            correlation_id=correlation_id,
        )
        return JSONResponse(
            status_code=status.HTTP_500_INTERNAL_SERVER_ERROR,
            content=body.model_dump(),
        )
