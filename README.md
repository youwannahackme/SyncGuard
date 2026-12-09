# SyncGuard — Real-Time Data Synchronization Engine & Operator Console

[![Python 3.11](https://img.shields.io/badge/Python-3.11-3776AB?logo=python&logoColor=white)](https://www.python.org/)
[![FastAPI](https://img.shields.io/badge/FastAPI-0.153.0-009688?logo=fastapi&logoColor=white)](https://fastapi.tiangolo.com/)
[![SQLAlchemy 2.0](https://img.shields.io/badge/SQLAlchemy-2.0.23-D71F00)](https://www.sqlalchemy.org/)
[![SQLite WAL](https://img.shields.io/badge/SQLite-WAL%20Mode-003B57?logo=sqlite&logoColor=white)](https://www.sqlite.org/wal.html)
[![Tests](https://img.shields.io/badge/Pytest-60%20Passed-2E7D32)](#testing--quality-verification)
[![Code Style: Ruff](https://img.shields.io/badge/Lint%20%26%20Format-Ruff%20Clean-261230)](https://docs.astral.sh/ruff/)

**SyncGuard** is an ACID-backed real-time data synchronization engine paired with a live, zero-build **Web Operator Console**, engineered for **CloudForge AI Hackathon 2026**.

Unlike naive CRUD APIs that silently overwrite concurrent edits, drop deletions for offline clients, or duplicate retried requests, SyncGuard enforces strict optimistic version control, persists full conflict forensics *before* returning HTTP `409`, resolves divergence with explainable strategies (`LATEST_WRITE_WINS`, recursive `THREE_WAY_MERGE`, and `MANUAL`), streams monotonic incremental deltas with crash-safe bounded acknowledgements, guarantees transactional client-scoped idempotency, and records every state transition in an immutable append-only audit ledger.

---

## Table of Contents

- [Why SyncGuard](#why-syncguard)
- [Core Capabilities](#core-capabilities)
- [System Architecture](#system-architecture)
- [Quick Start (Windows PowerShell 5.1)](#quick-start-windows-powershell-51)
- [Web Operator Console](#web-operator-console)
- [API Reference](#api-reference)
- [Repository Structure](#repository-structure)
- [Configuration](#configuration)
- [Testing & Quality Verification](#testing--quality-verification)
- [Honest Scope & Known Limitations](#honest-scope--known-limitations)
- [Documentation](#documentation)

---

## Why SyncGuard

| Synchronization Failure Mode | How SyncGuard Solves It |
| :--- | :--- |
| **Silent Lost Updates** | Every `UPDATE`/`DELETE` requires an explicit `base_version`, enforced by guarded SQL (`WHERE id = :id AND version = :expected AND is_deleted = 0`) inside serialized `BEGIN IMMEDIATE` transactions. |
| **Vanished Conflict Evidence** | Stale or colliding mutations commit full Base / Server / Client snapshots and audit records **before** returning HTTP `409 Conflict`—conflicts are never rolled back or silently dropped. |
| **Untrusted Client Clocks** | Ordering relies strictly on per-record monotonic `version` integers and a global `change_log.sync_seq` (`AUTOINCREMENT`), never client timestamps. |
| **Blind Overwrites During Merge** | Pure recursive `THREE_WAY_MERGE` merges disjoint nested JSON edits cleanly while blocking genuine same-field and divergent array collisions as `OPEN` conflicts for safe `MANUAL` resolution. |
| **Offline Ghost Records** | Deletions create soft-delete tombstones (`is_deleted = true`) propagated via `change_log`; stale updates and conflict resolutions can never resurrect deleted records. |
| **Network Retries & Duplicate Writes** | Client-scoped `(client_id, idempotency_key)` deduplication with canonical sorted-key SHA-256 hashing replays exact original responses (`X-Idempotent-Replay: true`) and rejects tampered payloads (`409`). |
| **Cursor Drift & Skipped Deltas** | `sync_clients` separates `last_offered_seq` (pull delivery) from `last_synced_seq` (explicit ack) with DB `CHECK (last_synced_seq <= last_offered_seq)` so clients can never skip undelivered changes. |

---

## Core Capabilities

- **Versioned Record Engine:** `CREATE`, `GET`, paginated `LIST` (with optional tombstones), `UPDATE`, and tombstone `DELETE` with immutable snapshots in `record_versions`.
- **Five-Topology Conflict Detection:** Classifies and persists `STALE_UPDATE`, `CREATE_COLLISION`, `UPDATE_ON_DELETED`, `DELETE_ON_UPDATED`, and `CONCURRENT_DELETE`.
- **Three Explainable Resolution Strategies:**
  - `LATEST_WRITE_WINS` — Server-order full-record replacement preserving prior server and incoming payloads in conflict & audit records.
  - `THREE_WAY_MERGE` — Recursive field-level JSON merge across Base, Server, and Client snapshots (`_MISSING` vs `null` safe, `bool` vs `int` safe, atomic array conflict protection).
  - `MANUAL` — Operator-supplied `merged_payload` with strict server-version revalidation (`409 STALE_CONFLICT` if the record changed since conflict capture).
- **Incremental Sync Protocol:**
  - Idempotent client registration (`201` new / `200` existing without resetting cursors) and history-preserving deactivation.
  - Consistent per-request SQLite WAL read snapshot pagination (`GET /api/v1/sync/pull`).
  - Bounded monotonic acknowledgement (`POST /api/v1/sync/ack`).
  - Independent per-operation batch push (`POST /api/v1/sync/push`, `PARTIAL_PER_OPERATION`).
- **Transactional Idempotency:** Supported on both `POST`/`PUT`/`DELETE /api/v1/records*` (`Idempotency-Key` header) and `POST /api/v1/sync/push` (`operation_id`).
- **Read-Only Audit & Inspection APIs:** Deterministic filtered & paginated `GET /api/v1/conflicts`, `GET /api/v1/audit`, `GET /api/v1/clients`, and `GET /api/v1/dashboard/summary`.
- **Live Web Operator Console:** Clean light-theme SaaS interface served directly by FastAPI (`/` and `/dashboard`) using modular vanilla HTML5, CSS3, and ES2022 JavaScript—**zero Node.js/npm build step required**.

---

## System Architecture

```mermaid
flowchart TB
    subgraph Clients["Clients and Local Web Operator Console"]
        UI["Web Operator Dashboard - HTML5 / CSS3 / ES2022"]
        EXT["External Sync Clients - HTTP / JSON"]
    end

    subgraph API["FastAPI Application Layer"]
        MW["Middleware and Uniform Error Handling"]
        RTR["Routers - Clients, Records, Sync, Conflicts, Audit, Dashboard, Health"]
        SCH["Pydantic v2 Schemas and OpenAPI 3.1"]
    end

    subgraph Core["Services and Pure Domain Logic"]
        SVC["Services - SyncEngine, ConflictResolution, SyncProtocol, Client, Query"]
        DOM["Pure Domain - Recursive 3-Way Merge and Canonical SHA-256 Hashing"]
    end

    subgraph Data["Persistence and SQLite WAL Layer"]
        TX["DatabaseManager - WAL Mode, FK ON, BEGIN IMMEDIATE"]
        REPO["Repositories - Client, Record, ChangeLog, Conflict, Idempotency, Append-Only Audit"]
        DB[("SQLite 7-Table Schema - sync_clients, records, record_versions, change_log, conflicts, idempotency_keys, audit_events")]
    end

    UI --> MW
    EXT --> MW
    MW --> SCH
    SCH --> RTR
    RTR --> SVC
    SVC --> DOM
    SVC --> TX
    TX --> REPO
    REPO --> DB
```

For full component diagrams, sequence diagrams, and table-level constraints, see [docs/architecture.md](docs/architecture.md) and [docs/database-schema.md](docs/database-schema.md).

---

## Quick Start (Windows PowerShell 5.1)

### Prerequisites
- **Python 3.11** (verified on Python 3.11.3)
- No Node.js, Docker, Redis, or external database server required.

### 1. Create and Activate the Virtual Environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

### 2. Install Pinned Dependencies

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

### 3. Configure Environment (Optional)

SyncGuard works out of the box with defaults (`sqlite:///./data/syncguard.db`). To customize settings locally:

```powershell
Copy-Item .env.example .env
```

### 4. Start the Application

```powershell
.\.venv\Scripts\uvicorn.exe syncguard.main:app --app-dir src --host 127.0.0.1 --port 8000
```

> **macOS / Linux note:** Replace `.\.venv\Scripts\...` with `./.venv/bin/python` and `./.venv/bin/uvicorn` using the same flags.

### Local Service URLs

| Surface | URL | Purpose |
| :--- | :--- | :--- |
| **Web Operator Dashboard** | `http://127.0.0.1:8000/` | Live operator console (also served at `/dashboard`) |
| **Swagger UI (OpenAPI)** | `http://127.0.0.1:8000/docs` | Interactive API documentation and request explorer |
| **ReDoc Reference** | `http://127.0.0.1:8000/redoc` | Clean OpenAPI specification reference |
| **Health Check** | `http://127.0.0.1:8000/health` | Liveness, SQLite WAL/FK verification, and schema status |

---

## Web Operator Console

The local dashboard is served directly by FastAPI with zero mocked data—every metric, table, and action calls the live SyncGuard API:

| Section | Route | Live Capabilities |
| :--- | :--- | :--- |
| **Overview** | `#overview` | Real-time API health badge, SQLite WAL/FK readiness, aggregate counts (`active_clients`, `active_records`, `open_conflicts`, `latest_sync_seq`), and recent activity feeds. |
| **Clients** | `#clients` | Register new clients, verify idempotent re-registration preserving cursors, lookup by ID, filter/paginate, and deactivate clients without erasing history. |
| **Records** | `#records` | Paginated explorer with entity-type & tombstone filters, JSON viewer/validator, Create/Edit/Soft-Delete modals, and optional `Idempotency-Key` support. |
| **Sync Console** | `#sync` | Interactive playground for **Batch Push**, **Paginated Pull** (`Next Page` driven strictly by backend `next_cursor`), **Bounded Acknowledgement**, and a 3-step **Idempotency Replay & Mismatch Demo**. |
| **Conflicts** | `#conflicts` | Filterable conflict queue with side-by-side **Base / Server / Client** payload comparison, `THREE_WAY_MERGE` (with blocked same-field breakdown), `MANUAL` JSON editor, and confirmed `LATEST_WRITE_WINS`. |
| **Audit Log** | `#audit` | Strictly read-only, paginated forensic ledger filterable by `record_id`, `client_id`, `event_type`, `outcome`, `conflict_id`, and ISO date window with expandable JSON details. |

For the complete **13-step deterministic live judging walkthrough** (both UI steps and verified PowerShell 5.1 commands), see [docs/HACKATHON_DEMO.md](docs/HACKATHON_DEMO.md).

---

## API Reference

### Health & Dashboard Summary

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/`, `/dashboard` | Serve the Web Operator Console SPA |
| `GET` | `/health` | Verify database connectivity, SQLite WAL mode, `foreign_keys`, and 7-table schema |
| `GET` | `/api/v1/dashboard/summary` | Single-snapshot read-only aggregate counters and recent change/audit previews |

### Client Management

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/clients/register` | Idempotent client registration (`201` created, `200` existing preserving sync cursors) |
| `GET` | `/api/v1/clients` | Read-only paginated client listing with optional `is_active` filter |
| `GET` | `/api/v1/clients/{client_id}` | Inspect client status, `last_synced_seq`, and `last_offered_seq` |
| `POST` | `/api/v1/clients/{client_id}/deactivate` | Deactivate client (blocks future sync calls without deleting audit or sync history) |

### Versioned Records (Optional `Idempotency-Key` Header on Mutations)

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/records` | Create a record at `v1` with initial immutable snapshot; `409 CREATE_COLLISION` on duplicate ID |
| `GET` | `/api/v1/records` | List records with `entity_type`, `include_deleted`, `limit`, and `offset` parameters |
| `GET` | `/api/v1/records/{record_id}` | Retrieve authoritative record state including `version`, `last_sync_seq`, and `is_deleted` |
| `PUT` | `/api/v1/records/{record_id}` | Version-guarded update (`base_version` required); persists conflict before returning `409` on stale state |
| `DELETE` | `/api/v1/records/{record_id}` | Version-guarded soft-delete producing a tombstone (`is_deleted = true`) |

### Incremental Synchronization Protocol

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `POST` | `/api/v1/sync/push` | Batch push (`PARTIAL_PER_OPERATION`) with per-operation `operation_id` idempotency |
| `GET` | `/api/v1/sync/pull` | Consistent per-request snapshot pull (`client_id`, `cursor`, `limit`); updates `last_offered_seq` only on delivered changes |
| `POST` | `/api/v1/sync/ack` | Bounded monotonic acknowledgement (`last_synced_seq <= ack_seq <= last_offered_seq`) |

### Conflicts & Audit Trail

| Method | Endpoint | Description |
| :--- | :--- | :--- |
| `GET` | `/api/v1/conflicts` | Read-only filtered, paginated conflict inspection (`status`, `record_id`, `client_id`, `conflict_type`, date range) |
| `POST` | `/api/v1/conflicts/{conflict_id}/resolve` | Resolve `OPEN` conflict via `LATEST_WRITE_WINS`, `THREE_WAY_MERGE`, or `MANUAL` |
| `GET` | `/api/v1/audit` | Read-only filtered, paginated immutable audit ledger (`record_id`, `client_id`, `event_type`, `outcome`, `conflict_id`, date range) |

---

## Repository Structure

```text
.
├── .env.example                        # Environment configuration template
├── .gitignore                          # Excludes .venv, local SQLite DBs, caches, secrets
├── pyproject.toml                      # Pytest & Ruff configuration
├── requirements.txt                    # Pinned Python 3.11 dependencies
├── README.md                           # Project overview & quick start
├── docs/
│   ├── PROJECT_OVERVIEW.md             # Judge-facing problem statement & solution summary
│   ├── TECHNICAL_HIGHLIGHTS.md         # Concurrency, merge, transaction & cursor guarantees
│   ├── HACKATHON_DEMO.md               # Verified 13-step live judging walkthrough
│   ├── architecture.md                 # Layered architecture & Mermaid diagrams
│   └── database-schema.md              # 7-table relational schema, constraints & indexes
├── src/
│   └── syncguard/
│       ├── __init__.py                 # Package version (0.1.0)
│       ├── config.py                   # Pydantic-validated environment settings
│       ├── errors.py                   # Structured API exceptions & handlers
│       ├── main.py                     # FastAPI app factory, middleware, StaticFiles & routers
│       ├── api/
│       │   ├── deps.py                 # Dependency injection helpers
│       │   └── routers/                # audit, clients, conflicts, dashboard, health, records, sync
│       ├── db/
│       │   ├── base.py                 # SQLAlchemy declarative base & naming conventions
│       │   ├── models.py               # 7 ORM models with constraints & indexes
│       │   └── session.py              # WAL/FK PRAGMAs, BEGIN IMMEDIATE manager & additive migration
│       ├── domain/
│       │   ├── hashing.py              # Canonical sorted-key SHA-256 request hashing
│       │   └── merge.py                # Pure recursive 3-way JSON merge engine
│       ├── repositories/               # audit, changelog, client, conflict, idempotency, record repos
│       ├── schemas/                    # Pydantic v2 request/response contracts
│       ├── services/                   # sync_engine, conflict_resolution, sync_protocol, client, query
│       └── web/
│           ├── index.html              # Accessible SPA shell & SyncGuard SVG emblem
│           ├── styles/main.css         # Clean light SaaS design system & responsive layout
│           └── js/
│               ├── app.js              # Hash router, health polling & conflict badge
│               ├── api.js              # Centralized HTTP client & replay header handling
│               ├── ui.js               # XSS-safe helpers, modals, toasts & JSON validation
│               └── views/              # overview, clients, records, syncConsole, conflicts, audit
└── tests/
    ├── conftest.py                     # Isolated temporary SQLite fixtures & TestClient
    ├── test_health_and_startup.py      # App lifecycle & /health verification
    ├── test_database_setup.py          # WAL, FK, schema constraints & legacy DB migration
    ├── test_records_core.py            # Versioned CRUD, snapshots, tombstones & audit
    ├── test_records_conflicts_and_errors.py # Conflict detection, commit-before-409 & race tests
    ├── test_merge_engine.py            # Recursive 3-way merge unit tests (scalars, nested, arrays)
    ├── test_conflict_resolution.py     # LWW, 3-Way Merge, Manual & simultaneous resolution races
    ├── test_clients.py                 # Registration, cursor preservation & deactivation
    ├── test_sync_pull_and_ack.py       # Pagination, concurrent writes, tombstones & ack races
    ├── test_sync_push_and_idempotency.py # Batch push, replay, payload mismatch & race tests
    ├── test_query_apis.py              # Read-only conflict & audit filtering/pagination
    └── test_dashboard_and_frontend.py  # Static asset delivery, summary API & E2E API flows
```

---

## Configuration

All runtime settings are loaded from environment variables (or an optional local `.env` file) via [`src/syncguard/config.py`](src/syncguard/config.py). See [`.env.example`](.env.example).

| Variable | Default | Description |
| :--- | :--- | :--- |
| `SYNCGUARD_APP_NAME` | `SyncGuard` | Service name displayed in health & OpenAPI metadata |
| `SYNCGUARD_APP_ENV` | `development` | Runtime environment label |
| `SYNCGUARD_LOG_LEVEL` | `INFO` | Application logging level |
| `SYNCGUARD_HOST` | `127.0.0.1` | Default server bind host |
| `SYNCGUARD_PORT` | `8000` | Default server bind port |
| `SYNCGUARD_DATABASE_URL` | `sqlite:///./data/syncguard.db` | SQLAlchemy database URL (SQLite WAL mode) |
| `SYNCGUARD_SQLITE_BUSY_TIMEOUT_MS` | `5000` | SQLite busy wait timeout in milliseconds (`100`–`60000`) |
| `SYNCGUARD_DEFAULT_RESOLUTION_STRATEGY` | `LATEST_WRITE_WINS` | Default conflict resolution strategy |
| `SYNCGUARD_IDEMPOTENCY_TTL_HOURS` | `24` | Expiration horizon for stored idempotency records (`1`–`720`) |
| `SYNCGUARD_MAX_PAYLOAD_BYTES` | `65536` | Maximum allowed JSON payload size in bytes |
| `SYNCGUARD_DEFAULT_PULL_LIMIT` | `100` | Default page size for `GET /api/v1/sync/pull` |
| `SYNCGUARD_MAX_PULL_LIMIT` | `500` | Strict maximum page size for `GET /api/v1/sync/pull` |

---

## Testing & Quality Verification

Run the complete test suite and code quality checks in **Windows PowerShell 5.1**:

```powershell
# Run all automated tests (unit, integration, API, and multi-threaded concurrency)
.\.venv\Scripts\pytest.exe

# Run Ruff static lint and formatting checks
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
```

### Verification Summary
- **Pytest:** `60 passed, 0 failed, 0 skipped` across 11 test modules.
- **Concurrency Coverage:** Multi-threaded `threading.Barrier` tests against file-backed WAL SQLite databases verify simultaneous conflicting updates, simultaneous conflict resolutions, duplicate concurrent idempotency requests, concurrent batch pushes, and concurrent mixed-sequence acknowledgements.
- **Ruff:** Zero lint errors and 100% formatted across `src/` and `tests/`.

---

## Honest Scope & Known Limitations

SyncGuard prioritizes engineering honesty and verifiable correctness over inflated claims:

1. **Local Operator Console (No Authentication):** Client identity currently relies solely on the request-supplied `client_id` with no JWT, OAuth, or API-key authentication layer. Do not expose this server directly to untrusted public networks without adding authentication and authorization.
2. **Single-Node SQLite Architecture:** Verified for single-node SQLite (WAL mode with `BEGIN IMMEDIATE` write serialization). Multi-node distributed consensus and horizontal write scaling are out of scope; SQLAlchemy 2.0 abstractions keep PostgreSQL compatibility as a future design consideration.
3. **Per-Request Pull Read Snapshot:** Each `GET /api/v1/sync/pull` executes within a consistent SQLite WAL read snapshot. Multi-page pull cycles do not pin a single fixed upper snapshot across separate HTTP requests; newly committed writes receive strictly higher `sync_seq` values and are delivered cleanly on subsequent pages without skipping earlier entries.
4. **Atomic Array Merge Policy:** Divergent concurrent edits to the same JSON array flag an explicit field conflict requiring `MANUAL` resolution rather than attempting lossy element-level merging.
5. **Lazy Retention:** Expired `idempotency_keys` are cleaned lazily upon key reuse, and `change_log`/tombstone rows are retained without a background compaction worker.

---

## Documentation

- [Project Overview (Judge Summary)](docs/PROJECT_OVERVIEW.md) — Problem statement, synchronization challenges, and solution overview.
- [Technical Highlights](docs/TECHNICAL_HIGHLIGHTS.md) — Deep dive into version guards, commit-before-409 persistence, recursive 3-way merge, cursor invariants, and concurrency tests.
- [Hackathon Live Demo Guide](docs/HACKATHON_DEMO.md) — Deterministic 13-step walkthrough (UI + PowerShell 5.1 commands).
- [System Architecture](docs/architecture.md) — Layered architecture, Mermaid component & sequence diagrams, and design trade-offs.
- [Database Schema](docs/database-schema.md) — Complete 7-table schema, foreign keys, `CHECK` constraints, indexes, and additive migration rules.
