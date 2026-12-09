# SyncGuard — Technical Highlights

This document summarizes the key distributed-systems and backend engineering decisions implemented and verified in SyncGuard.

---

## 1. Optimistic Version Control with Defense-in-Depth SQL Guards

- Every record carries a strictly monotonic integer `version` starting at `1` (`CHECK (version >= 1)`).
- Every `UPDATE` and `DELETE` requires an explicit positive integer `base_version` (rejecting booleans, zero, negative values with `422`, and future `base_version > current.version` with `400 INVALID_BASE_VERSION`).
- Underneath serialized SQLite write transactions, `RecordRepository.update_guarded()` and `soft_delete_guarded()` execute conditional SQL statements:
  `WHERE id = :id AND version = :expected_version AND is_deleted = 0`
  and verify `rowcount == 1`.

## 2. Conflict Detection & Commit-Before-409 Persistence

- SyncGuard classifies five distinct conflict topologies: `STALE_UPDATE`, `CREATE_COLLISION`, `UPDATE_ON_DELETED`, `DELETE_ON_UPDATED`, and `CONCURRENT_DELETE`.
- **Critical Transaction Invariant:** When a conflict is detected, `SyncEngineService` writes the `Conflict` row (capturing `base_payload`, `server_payload`, `client_payload`, and `conflicting_fields`), the linked `AuditEvent`, and any `IdempotencyKey` entry, **exits `write_transaction()` cleanly to COMMIT**, and **only then** raises `ConflictDetectedError` (`HTTP 409`). Conflict forensics are never lost to accidental rollback.
- **Resolution Safety Revalidation:** `ConflictResolutionService` verifies `conflict.status == 'OPEN'`, `not record.is_deleted`, and exact `record.version == conflict.server_version` (`409 STALE_CONFLICT` if the record moved ahead) and guards the transition with `WHERE id = :id AND status = 'OPEN'`. Original snapshots in `conflicts` are never overwritten.
- **Full-Record LWW (`LATEST_WRITE_WINS`):** Uses **server-accepted resolution order** (never untrusted client clocks) to apply the persisted incoming payload as a full-record update while preserving prior server and incoming payloads in `conflicts` and `audit_events`.

## 3. Pure Recursive Three-Way Merge (`src/syncguard/domain/merge.py`)

- Compares three authoritative snapshots: **Base** (`record_versions` at `base_version`), **Server** (`records` at `server_version`), and **Client** (`conflicts.client_payload_json`).
- **Strict JSON Semantics:** Uses a dedicated `_MISSING` sentinel to distinguish absent keys from explicit JSON `null`, and custom `json_equal()` so Python `True == 1` / `False == 0` coercion bugs can never occur.
- **Recursive Nested Objects:** Nested JSON dicts merge field-by-field using dotted paths (e.g., `profile.address.city`), handling additions, modifications, removals, and identical concurrent edits.
- **Explicit Atomic Array Policy:** Single-sided or identical array edits merge cleanly; divergent concurrent edits to the same JSON array flag an explicit field conflict rather than silently dropping, duplicating, or reordering elements.
- **Zero Silent Overwrites:** Genuine same-field collisions keep `conflicts.status = 'OPEN'`, make zero mutations to `records`/`record_versions`/`change_log`, commit a `CONFLICT_RESOLUTION_BLOCKED` audit event, and return HTTP `409` with per-field Base/Server/Client values for explicit `MANUAL` resolution.

## 4. SQLite Transaction Safety & Additive Migration

- Every SQLite connection enforces `PRAGMA journal_mode = WAL`, `PRAGMA foreign_keys = ON`, `PRAGMA busy_timeout = 5000`, `PRAGMA synchronous = NORMAL`, and `isolation_level = None` (explicit SQLAlchemy transaction control).
- `DatabaseManager.write_transaction()` acquires SQLite's reserved write lock immediately (`BEGIN IMMEDIATE`), preventing classic read-to-write lock-upgrade deadlocks (`SQLITE_BUSY`) under concurrent updates.
- Any unexpected mid-transaction exception rolls back all mutated tables atomically (verified by fault-injection tests).
- `DatabaseManager.init_db()` runs an idempotent additive migration check on `sync_clients` (`is_active`, `deactivated_at`, `ix_sync_clients_is_active`), verified via `PRAGMA table_info` and `PRAGMA index_list` on legacy databases.

## 5. Incremental Synchronization & Tombstones

- Every committed state change (`CREATE`, `UPDATE`, `DELETE`, conflict resolution) appends to `change_log` with a globally monotonic `sync_seq` (`INTEGER PRIMARY KEY AUTOINCREMENT`), eliminating timestamp-resolution and clock-skew bugs.
- `GET /api/v1/sync/pull` fetches `limit + 1` rows ordered by `sync_seq ASC` inside a **consistent per-request SQLite WAL read snapshot** to compute exact `has_more` without acquiring a write lock on empty pages.
- Soft deletions (`DELETE`) emit `is_deleted = true` tombstones into `records`, `record_versions`, and `change_log` so offline clients reliably converge to the deleted state; updates and conflict resolutions cannot resurrect tombstones.

## 6. Cursor Safety (`last_synced_seq <= last_offered_seq`)

- `sync_clients` maintains two independent durable watermarks:
  - `last_offered_seq`: highest `sync_seq` actually delivered in a non-empty pull page (updated monotonically via conditional SQL `WHERE last_offered_seq < :offered`; untouched by empty pages).
  - `last_synced_seq`: highest `sync_seq` explicitly acknowledged via `POST /api/v1/sync/ack` (never advanced by `pull`).
- Enforced at **both** service and database (`CHECK (last_synced_seq <= last_offered_seq)`) levels:
  - Pulling beyond `last_offered_seq` fails (`400 INVALID_SYNC_CURSOR`).
  - Acknowledging beyond `last_offered_seq` fails (`400 ACK_BEYOND_OFFERED_SEQ`).
  - Backward acknowledgement fails (`409 BACKWARD_ACK_NOT_ALLOWED`).
  - Repeated acknowledgement of `last_synced_seq` is an idempotent no-op (`200 OK`, `advanced: false`).

## 7. Transactional Client-Scoped Idempotency

- Scoped uniquely by `(client_id, idempotency_key)` across `POST /api/v1/sync/push` (`operation_id`) and `POST`/`PUT`/`DELETE /api/v1/records*` (`Idempotency-Key` header).
- `domain/hashing.py` computes a SHA-256 hex digest over sorted-key canonical JSON (`operation_type`, `record_id`, `entity_type`, `base_version`, `payload`).
- Lookup and persistence execute inside the **same `BEGIN IMMEDIATE` transaction** as the mutation:
  - Matching key + matching hash -> replays exact original status (`201`, `200`, or persisted `409` conflict) with `X-Idempotent-Replay: true` / `replayed: true`.
  - Matching key + different hash -> `409 IDEMPOTENCY_PAYLOAD_MISMATCH` with zero state mutation.
  - Validation/404/crash failures never store a misleading completed idempotency entry.

## 8. Immutable Auditability

- `AuditRepository` is strictly append-only (no update or delete methods).
- Every client registration/deactivation, record creation/update/tombstone, conflict detection/blocking/resolution, and forward sync acknowledgement emits an immutable `audit_events` row carrying `correlation_id`, `idempotency_key`, `conflict_id`, version transitions, `sync_seq`, and forensic payload snapshots.
- Read-only `GET /api/v1/conflicts` and `GET /api/v1/audit` provide deterministic, filtered, paginated inspection without mutating state.

## 9. Concurrency Verification

Automated multi-threaded `threading.Barrier` race tests against file-backed WAL SQLite databases verify:
- Simultaneous conflicting updates on `v1` -> exactly `1` winner (`v2`) and `N-1` persisted `409` conflicts.
- Simultaneous conflict resolution attempts -> exactly `1` `200 RESOLVED` and `N-1` `409 CONFLICT_ALREADY_RESOLVED`.
- Simultaneous duplicate idempotency requests -> exactly `1` mutation executed and `N-1` replays.
- Simultaneous multi-client batch pushes -> serialized safely with zero `SQLITE_BUSY` crashes.
- Simultaneous mixed-sequence acknowledgements -> monotonic convergence to maximum offered sequence without ever moving backwards.

## 10. Known Limitations

1. **Single-Node SQLite Concurrency:** Writers serialize on a single SQLite file; horizontal multi-node write scaling is out of scope (PostgreSQL compatibility is a future design consideration).
2. **No Authentication / Authorization:** Client identity relies solely on request-supplied `client_id`; the web UI is explicitly labeled as a local development/demo operator console.
3. **Per-Request Pull Snapshot:** Each `GET /api/v1/sync/pull` request uses a consistent WAL read snapshot; there is no fixed upper snapshot pinned across separate HTTP requests in a multi-page pull cycle (new writes receive strictly higher `sync_seq` and appear cleanly on later pages).
4. **Atomic Array Merge Policy:** Divergent concurrent edits to the same JSON array require manual resolution rather than element-level OT/CRDT merging.
5. **Lazy Retention:** Expired `idempotency_keys` are pruned on key reuse, and tombstones/`change_log` rows are retained without a background compaction worker.
