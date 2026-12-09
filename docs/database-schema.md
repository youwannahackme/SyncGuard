# SyncGuard — Database Schema Documentation

## 1. Storage Engine Configuration

SyncGuard uses **SQLite** as its primary hackathon database via synchronous **SQLAlchemy 2.0**. Every SQLite connection applies the following runtime settings automatically on connect:

| PRAGMA / Setting | Configured Value | Purpose |
| :--- | :--- | :--- |
| `PRAGMA journal_mode` | `WAL` | Allows concurrent reads alongside writes and provides consistent read snapshots for pull pagination. |
| `PRAGMA foreign_keys` | `ON` (`1`) | Enforces referential integrity across all foreign keys at runtime. |
| `PRAGMA busy_timeout` | `5000` ms (configurable) | Allows concurrent writers to wait cleanly instead of failing immediately with `SQLITE_BUSY`. |
| `PRAGMA synchronous` | `NORMAL` | Balanced durability and write throughput under WAL mode. |
| Write Lock Mode | `BEGIN IMMEDIATE` | Acquires SQLite's reserved write lock at transaction start for mutating operations, preventing lock-upgrade deadlocks. |

### Migration Safety (Phase 4 Additive Migration)
`DatabaseManager.init_db()` runs `Base.metadata.create_all()` followed by an idempotent SQLite column check on `sync_clients`. If an existing Phase 1–3 SQLite database lacks `is_active` or `deactivated_at`, `init_db()` safely executes `ALTER TABLE sync_clients ADD COLUMN ...` with `DEFAULT 1` for `is_active` and creates `ix_sync_clients_is_active` without touching existing rows.

## 2. Entity-Relationship Overview

```mermaid
erDiagram
    sync_clients {
        string client_id PK
        string name
        bool is_active
        datetime deactivated_at
        int last_synced_seq
        int last_offered_seq
        datetime last_synced_at
        json metadata_json
        datetime created_at
        datetime updated_at
    }

    records {
        string id PK
        string entity_type
        json payload_json
        int version
        bool is_deleted
        datetime deleted_at
        string deleted_by
        string created_by
        string updated_by
        int last_sync_seq
        datetime created_at
        datetime updated_at
    }

    record_versions {
        int id PK
        string record_id FK
        int version
        json payload_json
        bool is_deleted
        string operation_type
        string client_id
        int sync_seq
        datetime created_at
    }

    change_log {
        int sync_seq PK
        string record_id FK
        string entity_type
        int version
        string operation_type
        json payload_json
        bool is_deleted
        string client_id
        datetime created_at
    }

    conflicts {
        string id PK
        string record_id FK
        string conflict_type
        string status
        string resolution_strategy
        string client_id
        int base_version
        int server_version
        int resulting_version
        json base_payload_json
        json server_payload_json
        json client_payload_json
        json resolved_payload_json
        json conflicting_fields_json
        text resolution_notes
        string resolved_by
        datetime resolved_at
        datetime created_at
    }

    idempotency_keys {
        int id PK
        string client_id
        string idempotency_key
        string request_hash
        int http_status
        json response_body_json
        datetime created_at
        datetime expires_at
    }

    audit_events {
        int id PK
        string correlation_id
        string record_id
        string entity_type
        string client_id
        string idempotency_key
        string event_type
        string outcome
        int base_version
        int previous_version
        int resulting_version
        int sync_seq
        string conflict_id FK
        json details_json
        datetime created_at
    }

    records ||--o{ record_versions : "has immutable snapshots"
    records ||--o{ change_log : "emits ordered deltas"
    records ||--o{ conflicts : "records conflicts"
    conflicts ||--o{ audit_events : "audited by"
```

## 3. Table Specifications

### 3.1 `sync_clients`
Tracks registered synchronization clients, active status, and durable cursor watermarks.
- **Primary Key:** `client_id` (`VARCHAR(128)`)
- **Key Columns:** `name`, `is_active` (`BOOLEAN NOT NULL DEFAULT 1`), `deactivated_at`, `last_synced_seq`, `last_offered_seq`, `last_synced_at`, `metadata_json`, `created_at`, `updated_at`
- **Check Constraints:**
  - `last_synced_seq >= 0`
  - `last_offered_seq >= 0`
  - `last_synced_seq <= last_offered_seq` *(database-level enforcement preventing acknowledgement beyond sequences actually delivered)*
- **Indexes:** `ix_sync_clients_is_active (is_active)`

### 3.2 `records`
Stores the authoritative current state (and tombstone metadata) of every synchronized record.
- **Primary Key:** `id` (`VARCHAR(128)`)
- **Key Columns:** `entity_type`, `payload_json`, `version`, `is_deleted`, `deleted_at`, `deleted_by`, `created_by`, `updated_by`, `last_sync_seq`, `created_at`, `updated_at`
- **Check Constraints:** `version >= 1`, `last_sync_seq >= 0`
- **Indexes:** `ix_records_entity_type_is_deleted (entity_type, is_deleted)`, `ix_records_last_sync_seq (last_sync_seq)`

### 3.3 `record_versions`
Immutable per-version snapshot history enabling point-in-time inspection and exact `base_version` lookup for `THREE_WAY_MERGE`.
- **Primary Key:** `id` (`INTEGER PRIMARY KEY AUTOINCREMENT`)
- **Foreign Keys:** `record_id` -> `records.id` (`ON DELETE RESTRICT`)
- **Unique Constraints:** `uq_record_versions_record_id_version (record_id, version)`
- **Check Constraints:** `version >= 1`
- **Indexes:** `ix_record_versions_record_id_sync_seq (record_id, sync_seq)`

### 3.4 `change_log`
Append-only globally ordered synchronization delta stream powering `GET /api/v1/sync/pull`.
- **Primary Key:** `sync_seq` (`INTEGER PRIMARY KEY AUTOINCREMENT` — strictly monotonic, never reused)
- **Foreign Keys:** `record_id` -> `records.id` (`ON DELETE RESTRICT`)
- **Check Constraints:** `version >= 1`
- **Indexes:** `ix_change_log_entity_type_sync_seq (entity_type, sync_seq)`, `ix_change_log_record_id_sync_seq (record_id, sync_seq)`

### 3.5 `conflicts`
Stores complete conflict forensics and resolution outcomes so conflicting updates are never silently lost.
- **Primary Key:** `id` (`VARCHAR(64)`)
- **Foreign Keys:** `record_id` -> `records.id` (`ON DELETE RESTRICT`)
- **Check Constraints:** `base_version >= 0`, `server_version >= 1`
- **Indexes:**
  - `ix_conflicts_record_id_status (record_id, status)`
  - `ix_conflicts_client_id_created_at (client_id, created_at)`
  - `ix_conflicts_status_created_at (status, created_at)`

### 3.6 `idempotency_keys`
Provides crash-safe deduplication and payload-mismatch detection for retried mutations on `/api/v1/records` and `/api/v1/sync/push`.
- **Primary Key:** `id` (`INTEGER PRIMARY KEY AUTOINCREMENT`)
- **Key Columns:** `client_id`, `idempotency_key`, `request_hash` (`VARCHAR(64)` SHA-256 hex digest), `http_status`, `response_body_json`, `created_at`, `expires_at`
- **Unique Constraints:** `uq_idempotency_keys_client_key (client_id, idempotency_key)`
- **Indexes:** `ix_idempotency_keys_expires_at (expires_at)`
- **Retention Consideration:** Keys expire after `SYNCGUARD_IDEMPOTENCY_TTL_HOURS` (default `24h`). Expired entries are automatically purged on key reuse; production deployments should also schedule periodic cleanup (`DELETE FROM idempotency_keys WHERE expires_at <= CURRENT_TIMESTAMP`).

### 3.7 `audit_events`
Strictly append-only audit trail recording client registration/deactivation, record creates/updates/tombstones, conflict detections/resolutions, and forward sync acknowledgements.
- **Primary Key:** `id` (`INTEGER PRIMARY KEY AUTOINCREMENT`)
- **Foreign Keys:** `conflict_id` -> `conflicts.id` (`ON DELETE RESTRICT`, nullable)
- **Design Note:** `record_id` and `client_id` are indexed without hard foreign keys so failed or rejected requests referencing unknown records or unregistered clients can still be audited safely.
- **Indexes:**
  - `ix_audit_events_record_id_created_at (record_id, created_at)`
  - `ix_audit_events_client_id_created_at (client_id, created_at)`
  - `ix_audit_events_event_type_created_at (event_type, created_at)`
  - `ix_audit_events_conflict_id (conflict_id)`
