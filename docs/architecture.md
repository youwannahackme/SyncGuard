# SyncGuard — System Architecture

## 1. Overview

SyncGuard is a backend real-time data synchronization engine built for **CloudForge AI Hackathon 2026**. It is implemented as a layered modular monolith using **Python 3.11**, **FastAPI**, **Pydantic v2**, **SQLAlchemy 2.0 (synchronous)**, and **SQLite in WAL mode**.

> **Deployment & Database Assumptions:** SyncGuard targets a **single-node SQLite (WAL mode)** deployment. It does **not** claim multi-server distributed consensus or cross-node horizontal write scaling. Standard SQLAlchemy 2.0 abstractions are used so PostgreSQL compatibility remains a future design consideration, not a currently verified guarantee.

## 2. System Architecture Diagram

```mermaid
flowchart TB
    subgraph ClientTier["Clients & Local Web Operator Console"]
        UI["Browser Operator Dashboard<br/>(HTML5 / CSS3 / ES2022 Modules<br/>Overview · Clients · Records · Sync · Conflicts · Audit)"]
        APIJS["Centralized Frontend API Client<br/>(web/js/api.js — JSON, 4xx/5xx, Replay Headers)"]
        EXT["External Sync Clients<br/>(HTTP / JSON + Idempotency-Key + client_id)"]
        UI --> APIJS
    end

    subgraph ApiLayer["FastAPI Application Layer (src/syncguard/main.py & api/)"]
        MW["Middleware & Error Handling<br/>(X-Correlation-ID · Uniform ErrorResponse · StaticFiles)"]
        R_CLI["Clients Router<br/>(/api/v1/clients)"]
        R_REC["Records Router<br/>(/api/v1/records)"]
        R_SYN["Sync Router<br/>(/api/v1/sync/push · pull · ack)"]
        R_CON["Conflicts Router<br/>(/api/v1/conflicts · resolve)"]
        R_AUD["Audit & Dashboard Routers<br/>(/api/v1/audit · /dashboard/summary · /health)"]
        SCH["Pydantic v2 Schemas<br/>(Strict Input/Output Validation & OpenAPI 3.1)"]
    end

    subgraph ServiceLayer["Services & Pure Domain Logic (services/ & domain/)"]
        SVC_CLI["ClientService<br/>(Register · Lookup · Deactivate)"]
        SVC_ENG["SyncEngineService<br/>(Atomic CRUD · Tombstones · Conflict Persistence · Idempotency)"]
        SVC_PRO["SyncProtocolService<br/>(WAL Snapshot Pull · Bounded Ack · Partial Batch Push)"]
        SVC_RES["ConflictResolutionService<br/>(LWW · THREE_WAY_MERGE · MANUAL)"]
        SVC_QRY["QueryService<br/>(Read-Only Conflict, Audit & Summary Queries)"]
        DOM_MRG["domain/merge.py<br/>(Pure Recursive 3-Way JSON Merge)"]
        DOM_HSH["domain/hashing.py<br/>(Canonical Sorted-Key SHA-256)"]
    end

    subgraph RepoLayer["Persistence & Transaction Layer (repositories/ & db/)"]
        TX["DatabaseManager<br/>(SQLite WAL · FK ON · BEGIN IMMEDIATE write_transaction)"]
        REP_CLI["ClientRepository"]
        REP_REC["RecordRepository"]
        REP_CHG["ChangeLogRepository"]
        REP_CON["ConflictRepository"]
        REP_IDM["IdempotencyRepository"]
        REP_AUD["AuditRepository (Append-Only)"]
    end

    subgraph SQLiteDB["SQLite Database (WAL Mode · Foreign Keys ON)"]
        T_CLI[("sync_clients<br/>(is_active · last_synced_seq &lt;= last_offered_seq)")]
        T_REC[("records<br/>(version · is_deleted tombstones · last_sync_seq)")]
        T_VER[("record_versions<br/>(Immutable Version Snapshots)")]
        T_CHG[("change_log<br/>(Monotonic AUTOINCREMENT sync_seq)")]
        T_CON[("conflicts<br/>(Base / Server / Client / Resolved Evidence)")]
        T_IDM[("idempotency_keys<br/>(UNIQUE client_id + key · SHA-256 hash)")]
        T_AUD[("audit_events<br/>(Immutable Append-Only Ledger)")]
    end

    APIJS --> MW
    EXT --> MW
    MW --> SCH
    SCH --> R_CLI & R_REC & R_SYN & R_CON & R_AUD

    R_CLI --> SVC_CLI
    R_REC --> SVC_ENG
    R_SYN --> SVC_PRO
    R_CON --> SVC_RES
    R_CON --> SVC_QRY
    R_AUD --> SVC_QRY

    SVC_PRO --> SVC_ENG
    SVC_ENG --> DOM_HSH
    SVC_RES --> DOM_MRG

    SVC_CLI --> TX
    SVC_ENG --> TX
    SVC_PRO --> TX
    SVC_RES --> TX
    SVC_QRY --> TX

    TX --> REP_CLI & REP_REC & REP_CHG & REP_CON & REP_IDM & REP_AUD

    REP_CLI --> T_CLI
    REP_REC --> T_REC
    REP_REC --> T_VER
    REP_CHG --> T_CHG
    REP_CON --> T_CON
    REP_IDM --> T_IDM
    REP_AUD --> T_AUD
```

### Client Synchronization Flow

```mermaid
sequenceDiagram
    participant C as Sync Client / Browser
    participant API as FastAPI + SyncProtocolService
    participant ENG as SyncEngineService
    participant DB as SQLite (WAL / BEGIN IMMEDIATE)

    C->>API: POST /api/v1/clients/register
    API->>DB: Insert sync_clients (synced=0, offered=0)
    API-->>C: 201 Created

    C->>API: POST /api/v1/sync/push (operations[] with operation_id)
    loop Per Operation (Independent Atomic TX)
        API->>ENG: Execute CREATE / UPDATE / DELETE + Idempotency check
        ENG->>DB: BEGIN IMMEDIATE -> Guard version -> Update records + record_versions + change_log + audit_events + idempotency_keys -> COMMIT
        Note over ENG,DB: On stale version: commit conflicts + audit_events + idempotency_keys (409) BEFORE returning CONFLICT
    end
    API-->>C: 200 OK (per-operation APPLIED / CONFLICT / REPLAYED)

    C->>API: GET /api/v1/sync/pull?client_id=...&cursor=0&limit=2
    API->>DB: Consistent WAL read snapshot (change_log WHERE sync_seq > cursor LIMIT N+1)
    API->>DB: Monotonic conditional update last_offered_seq (only if delivered > 0)
    API-->>C: 200 OK (changes[], next_cursor, has_more, last_offered_seq, last_synced_seq unchanged)

    C->>API: POST /api/v1/sync/ack (ack_seq <= last_offered_seq)
    API->>DB: BEGIN IMMEDIATE -> Guard synced < ack <= offered -> Update last_synced_seq + SYNC_ACKED audit
    API-->>C: 200 OK (advanced=true)
```

## 3. Client Registration & Identity Model (Phase 4A)

- **`POST /api/v1/clients/register`** registers an active client (`is_active = true`, `last_synced_seq = 0`, `last_offered_seq = 0`) and returns `201 Created`. Re-submitting an existing `client_id` deterministically returns `200 OK` (`already_registered = true`) with all existing cursors and status intact—never resetting sync progress or silently reactivating an inactive client.
- **`GET /api/v1/clients/{client_id}`** returns current cursor watermarks and active status (`404` if unregistered).
- **`POST /api/v1/clients/{client_id}/deactivate`** transitions `is_active` to `false` with a `deactivated_at` timestamp and logs `CLIENT_DEACTIVATED`, blocking future pull/ack/push requests (`403 CLIENT_INACTIVE`) while preserving all historical records, conflicts, change logs, and audit events.
- **Authentication Limitation:** Client identity is currently established solely by the `client_id` value supplied in requests; there is no cryptographic authentication (JWT, mTLS, or API keys) in this phase.

## 4. Incremental Sync Protocol & Cursor Semantics (Phases 4B–4D)

### 4.1 Cursor Semantics (`last_synced_seq` vs `last_offered_seq`)

| Cursor Field | Meaning | Modified By |
| :--- | :--- | :--- |
| **`last_synced_seq`** | Highest `change_log.sync_seq` durably **acknowledged** by the client after local persistence. | `POST /api/v1/sync/ack` ONLY (never by `pull`). |
| **`last_offered_seq`** | Highest `change_log.sync_seq` actually **delivered** to the client in a non-empty pull page. | `GET /api/v1/sync/pull` ONLY (monotonic `last_offered_seq < delivered`). |

**Safety Invariants (enforced in both service logic and DB `CHECK (last_synced_seq <= last_offered_seq)`):**
1. Pulling changes **never** counts as acknowledgement (`last_synced_seq` stays unchanged).
2. An empty pull page **never** advances `last_offered_seq` to the global latest sequence.
3. A client **cannot** pull from a `cursor > last_offered_seq` (`400 INVALID_SYNC_CURSOR`), preventing accidental or malicious skipping of undelivered changes.
4. A client **cannot** acknowledge `ack_seq > last_offered_seq` (`400 ACK_BEYOND_OFFERED_SEQ`) or move backwards `ack_seq < last_synced_seq` (`409 BACKWARD_ACK_NOT_ALLOWED`).
5. Repeated acknowledgement of the current `last_synced_seq` is idempotent (`200 OK`, `advanced: false`).

**Worked Example:**
1. Server has committed `change_log` sequences `1..5`. Client `edge-1` registers: `last_synced_seq = 0`, `last_offered_seq = 0`.
2. `GET /api/v1/sync/pull?client_id=edge-1&limit=2` returns `sync_seq` `[1, 2]`, `next_cursor = 2`, `has_more = true`, `last_offered_seq = 2`, `last_synced_seq = 0`.
3. `POST /api/v1/sync/ack` with `ack_seq = 4` fails with `400 ACK_BEYOND_OFFERED_SEQ` (only up to `2` was delivered).
4. `GET /api/v1/sync/pull?client_id=edge-1&cursor=2&limit=2` returns `[3, 4]`, `next_cursor = 4`, `has_more = true`, `last_offered_seq = 4`, `last_synced_seq = 0`.
5. Client crashes before persisting `[3, 4]` -> on restart, client pulls with default cursor (`last_synced_seq = 0`) and safely re-receives `[1, 2]` without losing anything!
6. Once persisted locally, client calls `POST /api/v1/sync/ack` with `ack_seq = 4` -> `last_synced_seq` advances atomically `0 -> 4` and `SYNC_ACKED` is recorded in `audit_events`.

### 4.2 Pagination Consistency Under Concurrent Writes

`GET /api/v1/sync/pull` reads `sync_clients` and fetches `limit + 1` rows from `change_log WHERE sync_seq > start_cursor ORDER BY sync_seq ASC` inside a single SQLite WAL read transaction snapshot:
- **Snapshot Guarantee (Accurate Scope):** Every individual pull request executes against a **consistent per-request SQLite WAL read snapshot** (so `changes` and `has_more = len(rows) > limit` are always mutually consistent). It does **not** hold a fixed upper snapshot boundary across separate HTTP requests in a multi-page cycle; newly committed writes receive strictly greater monotonic `sync_seq` values (`INTEGER PRIMARY KEY AUTOINCREMENT`) and appear cleanly on subsequent pages (`cursor = next_cursor`) with zero skipped or duplicated changes.
- Empty pages require **zero** write locks and never advance `last_offered_seq`; non-empty pages only acquire a brief `BEGIN IMMEDIATE` write lock when `highest_delivered_seq > last_offered_seq`, using a conditional SQL update (`WHERE last_offered_seq < :offered`).

### 4.3 Tombstone Propagation

Deletes never hard-remove rows from `records` or `change_log`. `DELETE` creates a versioned tombstone (`is_deleted = true`, `version + 1`) and appends a `DELETE` entry to `change_log`. `GET /api/v1/sync/pull` always delivers `DELETE` tombstones in exact sequence order so offline clients converge cleanly to the deleted state.

### 4.4 Batch Push (`POST /api/v1/sync/push`) & Conflict Handling

- **Batch Semantics:** **`PARTIAL_PER_OPERATION`** (explicitly non-atomic across items in the batch). Each operation (1–100 per request) executes in its own atomic `BEGIN IMMEDIATE` transaction via `SyncEngineService`.
- **Rationale:** Offline clients often accumulate independent local changes across multiple records. If operation #2 fails validation or operation #3 hits a `STALE_UPDATE` conflict, valid operations #1 and #4 still commit cleanly and each item reports its exact status (`APPLIED`, `CONFLICT`, `VALIDATION_ERROR`, `IDEMPOTENCY_CONFLICT`, `ERROR`).
- **Conflict Persistence:** Stale updates, create collisions, and delete/update races inside `push` persist full `Conflict` and `AuditEvent` rows before returning inline `status = "CONFLICT"` with `conflict_id` and server state—ready for Phase 3 conflict resolution (`POST /api/v1/conflicts/{conflict_id}/resolve`).

## 5. Idempotency Architecture (Phase 4E)

- **Supported Surfaces:**
  - `POST /api/v1/sync/push` (mandatory per-operation `operation_id`).
  - Direct client mutation endpoints `POST /api/v1/records`, `PUT /api/v1/records/{id}`, `DELETE /api/v1/records/{id}` (optional `Idempotency-Key` HTTP header).
  - Administrative conflict resolution (`POST /api/v1/conflicts/{id}/resolve`) is intentionally excluded from client-scoped idempotency because it is already protected by strict single-resolution state guards (`status == 'OPEN'`).
- **Key Scope:** Uniquely scoped by `(client_id, idempotency_key)` (`UNIQUE` constraint in `idempotency_keys`), allowing different clients to use identical keys independently.
- **Canonical Request Hashing:** `domain/hashing.py` computes a SHA-256 hex digest over sorted-key canonical JSON (`operation_type`, `record_id`, `entity_type`, `base_version`, `payload`). Dict key order does not affect the hash, while value or type differences (`True` vs `1`) produce distinct hashes.
- **Transactional Consistency & Replay:**
  - Lookup and persistence happen inside the **same `BEGIN IMMEDIATE` transaction** as the record mutation.
  - Matching `(client_id, key, request_hash)` replays the exact original HTTP status (`201`, `200`, or persisted `409` conflict) and body without re-executing the mutation (setting `X-Idempotent-Replay: true` header on `/records` and `replayed: true` on `/sync/push`).
  - Matching `(client_id, key)` with a **different** `request_hash` returns `409 IDEMPOTENCY_PAYLOAD_MISMATCH` without modifying state.
  - Failed validations (`422`), missing records (`404`), invalid future versions (`400`), inactive clients (`403`), and unexpected errors (`500`/`503`) roll back or exit without storing a completed idempotency entry.
  - Under concurrent duplicate requests, SQLite `BEGIN IMMEDIATE` serializes access so exactly one worker executes the mutation and all other concurrent callers replay the committed result.
- **Retention:** Entries carry `expires_at = created_at + SYNCGUARD_IDEMPOTENCY_TTL_HOURS` (default `24h`). Expired rows are evicted on reuse; production deployments should periodically prune expired rows.

## 6. Conflict-Resolution Strategies (Phase 3)

Conflict resolution operates on `OPEN` conflicts via `POST /api/v1/conflicts/{conflict_id}/resolve` with strict server-version revalidation (`record.version == conflict.server_version`), single-resolution SQL guards (`WHERE status = 'OPEN'`), and tombstone protection:
- **`LATEST_WRITE_WINS`:** Full-record replacement applying persisted `client_payload_json` using server-accepted resolution order (never client clocks), preserving original server and client payloads.
- **`THREE_WAY_MERGE`:** Pure recursive field-level JSON merge (`domain/merge.py`) comparing `base` (`record_versions`), `server`, and `client` snapshots; merges disjoint additions/modifications/removals and nested objects; treats JSON arrays atomically; keeps conflicts `OPEN` (`409`) whenever genuine same-field collisions exist.
- **`MANUAL`:** Resolves an `OPEN` conflict using an explicit `merged_payload` while keeping full historical conflict evidence intact.

## 7. Read-Only Query APIs & Operator Dashboard (Phases 4F & 5)

- **`GET /api/v1/clients`** — Read-only paginated list of registered clients (`is_active` filter, `limit <= 200`, deterministic `(created_at ASC, client_id ASC)` order).
- **`GET /api/v1/dashboard/summary`** — Single-snapshot read-only operational aggregate returning live client, record, conflict, and `latest_sync_seq` counts plus recent `change_log` and `audit_events` activity.
- **`GET /api/v1/conflicts`** — Paginated (`limit <= 200`, `offset >= 0`), deterministically ordered by `(created_at ASC, id ASC)`, filterable by `status`, `record_id`, `client_id`, `conflict_type`, and `created_from`/`created_to`.
- **`GET /api/v1/audit`** — Paginated (`limit <= 200`, `offset >= 0`), deterministically ordered by `id ASC`, filterable by `record_id`, `client_id`, `event_type`, `outcome`, `conflict_id`, and `created_from`/`created_to`.
- **Web Operator Console (`src/syncguard/web/`):** Modular vanilla HTML5 + CSS3 + ES2022 JavaScript served directly through FastAPI (`/` and `/dashboard`, with static assets at `/static/*`). Every view (Overview, Clients, Records Explorer, Sync Console, Conflict Management, Audit Log) communicates exclusively through a centralized API client (`js/api.js`) with zero fabricated data and zero external Node/npm build dependencies.

## 8. Known Limitations & Deployment Assumptions

1. **Single-Node SQLite Concurrency:** SQLite WAL + `BEGIN IMMEDIATE` provides strict ACID serialization on a single host, but serializes concurrent writers globally per DB file; multi-node active-active scaling requires a server database (e.g., PostgreSQL) and is not supported in this SQLite runtime.
2. **No Authentication / Authorization Layer:** Client identity relies solely on `client_id`. Any caller knowing a registered active `client_id` can act as that client; production deployments must bind `client_id` to verified tokens/credentials.
3. **Full-Record LWW & Atomic Array Semantics:** `LATEST_WRITE_WINS` replaces the entire record; `THREE_WAY_MERGE` treats JSON arrays atomically rather than performing element-level OT/CRDT merging.
4. **No Background Compaction Worker:** Expired `idempotency_keys` are cleaned lazily on key reuse, and tombstones/`change_log` entries are retained indefinitely (no automatic garbage collection watermark yet).
