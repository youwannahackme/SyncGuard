# SyncGuard — Hackathon Live Demo Guide (CloudForge AI Hackathon 2026)

This deterministic 13-step walkthrough is verified end-to-end against a clean SyncGuard startup on **Windows PowerShell 5.1**. Every step can be demonstrated directly in the **Web Operator Console** or reproduced via the matching PowerShell commands below.

---

## Startup Commands (Windows PowerShell 5.1)

For a spotless fresh demo database (optional):

```powershell
Remove-Item .\data\syncguard.db* -ErrorAction SilentlyContinue
```

Start SyncGuard:

```powershell
.\.venv\Scripts\uvicorn.exe syncguard.main:app --app-dir src --host 127.0.0.1 --port 8000
```

**Demo URLs:**
- **Web Operator Dashboard:** `http://127.0.0.1:8000/`
- **Swagger / OpenAPI Docs:** `http://127.0.0.1:8000/docs`
- **ReDoc API Reference:** `http://127.0.0.1:8000/redoc`
- **Health Endpoint:** `http://127.0.0.1:8000/health`

---

## 13-Step Deterministic Judging Walkthrough

### Step 1 — Open the SyncGuard Dashboard & Verify Health
- **UI:** Open `http://127.0.0.1:8000/` (Overview). Highlight the green **API Healthy** badge, sidebar **Engine Healthy** status (`SQLite WAL · FK ON · 7 tables`), and honest **Local Dev / Demo Console (No Auth)** banner.
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Uri http://127.0.0.1:8000/health
  ```
- **Expected:** `status: "ok"`, `database.journal_mode: "wal"`, `database.foreign_keys_enabled: true`, `database.table_count: 7`.

### Step 2 — Architecture Brief (30 Seconds)
- Point judges to the Mermaid architecture diagram in [docs/architecture.md](architecture.md): Browser Console -> FastAPI Routers & Pydantic v2 -> Services (`SyncEngineService`, `ConflictResolutionService`, `SyncProtocolService`) & pure `domain/merge.py` / `domain/hashing.py` -> Repositories -> SQLite WAL with `BEGIN IMMEDIATE` across 7 normalized tables.

### Step 3 — Register Two Synchronization Clients
- **UI:** Go to **Clients** (`#clients`), register `client-alpha` (`Alpha Tablet`) and `client-beta` (`Beta Workstation`). Re-submit `client-alpha` to show deterministic HTTP `200` preserving cursors.
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/clients/register -ContentType "application/json" -Body '{"client_id":"client-alpha","name":"Alpha Tablet"}'
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/clients/register -ContentType "application/json" -Body '{"client_id":"client-beta","name":"Beta Workstation"}'
  ```
- **Expected:** Both created (`201`) with `is_active: true`, `last_synced_seq: 0`, `last_offered_seq: 0`.

### Step 4 — Create a Versioned Record (`spec-1`, `v1`, `sync_seq #1`)
- **UI:** Go to **Records** (`#records`) -> **+ Create Record** (`id: spec-1`, `entity_type: task`, `client_id: client-alpha`).
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/records -ContentType "application/json" -Body '{"id":"spec-1","entity_type":"task","client_id":"client-alpha","payload":{"title":"SyncGuard Spec","status":"draft","owner":"alice"}}'
  ```
- **Expected:** `201 Created`, `version: 1`, `last_sync_seq: 1`.

### Step 5 — Demonstrate Concurrent / Stale Update Conflict Detection
- First, `client-alpha` updates `spec-1` `status` from `"draft"` to `"review"` (`v1 -> v2`, `sync_seq #2`).
- Next, `client-beta` submits a stale `base_version: 1` update editing `"title"` to `"SyncGuard Spec v2"`:
  ```powershell
  Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8000/api/v1/records/spec-1 -ContentType "application/json" -Body '{"client_id":"client-alpha","base_version":1,"payload":{"title":"SyncGuard Spec","status":"review","owner":"alice"}}'

  try {
    Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8000/api/v1/records/spec-1 -ContentType "application/json" -Body '{"client_id":"client-beta","base_version":1,"payload":{"title":"SyncGuard Spec v2","status":"draft","owner":"alice"}}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
    $staleResp = $sr.ReadToEnd() | ConvertFrom-Json
    $conflict1 = $staleResp.details.conflict_id
    Write-Output ("HTTP 409 STALE_UPDATE -> conflict_id=" + $conflict1)
  }
  ```
- **Expected:** HTTP `409 Conflict` (`error_code: "STALE_UPDATE"`). Server data at `v2` is untouched, and conflict + audit rows are durably committed **before** returning `409`.

### Step 6 — Demonstrate Automatic `THREE_WAY_MERGE` (Disjoint Fields -> `v3`, `sync_seq #3`)
- **UI:** Go to **Conflicts** (`#conflicts`), select the `spec-1` conflict (observe side-by-side Base `v1`, Server `v2`, and Client payloads), and click **Run Three-Way Merge**.
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/conflicts/$conflict1/resolve" -ContentType "application/json" -Body '{"strategy":"THREE_WAY_MERGE","resolved_by":"demo-judge"}'
  ```
- **Expected:** `200 OK`, `status: "RESOLVED"`, `previous_server_version: 2`, `new_version: 3`, `sync_seq: 3`, `merged_payload: {"owner": "alice", "status": "review", "title": "SyncGuard Spec v2"}` — preserving both clients' independent edits!

### Step 7 — Demonstrate a Blocked Same-Field & Array Conflict (`release-1`)
- Create `release-1` (`v1`, `sync_seq #4`), advance to `v2` (`sync_seq #5`), submit a colliding stale `v1` update editing the **same** `status` and `tags` fields, then run `THREE_WAY_MERGE`:
  ```powershell
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/records -ContentType "application/json" -Body '{"id":"release-1","entity_type":"release","client_id":"client-alpha","payload":{"status":"draft","tags":["v1"]}}'
  Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8000/api/v1/records/release-1 -ContentType "application/json" -Body '{"client_id":"client-alpha","base_version":1,"payload":{"status":"approved","tags":["v1","srv"]}}'

  try {
    Invoke-RestMethod -Method Put -Uri http://127.0.0.1:8000/api/v1/records/release-1 -ContentType "application/json" -Body '{"client_id":"client-beta","base_version":1,"payload":{"status":"archived","tags":["v1","cli"]}}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
    $conflict2 = ($sr.ReadToEnd() | ConvertFrom-Json).details.conflict_id
    Write-Output ("Conflict 2 created: " + $conflict2)
  }

  try {
    Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/conflicts/$conflict2/resolve" -ContentType "application/json" -Body '{"strategy":"THREE_WAY_MERGE","resolved_by":"demo-judge"}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream())
    $sr.ReadToEnd()
  }
  ```
- **Expected:** HTTP `409 Conflict` with `status: "OPEN"`, `new_version: null`, `conflicting_fields: ["status", "tags"]`, and exact `field_conflicts` (`base`, `server`, `client`). In the UI, highlight the warning table proving SyncGuard never silently overwrites genuine conflicts.

### Step 8 — Resolve the Blocked Conflict Manually (`MANUAL` -> `v3`, `sync_seq #6`)
- **UI:** In the same **Conflicts** panel, edit **Manual merged_payload** and click **Submit Manual Resolution**.
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Method Post -Uri "http://127.0.0.1:8000/api/v1/conflicts/$conflict2/resolve" -ContentType "application/json" -Body '{"strategy":"MANUAL","resolved_by":"demo-judge","merged_payload":{"status":"approved","tags":["v1","srv","cli"]}}'
  ```
- **Expected:** `200 OK`, `status: "RESOLVED"`, `new_version: 3`, `sync_seq: 6`, original Base/Server/Client evidence preserved intact.

### Step 9 — Demonstrate Incremental Pull & Pagination
- **UI:** Go to **Sync Console** (`#sync`), select `client-alpha`, set `Limit = 2`, click **Pull Changes**, then click **Next Page (cursor=2)**.
- **PowerShell:**
  ```powershell
  # Page 1: sync_seq 1..2 -> last_offered_seq=2, last_synced_seq=0
  Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/sync/pull?client_id=client-alpha&limit=2"

  # Page 2: sync_seq 3..4 -> last_offered_seq=4, last_synced_seq=0
  Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/sync/pull?client_id=client-alpha&cursor=2&limit=2"
  ```
- **Expected:** Strictly ascending `sync_seq`, `has_more: true`, `last_offered_seq` advances `0 -> 2 -> 4` while `last_synced_seq` remains `0` (pull never counts as acknowledgement).

### Step 10 — Demonstrate Acknowledgement Cursor Protection
- **UI:** In **Sync Console -> 4. Explicit Acknowledgement**, try `ack_seq = 6` (rejected!), click **Use Offered Seq** (`4`) + **Acknowledge** (succeeds!), then try `ack_seq = 2` (rejected!).
- **PowerShell:**
  ```powershell
  # Attempt ack beyond last_offered_seq (6 > 4) -> 400 ACK_BEYOND_OFFERED_SEQ
  try {
    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/sync/ack -ContentType "application/json" -Body '{"client_id":"client-alpha","ack_seq":6}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream()); $sr.ReadToEnd()
  }

  # Valid bounded ack to 4 -> 200 OK, advanced=true
  Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/sync/ack -ContentType "application/json" -Body '{"client_id":"client-alpha","ack_seq":4}'

  # Backward ack (2 < 4) -> 409 BACKWARD_ACK_NOT_ALLOWED
  try {
    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/sync/ack -ContentType "application/json" -Body '{"client_id":"client-alpha","ack_seq":2}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream()); $sr.ReadToEnd()
  }
  ```

### Step 11 — Demonstrate Idempotency Replay (`idem-demo-1`, `sync_seq #7`)
- **UI:** In **Sync Console -> 5. Idempotency Demonstration**, click **1. Submit Original Operation**, then **2. Retry Identical Request (Same Key)**.
- **PowerShell:**
  ```powershell
  # Original create (201, no replay header)
  Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8000/api/v1/records -ContentType "application/json" -Headers @{"Idempotency-Key"="demo-idem-key-1"} -UseBasicParsing -Body '{"id":"idem-demo-1","entity_type":"task","client_id":"client-alpha","payload":{"title":"Retry Safe","priority":1}}'

  # Identical retry with reordered JSON keys (201, X-Idempotent-Replay: true, exact same response)
  $replay = Invoke-WebRequest -Method Post -Uri http://127.0.0.1:8000/api/v1/records -ContentType "application/json" -Headers @{"Idempotency-Key"="demo-idem-key-1"} -UseBasicParsing -Body '{"id":"idem-demo-1","entity_type":"task","client_id":"client-alpha","payload":{"priority":1,"title":"Retry Safe"}}'
  Write-Output ("Status=" + $replay.StatusCode + " X-Idempotent-Replay=" + $replay.Headers["X-Idempotent-Replay"])
  ```

### Step 12 — Demonstrate Duplicate-Key Payload Mismatch (`409 Conflict`)
- **UI:** Click **3. Reuse Key with Different Payload (Expect 409)** in the Idempotency Demonstration panel.
- **PowerShell:**
  ```powershell
  try {
    Invoke-RestMethod -Method Post -Uri http://127.0.0.1:8000/api/v1/records -ContentType "application/json" -Headers @{"Idempotency-Key"="demo-idem-key-1"} -Body '{"id":"idem-demo-1","entity_type":"task","client_id":"client-alpha","payload":{"title":"Tampered","priority":99}}'
  } catch {
    $sr = New-Object System.IO.StreamReader($_.Exception.Response.GetResponseStream()); $sr.ReadToEnd()
  }
  ```
- **Expected:** HTTP `409 Conflict` (`error_code: "IDEMPOTENCY_PAYLOAD_MISMATCH"`).

### Step 13 — Inspect Audit History & Final Dashboard Metrics
- **UI:** Visit **Audit Log** (`#audit`) -> filter by `record_id = spec-1` -> expand **Details** to show `correlation_id`, version progression, and payloads. Then return to **Overview** (`#overview`) and highlight live final metrics.
- **PowerShell:**
  ```powershell
  Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/audit?record_id=spec-1"
  Invoke-RestMethod -Uri "http://127.0.0.1:8000/api/v1/dashboard/summary"
  ```
- **Expected Final Summary:** `active_clients: 2`, `active_records: 3`, `deleted_records: 0`, `open_conflicts: 0`, `resolved_conflicts: 2`, `latest_sync_seq: 7`.

---

## Key Talking Points for Judges

1. **Zero Silent Data Loss:** Conflicts commit durably *before* returning HTTP `409`, and original Base/Server/Client payloads remain immutable in `conflicts` and `audit_events`.
2. **Real Three-Way JSON Merge:** Not naive dictionary overwrite—recursive nested objects, strict `bool` vs `int` and `null` vs absent handling, atomic array conflict protection, and safe escalation to `MANUAL`.
3. **Crash-Safe Cursor Separation:** `last_synced_seq <= last_offered_seq` enforced in both Python and SQLite `CHECK` constraints so clients can never skip undelivered changes.
4. **Verified Under Contention:** 60 automated tests including multi-threaded `threading.Barrier` concurrency suites across simultaneous updates, conflict resolutions, idempotent retries, batch pushes, and acknowledgements.
