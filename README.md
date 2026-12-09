# SyncGuard — Real-Time Data Synchronization Engine & Operator Console

SyncGuard is a real-time data synchronization engine with a live web operator console engineered for **CloudForge AI Hackathon 2026**. It provides versioned record operations, explainable conflict detection and resolution (`LATEST_WRITE_WINS`, recursive `THREE_WAY_MERGE`, `MANUAL`), client registration & deactivation, cursor-bounded incremental pull/ack/push synchronization, client-scoped idempotency, tombstone propagation, immutable audit history, and an interactive local web dashboard.

## Project Phase Status

- **Phase 1 (Completed):** Project scaffolding, `.venv`, pinned dependencies, FastAPI app, SQLAlchemy 2.0 + SQLite WAL/FK layer, all 7 ORM models, `GET /health`, docs, and foundation tests.
- **Phase 2 (Completed):** `SyncEngineService`, repositories, `/api/v1/records`, immutable version snapshots, monotonic `change_log`, tombstones, pre-409 conflict persistence, and audit logging.
- **Phase 3 (Completed):** Conflict Resolution Engine (`LATEST_WRITE_WINS`, recursive field-level `THREE_WAY_MERGE`, `MANUAL`) via `POST /api/v1/conflicts/{conflict_id}/resolve`.
- **Phase 4 (Completed):** Client registration & deactivation (`/api/v1/clients`), incremental pull (`/api/v1/sync/pull`), bounded ack (`/api/v1/sync/ack`), batch push (`/api/v1/sync/push`), transactional idempotency keys, and read-only conflict/audit queries.
- **Phase 5 (Completed):** Modular web-based Operator Dashboard & Interactive Sync Demo Console served directly by FastAPI at `/` and `/dashboard`, backed by live APIs including read-only `GET /api/v1/clients` and `GET /api/v1/dashboard/summary`.
- **Phase 6 (Completed):** Final quality audit, regression verification, Mermaid architecture diagrams, and judge-facing hackathon documentation (`PROJECT_OVERVIEW.md`, `TECHNICAL_HIGHLIGHTS.md`, `HACKATHON_DEMO.md`).

## Technology Stack & Directory Structure

- **Backend:** Python 3.11, FastAPI, Pydantic v2, SQLAlchemy 2.0 (synchronous), SQLite (WAL mode, foreign keys ON, `BEGIN IMMEDIATE` write locks), Uvicorn.
- **Frontend:** Modular Vanilla HTML5, CSS3 design system (clean light theme, responsive layout), and ES2022 JavaScript modules served directly through FastAPI `StaticFiles`—requiring **zero** Node.js/npm build step or external frontend dependencies.
- **Testing & Linting:** Pytest, HTTPX, Ruff.

```text
src/syncguard/web/
├── index.html                  # Accessible app shell, SVG SyncGuard emblem, modal & toast roots
├── styles/
│   └── main.css                # Clean light SaaS theme, responsive sidebar, tables, JSON viewer
└── js/
    ├── app.js                  # Hash router, mobile nav drawer, live /health & conflict badges
    ├── api.js                  # Centralized HTTP client (4xx/5xx handling, X-Idempotent-Replay)
    ├── ui.js                   # XSS-safe escaping, toasts, confirm modals, JSON validation
    └── views/
        ├── overview.js         # Live metrics, recent change_log & audit activity
        ├── clients.js          # Register, lookup, filter/paginate, deactivate clients
        ├── records.js          # Browse, inspect JSON, Create/Edit/Soft-Delete + Idempotency-Key
        ├── syncConsole.js      # Batch Push, Paginated Pull, Bounded Ack, Idempotency Demo
        ├── conflicts.js        # Base/Server/Client comparison & LWW / 3-Way Merge / Manual UI
        └── audit.js            # Read-only filtered & expandable immutable audit ledger
```

> **Important Assumptions & Limitations:**
> - **Local Operator Console (No Auth):** Client identity relies solely on `client_id` without JWT/API-key authentication. This dashboard is a local development/demonstration console and must not be exposed publicly without adding authentication.
> - **Single-Node SQLite:** Verified for single-node SQLite (WAL mode). Does not claim multi-server distributed guarantees; PostgreSQL compatibility is a future design consideration.

## Setup (Windows PowerShell 5.1)

1. Create and activate the virtual environment:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install pinned dependencies:

```powershell
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

3. Optional: copy the environment template to create a local `.env` file:

```powershell
Copy-Item .env.example .env
```

## Starting SyncGuard (Windows PowerShell 5.1)

```powershell
.\.venv\Scripts\uvicorn.exe syncguard.main:app --app-dir src --host 127.0.0.1 --port 8000
```

Once running, open:
- **Operator Dashboard:** `http://127.0.0.1:8000/` (also available at `http://127.0.0.1:8000/dashboard`)
- **Swagger UI (OpenAPI):** `http://127.0.0.1:8000/docs`
- **ReDoc Reference:** `http://127.0.0.1:8000/redoc`
- **Health Endpoint:** `http://127.0.0.1:8000/health`

## Dashboard Demonstration Walkthrough

1. **Overview (`#overview`):** Confirm the green **API Healthy** badge (from `/health`), SQLite WAL status, and real-time counts from `GET /api/v1/dashboard/summary`.
2. **Register a Client (`#clients`):** Register `edge-1` (`Field Tablet 1`). Re-submit `edge-1` to observe deterministic HTTP `200` preserving existing cursors.
3. **Create & Edit Records (`#records`):** Click **+ Create Record**, inspect the JSON payload and version (`v1`), edit to `v2`, and optionally submit a stale update (`base_version: 1`) to observe a real HTTP `409` conflict persisted to the database.
4. **Interactive Sync Console (`#sync`):**
   - Select `edge-1` and view live `last_synced_seq` and `last_offered_seq`.
   - Build a multi-operation batch (`CREATE`, `UPDATE`, `DELETE`) and submit to `POST /api/v1/sync/push` to inspect independent per-operation outcomes.
   - Pull with `limit = 2`, click **Next Page** (using the backend-returned `next_cursor`), and verify `last_offered_seq` advances while `last_synced_seq` remains unchanged.
   - Acknowledge delivered changes in the **Explicit Acknowledgement** panel and observe `last_synced_seq` advance atomically.
   - Run Steps **1 -> 2 -> 3** in the **Idempotency Demonstration** panel to see original `201`, replayed `201` with `X-Idempotent-Replay: true`, and `409 IDEMPOTENCY_PAYLOAD_MISMATCH`.
5. **Resolve Conflicts (`#conflicts`):** Select an `OPEN` conflict, inspect Base / Server / Client snapshots side-by-side, run `THREE_WAY_MERGE` (observing automatic merge on disjoint fields or `409 OPEN` with conflicting field breakdown on same-field collisions), or apply `MANUAL` / confirmed `LATEST_WRITE_WINS`.
6. **Inspect Audit Trail (`#audit`):** Filter immutable audit events by `record_id`, `client_id`, `event_type`, `outcome`, `conflict_id`, or date window and expand individual rows for forensic JSON details.

## API Endpoint Overview

| Endpoint | Purpose |
| :--- | :--- |
| `GET /` & `GET /dashboard` | Local Web Operator Console UI |
| `GET /health` | Service liveness, SQLite WAL/FK verification, and schema readiness |
| `GET /api/v1/dashboard/summary` | Read-only single-snapshot aggregate metrics & recent activity |
| `GET /api/v1/clients` | Read-only paginated client list (`is_active` filter) |
| `POST /api/v1/clients/register` | Idempotent client registration (`201` new, `200` existing preserving cursors) |
| `GET /api/v1/clients/{client_id}` | Inspect client active status, `last_synced_seq`, and `last_offered_seq` |
| `POST /api/v1/clients/{client_id}/deactivate` | Deactivate client without deleting sync history |
| `POST`/`GET`/`PUT`/`DELETE /api/v1/records*` | Versioned record CRUD & tombstones (optional `Idempotency-Key` header) |
| `POST /api/v1/sync/push` | Batch push (`PARTIAL_PER_OPERATION`) with per-item `operation_id` idempotency |
| `GET /api/v1/sync/pull` | Paginated incremental pull (updates `last_offered_seq`, never `last_synced_seq`) |
| `POST /api/v1/sync/ack` | Bounded monotonic acknowledgement (`last_synced_seq <= last_offered_seq`) |
| `GET /api/v1/conflicts` | Read-only filtered, paginated conflict inspection |
| `POST /api/v1/conflicts/{conflict_id}/resolve` | Resolve `OPEN` conflict (`LATEST_WRITE_WINS`, `THREE_WAY_MERGE`, `MANUAL`) |
| `GET /api/v1/audit` | Read-only filtered, paginated immutable audit ledger |

## Verification Commands (Windows PowerShell 5.1)

Run automated tests:

```powershell
.\.venv\Scripts\pytest.exe
```

Run Ruff lint and format checks:

```powershell
.\.venv\Scripts\ruff.exe check src tests
.\.venv\Scripts\ruff.exe format --check src tests
```

## Documentation

- [Project Overview (Judge Summary)](docs/PROJECT_OVERVIEW.md)
- [Technical Highlights](docs/TECHNICAL_HIGHLIGHTS.md)
- [Hackathon Live Demo Guide (13-Step Walkthrough)](docs/HACKATHON_DEMO.md)
- [System Architecture & Mermaid Diagrams](docs/architecture.md)
- [Database Schema](docs/database-schema.md)
