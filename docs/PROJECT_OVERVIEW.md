# SyncGuard — Project Overview (CloudForge AI Hackathon 2026)

## 1. Problem Statement

Modern web, mobile, and edge applications routinely allow multiple clients to read, edit, and delete shared records concurrently—often across intermittent network connections. Without a dedicated synchronization engine, naive CRUD APIs silently overwrite concurrent edits, drop deletions for offline clients, duplicate mutations on network retries, and leave operators with zero visibility into how data diverged.

## 2. Why Real-Time Data Synchronization Is Difficult

Building a reliable synchronization backend requires solving six intertwined consistency problems simultaneously:

1. **Stale Writes & Silent Data Loss:** Two clients read `v1` and submit updates concurrently. A naive `UPDATE` lets the second request silently clobber the first client's changes.
2. **Clock Skew & Ordering Ambiguity:** Client wall clocks cannot be trusted for ordering or delta pagination—two writes in the same millisecond or a skewed device clock can cause missed updates or hijacked LWW winners.
3. **Deleted Record Propagation:** Hard-deleting rows leaves offline clients holding stale "ghost" records forever because incremental sync queries never see the deletion.
4. **Network Retries & Duplicate Execution:** When a response drops after server commit, client retries can duplicate `CREATE`s, double-increment versions, or spawn duplicate conflicts.
5. **Partial Sync & Cursor Drift:** Advancing a client's sync cursor merely because a pull response was sent—or allowing clients to acknowledge sequences they never received—causes permanent missed updates after client crashes.
6. **Auditability & Conflict Forensics:** Dropping losing payloads during conflict handling makes compliance auditing and operator recovery impossible.

## 3. SyncGuard's Solution

**SyncGuard** is a modular, ACID-backed real-time data synchronization engine paired with an interactive local **Operator Console**. Every record mutation flows through a single transactional pipeline (`SyncEngineService`) backed by SQLite WAL mode with `BEGIN IMMEDIATE` write serialization, dual monotonic counters (per-record `version` + global `change_log.sync_seq`), explicit conflict persistence before HTTP `409`, three explainable conflict-resolution strategies, cursor-bounded pull/ack synchronization, client-scoped SHA-256 idempotency, tombstone propagation, and an append-only audit ledger.

## 4. Core Features

| Category | Implemented Capabilities |
| :--- | :--- |
| **Versioned Record Engine** | `POST`/`GET`/`PUT`/`DELETE` `/api/v1/records` with strict `base_version` validation, immutable `record_versions` snapshots, and soft-delete tombstones (`is_deleted = true`). |
| **Conflict Detection** | Detects `STALE_UPDATE`, `CREATE_COLLISION`, `UPDATE_ON_DELETED`, `DELETE_ON_UPDATED`, and `CONCURRENT_DELETE`; commits full conflict forensics before returning HTTP `409`. |
| **Conflict Resolution** | `POST /api/v1/conflicts/{id}/resolve` supporting **full-record server-order `LATEST_WRITE_WINS`**, **recursive field-level `THREE_WAY_MERGE`** (keeping same-field/array collisions `OPEN`), and **`MANUAL`** resolution with server-version revalidation. |
| **Client & Sync Protocol** | Idempotent client registration & deactivation (`/api/v1/clients`), consistent per-request snapshot pull pagination (`/api/v1/sync/pull`), bounded explicit acknowledgement (`/api/v1/sync/ack`), and partial per-operation batch push (`/api/v1/sync/push`). |
| **Idempotency** | Client-scoped `(client_id, idempotency_key)` deduplication with canonical sorted-key SHA-256 request hashing, `X-Idempotent-Replay: true` replay, and `409 IDEMPOTENCY_PAYLOAD_MISMATCH` detection. |
| **Audit & Inspection** | Strictly read-only filtered & paginated `GET /api/v1/conflicts`, `GET /api/v1/audit`, `GET /api/v1/clients`, and `GET /api/v1/dashboard/summary`. |
| **Web Operator Console** | Clean light-theme SPA served directly by FastAPI (`/` and `/dashboard`) covering Overview, Clients, Records Explorer, Interactive Sync Console, Conflict Management Studio, and Audit Log. |

## 5. Architecture Overview & Honest Scope

SyncGuard is built as a **Layered Modular Monolith** using **Python 3.11**, **FastAPI**, **Pydantic v2**, **SQLAlchemy 2.0 (synchronous)**, **SQLite (WAL mode)**, and **modular vanilla HTML5/CSS3/ES2022 JavaScript** (zero external Node/npm build dependencies).

See [architecture.md](architecture.md) for the complete Mermaid system architecture diagram and [database-schema.md](database-schema.md) for the 7-table relational schema.

> **Scope Transparency:** SyncGuard is verified for **single-node SQLite (WAL mode)** deployment and uses `client_id`-based identification without JWT/API-key authentication. It does not claim multi-node distributed consensus or production authentication.
