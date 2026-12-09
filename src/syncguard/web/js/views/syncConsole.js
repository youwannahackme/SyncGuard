/**
 * Interactive Sync Console — live playground for batch push, paginated pull,
 * bounded acknowledgement, and interactive idempotency replay/mismatch demo.
 */

import { api } from "../api.js";
import {
  clientStatusBadge,
  escapeHtml,
  formatTimestamp,
  generateKey,
  opTypeBadge,
  outcomeBadge,
  parseJsonObject,
  prettyJson,
  renderErrorBox,
  showToast,
  statusBadge,
  withButtonBusy,
} from "../ui.js";

const consoleState = {
  selectedClientId: "",
  activeClient: null,
  pushOps: [
    {
      operation_id: generateKey("push"),
      operation_type: "CREATE",
      record_id: "sync-task-1",
      entity_type: "task",
      base_version: "",
      payload: '{\n  "title": "Created via Sync Push",\n  "status": "open"\n}',
    },
  ],
  lastPushResult: null,
  lastPullResult: null,
  lastAckResult: null,
  idemKey: generateKey("idem-demo"),
  idemRecordId: `idem-rec-${Date.now().toString(36).slice(-4)}`,
  idemEntityType: "task",
  idemOriginalPayload: '{\n  "title": "Idempotent Demo Record",\n  "priority": 1\n}',
  idemTamperedPayload: '{\n  "title": "Mutated Payload Same Key",\n  "priority": 99\n}',
  idemLog: [],
};

export async function renderSyncConsole(container, ctx) {
  if (ctx.selectedSyncClientId) {
    consoleState.selectedClientId = ctx.selectedSyncClientId;
    ctx.selectedSyncClientId = null;
  }

  container.innerHTML = `
    <div class="stack-lg">
      <!-- 1. Client Selection & Live Cursors -->
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">1. Client Selection &amp; Live Cursor State</h2>
            <p class="card-desc">
              Select a registered client or enter a client ID. Pulls update <span class="mono">last_offered_seq</span>;
              only explicit acknowledgements advance <span class="mono">last_synced_seq</span>.
            </p>
          </div>
          <a href="#clients" class="btn btn-ghost btn-sm">Register New Client &rarr;</a>
        </div>
        <div class="card-body stack-md">
          <div class="form-row">
            <div class="field" style="flex:1;min-width:200px;">
              <label for="sync-client-select">Registered Clients</label>
              <select id="sync-client-select" class="select mono">
                <option value="">Loading clients...</option>
              </select>
            </div>
            <div class="field" style="flex:1;min-width:200px;">
              <label for="sync-client-input">Or Enter Client ID Directly</label>
              <input id="sync-client-input" class="input mono" type="text" placeholder="e.g., edge-1" value="${escapeHtml(consoleState.selectedClientId)}" />
            </div>
            <button type="button" id="sync-load-client-btn" class="btn btn-primary">Load Client State</button>
          </div>
          <div id="sync-client-status-host"></div>
        </div>
      </section>

      <!-- 2. Batch Push Panel -->
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">2. Batch Push (<span class="mono">POST /api/v1/sync/push</span>)</h2>
            <p class="card-desc">
              Push batches execute with <strong>independent per-operation atomicity</strong> (<span class="mono">PARTIAL_PER_OPERATION</span>):
              a validation error or stale-update conflict on one item does not roll back valid sibling operations.
            </p>
          </div>
          <div class="btn-group">
            <button type="button" id="push-add-op-btn" class="btn btn-secondary btn-sm">+ Add Operation</button>
            <button type="button" id="push-regen-ids-btn" class="btn btn-ghost btn-sm">New Operation IDs</button>
          </div>
        </div>
        <div class="card-body stack-md">
          <div id="push-ops-list" class="stack-md"></div>
          <div class="btn-group">
            <button type="button" id="push-submit-btn" class="btn btn-primary">Submit Push Batch</button>
          </div>
          <div id="push-results-host"></div>
        </div>
      </section>

      <!-- 3. Pull & Acknowledgement Panels -->
      <div class="two-col">
        <section class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">3. Incremental Pull (<span class="mono">GET /api/v1/sync/pull</span>)</h2>
              <p class="card-desc">
                Pulling delivers ordered <span class="mono">change_log</span> entries (including tombstones) and advances
                <span class="mono">last_offered_seq</span> only—never <span class="mono">last_synced_seq</span>.
              </p>
            </div>
          </div>
          <div class="card-body stack-md">
            <form id="pull-form" class="form-row">
              <div class="field" style="width:130px;">
                <label for="pull-cursor">Cursor (optional)</label>
                <input id="pull-cursor" class="input mono" type="number" min="0" placeholder="default: synced" />
              </div>
              <div class="field" style="width:110px;">
                <label for="pull-limit">Limit</label>
                <input id="pull-limit" class="input mono" type="number" min="1" max="500" value="5" />
              </div>
              <button type="submit" id="pull-submit-btn" class="btn btn-primary">Pull Changes</button>
              <button type="button" id="pull-next-page-btn" class="btn btn-secondary" disabled>Next Page</button>
            </form>
            <div id="pull-results-host">
              <div class="empty-state" style="padding:18px;">
                <p style="margin:0;">Load an active client and click <strong>Pull Changes</strong> to fetch incremental deltas.</p>
              </div>
            </div>
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">4. Explicit Acknowledgement (<span class="mono">POST /api/v1/sync/ack</span>)</h2>
              <p class="card-desc">
                Acknowledge only after persisting pulled changes locally. Backend strictly enforces
                <span class="mono">last_synced_seq &le; ack_seq &le; last_offered_seq</span>.
              </p>
            </div>
          </div>
          <div class="card-body stack-md">
            <form id="ack-form" class="form-row">
              <div class="field" style="width:160px;">
                <label for="ack-seq-input">ack_seq *</label>
                <input id="ack-seq-input" class="input mono" type="number" min="0" required value="0" />
              </div>
              <button type="button" id="ack-use-offered-btn" class="btn btn-secondary">Use Offered Seq</button>
              <button type="submit" id="ack-submit-btn" class="btn btn-primary">Acknowledge</button>
            </form>
            <div id="ack-results-host">
              <div class="empty-state" style="padding:18px;">
                <p style="margin:0;">Pull at least one change first, then acknowledge up to <span class="mono">last_offered_seq</span>.</p>
              </div>
            </div>
          </div>
        </section>
      </div>

      <!-- 5. Interactive Idempotency Demonstration -->
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">5. Idempotency Replay &amp; Mismatch Demonstration</h2>
            <p class="card-desc">
              Demonstrates live <span class="mono">Idempotency-Key</span> behavior on <span class="mono">POST /api/v1/records</span>:
              (1) submit once, (2) retry identically to see <span class="mono">X-Idempotent-Replay: true</span>,
              and (3) reuse the same key with a mutated payload to trigger <span class="mono">409 IDEMPOTENCY_PAYLOAD_MISMATCH</span>.
            </p>
          </div>
          <button type="button" id="idem-reset-demo-btn" class="btn btn-secondary btn-sm">Generate Fresh Key &amp; Record ID</button>
        </div>
        <div class="card-body stack-md">
          <div class="form-grid">
            <div class="field">
              <label for="idem-demo-key">Idempotency-Key *</label>
              <input id="idem-demo-key" class="input mono" type="text" value="${escapeHtml(consoleState.idemKey)}" />
            </div>
            <div class="field">
              <label for="idem-demo-record-id">Record ID *</label>
              <input id="idem-demo-record-id" class="input mono" type="text" value="${escapeHtml(consoleState.idemRecordId)}" />
            </div>
            <div class="field">
              <label for="idem-demo-orig-payload">Original Payload (Steps 1 &amp; 2)</label>
              <textarea id="idem-demo-orig-payload" class="textarea" style="min-height:84px;">${escapeHtml(consoleState.idemOriginalPayload)}</textarea>
            </div>
            <div class="field">
              <label for="idem-demo-tampered-payload">Different Payload with Same Key (Step 3)</label>
              <textarea id="idem-demo-tampered-payload" class="textarea" style="min-height:84px;">${escapeHtml(consoleState.idemTamperedPayload)}</textarea>
            </div>
          </div>
          <div class="btn-group">
            <button type="button" id="idem-step-1" class="btn btn-primary btn-sm">1. Submit Original Operation</button>
            <button type="button" id="idem-step-2" class="btn btn-secondary btn-sm">2. Retry Identical Request (Same Key)</button>
            <button type="button" id="idem-step-3" class="btn btn-danger btn-sm">3. Reuse Key with Different Payload (Expect 409)</button>
            <button type="button" id="idem-clear-log" class="btn btn-ghost btn-sm">Clear Log</button>
          </div>
          <div id="idem-demo-results"></div>
        </div>
      </section>
    </div>
  `;

  function getCurrentClientId() {
    return container.querySelector("#sync-client-input").value.trim();
  }

  async function refreshClientDropdown() {
    const select = container.querySelector("#sync-client-select");
    try {
      const res = await api.listClients({ limit: 100, offset: 0 });
      const items = res.data.items;
      if (items.length === 0) {
        select.innerHTML = `<option value="">No registered clients — register one in Clients</option>`;
        return;
      }
      select.innerHTML = `<option value="">-- Choose a registered client --</option>${items
        .map(
          (c) =>
            `<option value="${escapeHtml(c.client_id)}" ${c.client_id === consoleState.selectedClientId ? "selected" : ""}>${escapeHtml(c.client_id)} (${c.is_active ? "ACTIVE" : "DEACTIVATED"} · synced #${c.last_synced_seq} / offered #${c.last_offered_seq})</option>`
        )
        .join("")}`;

      if (!consoleState.selectedClientId && items.length > 0) {
        const firstActive = items.find((c) => c.is_active) || items[0];
        consoleState.selectedClientId = firstActive.client_id;
        select.value = firstActive.client_id;
        container.querySelector("#sync-client-input").value = firstActive.client_id;
      }
    } catch (err) {
      select.innerHTML = `<option value="">Failed to load clients</option>`;
      container.querySelector("#sync-client-status-host").innerHTML = renderErrorBox(err);
    }
  }

  async function loadClientState(clientId) {
    const host = container.querySelector("#sync-client-status-host");
    if (!clientId) {
      consoleState.activeClient = null;
      host.innerHTML = `<div class="alert alert-warning">Enter or select a registered client ID to inspect live cursors.</div>`;
      return;
    }
    consoleState.selectedClientId = clientId;
    host.innerHTML = `<div class="loading-box" style="padding:12px;">Loading client ${escapeHtml(clientId)}...</div>`;
    try {
      const res = await api.getClient(clientId);
      const c = res.data;
      consoleState.activeClient = c;
      host.innerHTML = `
        <div class="kv-grid">
          <div class="kv-item">
            <div class="kv-label">Selected Client</div>
            <div class="kv-value mono">${escapeHtml(c.client_id)}</div>
          </div>
          <div class="kv-item">
            <div class="kv-label">Status</div>
            <div class="kv-value">${clientStatusBadge(c.is_active)}</div>
          </div>
          <div class="kv-item">
            <div class="kv-label">last_synced_seq (Acknowledged)</div>
            <div class="kv-value mono" data-sync-cursor="synced">#${c.last_synced_seq}</div>
          </div>
          <div class="kv-item">
            <div class="kv-label">last_offered_seq (Max Offered)</div>
            <div class="kv-value mono" data-sync-cursor="offered">#${c.last_offered_seq}</div>
          </div>
        </div>
      `;
      container.querySelector("#ack-seq-input").value = String(c.last_offered_seq);
    } catch (err) {
      consoleState.activeClient = null;
      host.innerHTML = renderErrorBox(err);
    }
  }

  // --- Push Operations Builder ---
  function renderPushOps() {
    const listHost = container.querySelector("#push-ops-list");
    listHost.innerHTML = consoleState.pushOps
      .map(
        (op, idx) => `
      <div class="op-card" data-op-idx="${idx}">
        <div class="op-card-header">
          <strong>Operation #${idx + 1}</strong>
          ${
            consoleState.pushOps.length > 1
              ? `<button type="button" class="btn btn-ghost btn-sm" data-remove-op="${idx}">Remove</button>`
              : ""
          }
        </div>
        <div class="form-grid">
          <div class="field">
            <label>operation_id (Idempotency Key) *</label>
            <input class="input mono" data-field="operation_id" value="${escapeHtml(op.operation_id)}" />
          </div>
          <div class="field">
            <label>operation_type *</label>
            <select class="select mono" data-field="operation_type">
              <option value="CREATE" ${op.operation_type === "CREATE" ? "selected" : ""}>CREATE</option>
              <option value="UPDATE" ${op.operation_type === "UPDATE" ? "selected" : ""}>UPDATE</option>
              <option value="DELETE" ${op.operation_type === "DELETE" ? "selected" : ""}>DELETE</option>
            </select>
          </div>
          <div class="field">
            <label>record_id ${op.operation_type === "CREATE" ? "(optional)" : "*"}</label>
            <input class="input mono" data-field="record_id" value="${escapeHtml(op.record_id)}" placeholder="e.g., task-1" />
          </div>
          ${
            op.operation_type === "CREATE"
              ? `<div class="field">
                   <label>entity_type *</label>
                   <input class="input mono" data-field="entity_type" value="${escapeHtml(op.entity_type)}" placeholder="e.g., task" />
                 </div>`
              : `<div class="field">
                   <label>base_version *</label>
                   <input class="input mono" type="number" min="1" data-field="base_version" value="${escapeHtml(op.base_version)}" placeholder="e.g., 1" />
                 </div>`
          }
          ${
            op.operation_type !== "DELETE"
              ? `<div class="field full">
                   <label>payload (JSON object) *</label>
                   <textarea class="textarea" style="min-height:74px;" data-field="payload">${escapeHtml(op.payload)}</textarea>
                 </div>`
              : ""
          }
        </div>
      </div>`
      )
      .join("");

    listHost.querySelectorAll(".op-card").forEach((card) => {
      const idx = Number.parseInt(card.dataset.opIdx, 10);
      card.querySelectorAll("[data-field]").forEach((el) => {
        const handler = () => {
          consoleState.pushOps[idx][el.dataset.field] = el.value;
          if (el.dataset.field === "operation_type") {
            renderPushOps();
          }
        };
        el.addEventListener("input", handler);
        el.addEventListener("change", handler);
      });
    });

    listHost.querySelectorAll("[data-remove-op]").forEach((btn) => {
      btn.addEventListener("click", () => {
        const idx = Number.parseInt(btn.dataset.removeOp, 10);
        consoleState.pushOps.splice(idx, 1);
        renderPushOps();
      });
    });
  }

  function renderPushResults(resData) {
    const host = container.querySelector("#push-results-host");
    if (!resData) {
      host.innerHTML = "";
      return;
    }
    host.innerHTML = `
      <div class="stack-md">
        <div class="alert alert-info">
          Batch summary (<strong>${escapeHtml(resData.batch_mode)}</strong>):
          <strong>${resData.applied_count}</strong> applied,
          <strong>${resData.replayed_count}</strong> replayed,
          <strong>${resData.conflict_count}</strong> conflict(s),
          <strong>${resData.error_count}</strong> error(s) &middot;
          Latest server seq: <strong class="mono">#${resData.latest_server_seq}</strong>
        </div>
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Operation ID</th>
                <th>Op</th>
                <th>Record ID</th>
                <th>Status</th>
                <th>Ver / Seq</th>
                <th>Details</th>
              </tr>
            </thead>
            <tbody>
              ${resData.results
                .map(
                  (r) => `
                <tr>
                  <td class="mono">${escapeHtml(r.operation_id)}</td>
                  <td>${opTypeBadge(r.operation_type)}</td>
                  <td class="mono">${escapeHtml(r.record_id || "—")}</td>
                  <td>${outcomeBadge(r.status)} ${r.replayed ? statusBadge("REPLAYED", "info") : ""}</td>
                  <td class="mono">${r.version ? `v${r.version}` : "—"} / ${r.sync_seq ? `#${r.sync_seq}` : "—"}</td>
                  <td>
                    ${r.conflict_id ? `Conflict <span class="mono">${escapeHtml(r.conflict_id)}</span> (${escapeHtml(r.conflict_type || "")}) ` : ""}
                    ${r.message ? escapeHtml(r.message) : "Applied atomically"}
                  </td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderPullResults(data) {
    const host = container.querySelector("#pull-results-host");
    const nextBtn = container.querySelector("#pull-next-page-btn");
    nextBtn.disabled = !data.has_more;
    nextBtn.textContent = data.has_more ? `Next Page (cursor=${data.next_cursor})` : "Next Page";

    const changesHtml =
      data.changes.length === 0
        ? `<div class="empty-state" style="padding:18px;">
            <h3>No new changes beyond cursor #${data.cursor}</h3>
            <p style="margin:0;">Empty pages never advance <span class="mono">last_offered_seq</span>.</p>
          </div>`
        : `<div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Seq</th>
                  <th>Op</th>
                  <th>Record</th>
                  <th>Ver</th>
                  <th>Payload</th>
                  <th>Committed</th>
                </tr>
              </thead>
              <tbody>
                ${data.changes
                  .map(
                    (ch) => `
                  <tr>
                    <td class="mono">#${ch.sync_seq}</td>
                    <td>${opTypeBadge(ch.operation_type)} ${ch.is_deleted ? statusBadge("TOMBSTONE", "danger") : ""}</td>
                    <td class="mono">${escapeHtml(ch.record_id)}</td>
                    <td class="mono">v${ch.version}</td>
                    <td><code style="font-size:11.5px;">${escapeHtml(JSON.stringify(ch.payload))}</code></td>
                    <td style="font-size:12px;">${escapeHtml(formatTimestamp(ch.timestamp))}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;

    host.innerHTML = `
      <div class="stack-md">
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">Requested Cursor</div><div class="kv-value mono">#${data.cursor}</div></div>
          <div class="kv-item"><div class="kv-label">next_cursor</div><div class="kv-value mono">#${data.next_cursor}</div></div>
          <div class="kv-item"><div class="kv-label">highest_delivered</div><div class="kv-value mono">${data.highest_delivered_seq !== null ? `#${data.highest_delivered_seq}` : "null"}</div></div>
          <div class="kv-item"><div class="kv-label">has_more</div><div class="kv-value">${data.has_more ? statusBadge("TRUE", "info") : statusBadge("FALSE", "neutral")}</div></div>
        </div>
        ${changesHtml}
      </div>
    `;
  }

  function renderAckResult(data) {
    const host = container.querySelector("#ack-results-host");
    host.innerHTML = `
      <div class="alert ${data.advanced ? "alert-success" : "alert-info"}">
        ${data.advanced ? "Cursor advanced durably." : "Repeated acknowledgement of current cursor (idempotent no-op)."}
      </div>
      <div class="kv-grid" style="margin-top:10px;">
        <div class="kv-item"><div class="kv-label">previous_synced_seq</div><div class="kv-value mono">#${data.previous_synced_seq}</div></div>
        <div class="kv-item"><div class="kv-label">last_synced_seq</div><div class="kv-value mono">#${data.last_synced_seq}</div></div>
        <div class="kv-item"><div class="kv-label">last_offered_seq</div><div class="kv-value mono">#${data.last_offered_seq}</div></div>
        <div class="kv-item"><div class="kv-label">advanced</div><div class="kv-value">${data.advanced ? statusBadge("YES", "success") : statusBadge("NO (REPEAT)", "neutral")}</div></div>
      </div>
    `;
  }

  function renderIdemLog() {
    const host = container.querySelector("#idem-demo-results");
    if (consoleState.idemLog.length === 0) {
      host.innerHTML = `<div class="field-hint">Click steps 1 &rarr; 2 &rarr; 3 above to observe live replay and 409 mismatch responses.</div>`;
      return;
    }
    host.innerHTML = `<div class="stack-md">${consoleState.idemLog
      .map(
        (entry) => `
      <div class="op-card">
        <div class="op-card-header">
          <div>
            <strong>${escapeHtml(entry.step)}</strong>
            <span class="mono" style="margin-left:8px;font-size:12px;">HTTP ${entry.status}</span>
          </div>
          <div class="btn-group">
            ${entry.idempotentReplay ? statusBadge("X-Idempotent-Replay: true", "info") : statusBadge("Fresh / Error", entry.status >= 400 ? "danger" : "success")}
          </div>
        </div>
        <pre class="json-block">${escapeHtml(prettyJson(entry.body))}</pre>
      </div>`
      )
      .join("")}</div>`;
  }

  // Wire client selection
  container.querySelector("#sync-client-select").addEventListener("change", (evt) => {
    const id = evt.target.value;
    if (id) {
      container.querySelector("#sync-client-input").value = id;
      loadClientState(id);
    }
  });

  container.querySelector("#sync-load-client-btn").addEventListener("click", () => {
    loadClientState(getCurrentClientId());
  });

  // Wire push controls
  container.querySelector("#push-add-op-btn").addEventListener("click", () => {
    consoleState.pushOps.push({
      operation_id: generateKey("push"),
      operation_type: "UPDATE",
      record_id: "sync-task-1",
      entity_type: "task",
      base_version: "1",
      payload: '{\n  "title": "Updated via Sync Push",\n  "status": "done"\n}',
    });
    renderPushOps();
  });

  container.querySelector("#push-regen-ids-btn").addEventListener("click", () => {
    consoleState.pushOps.forEach((op) => {
      op.operation_id = generateKey("push");
    });
    renderPushOps();
  });

  container.querySelector("#push-submit-btn").addEventListener("click", async (evt) => {
    const btn = evt.currentTarget;
    const host = container.querySelector("#push-results-host");
    const clientId = getCurrentClientId();
    if (!clientId) {
      host.innerHTML = `<div class="alert alert-danger">Select or enter a registered client_id first.</div>`;
      return;
    }

    const operations = [];
    for (let i = 0; i < consoleState.pushOps.length; i += 1) {
      const op = consoleState.pushOps[i];
      const item = {
        operation_id: (op.operation_id || "").trim(),
        operation_type: op.operation_type,
      };
      if ((op.record_id || "").trim()) item.record_id = op.record_id.trim();
      if (op.operation_type === "CREATE") {
        if ((op.entity_type || "").trim()) item.entity_type = op.entity_type.trim();
        const parsed = parseJsonObject(op.payload, `Operation #${i + 1} payload`);
        if (!parsed.ok) {
          host.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
          return;
        }
        item.payload = parsed.value;
      } else if (op.operation_type === "UPDATE") {
        const parsed = parseJsonObject(op.payload, `Operation #${i + 1} payload`);
        if (!parsed.ok) {
          host.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
          return;
        }
        item.payload = parsed.value;
        if (op.base_version !== "") item.base_version = Number.parseInt(op.base_version, 10);
      } else if (op.operation_type === "DELETE") {
        if (op.base_version !== "") item.base_version = Number.parseInt(op.base_version, 10);
      }
      operations.push(item);
    }

    await withButtonBusy(btn, "Pushing...", async () => {
      try {
        const res = await api.syncPush({ client_id: clientId, operations });
        consoleState.lastPushResult = res.data;
        renderPushResults(res.data);
        showToast(
          "Push completed",
          `${res.data.applied_count} applied, ${res.data.conflict_count} conflict(s), ${res.data.error_count} error(s).`,
          res.data.conflict_count > 0 || res.data.error_count > 0 ? "warning" : "success"
        );
        await Promise.all([loadClientState(clientId), ctx.refreshHeaderBadges()]);
      } catch (err) {
        host.innerHTML = renderErrorBox(err);
      }
    });
  });

  // Wire Pull controls
  async function executePull(cursorOverride, btn) {
    const clientId = getCurrentClientId();
    const host = container.querySelector("#pull-results-host");
    if (!clientId) {
      host.innerHTML = `<div class="alert alert-danger">Select or enter a registered client_id first.</div>`;
      return;
    }
    const rawCursor = cursorOverride !== undefined ? cursorOverride : container.querySelector("#pull-cursor").value.trim();
    const limit = Number.parseInt(container.querySelector("#pull-limit").value, 10);

    await withButtonBusy(btn, "Pulling...", async () => {
      try {
        const res = await api.syncPull({
          clientId,
          cursor: rawCursor === "" || rawCursor === null ? undefined : Number.parseInt(rawCursor, 10),
          limit: Number.isNaN(limit) ? undefined : limit,
        });
        consoleState.lastPullResult = res.data;
        renderPullResults(res.data);
        await Promise.all([loadClientState(clientId), refreshClientDropdown()]);
      } catch (err) {
        host.innerHTML = renderErrorBox(err);
      }
    });
    if (consoleState.lastPullResult) {
      const nextBtn = container.querySelector("#pull-next-page-btn");
      nextBtn.disabled = !consoleState.lastPullResult.has_more;
      nextBtn.textContent = consoleState.lastPullResult.has_more
        ? `Next Page (cursor=${consoleState.lastPullResult.next_cursor})`
        : "Next Page";
    }
  }

  container.querySelector("#pull-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    await executePull(undefined, container.querySelector("#pull-submit-btn"));
  });

  container.querySelector("#pull-next-page-btn").addEventListener("click", async (evt) => {
    if (!consoleState.lastPullResult || !consoleState.lastPullResult.has_more) return;
    const nextCursor = consoleState.lastPullResult.next_cursor;
    container.querySelector("#pull-cursor").value = String(nextCursor);
    await executePull(String(nextCursor), evt.currentTarget);
  });

  // Wire Ack controls
  container.querySelector("#ack-use-offered-btn").addEventListener("click", () => {
    if (consoleState.activeClient) {
      container.querySelector("#ack-seq-input").value = String(consoleState.activeClient.last_offered_seq);
    }
  });

  container.querySelector("#ack-form").addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const clientId = getCurrentClientId();
    const host = container.querySelector("#ack-results-host");
    const btn = container.querySelector("#ack-submit-btn");
    if (!clientId) {
      host.innerHTML = `<div class="alert alert-danger">Select or enter a registered client_id first.</div>`;
      return;
    }
    const ackSeq = Number.parseInt(container.querySelector("#ack-seq-input").value, 10);
    await withButtonBusy(btn, "Acknowledging...", async () => {
      try {
        const res = await api.syncAck({ client_id: clientId, ack_seq: ackSeq });
        consoleState.lastAckResult = res.data;
        renderAckResult(res.data);
        showToast(
          res.data.advanced ? "Acknowledgement committed" : "Repeated acknowledgement",
          `last_synced_seq = #${res.data.last_synced_seq} (offered = #${res.data.last_offered_seq})`,
          "success"
        );
        await Promise.all([loadClientState(clientId), refreshClientDropdown()]);
      } catch (err) {
        host.innerHTML = renderErrorBox(err);
      }
    });
  });

  // Wire Idempotency Demo controls
  async function runIdemStep(stepLabel, payloadFieldId, btn) {
    const clientId = getCurrentClientId() || "demo-idem-client";
    const key = container.querySelector("#idem-demo-key").value.trim();
    const recordId = container.querySelector("#idem-demo-record-id").value.trim();
    const parsed = parseJsonObject(container.querySelector(payloadFieldId).value, "Demo payload");
    if (!key || !recordId || !parsed.ok) {
      showToast("Invalid demo input", parsed.ok ? "Key and Record ID are required." : parsed.error, "danger");
      return;
    }
    consoleState.idemKey = key;
    consoleState.idemRecordId = recordId;

    await withButtonBusy(btn, "Sending...", async () => {
      try {
        const res = await api.createRecord(
          { id: recordId, entity_type: consoleState.idemEntityType, client_id: clientId, payload: parsed.value },
          { idempotencyKey: key }
        );
        consoleState.idemLog.unshift({
          step: stepLabel,
          status: res.status,
          idempotentReplay: res.headers.idempotentReplay,
          body: res.data,
        });
        renderIdemLog();
        showToast(
          stepLabel,
          res.headers.idempotentReplay ? "Replayed original response (X-Idempotent-Replay: true)" : `Created ${recordId} (HTTP ${res.status})`,
          res.headers.idempotentReplay ? "info" : "success"
        );
      } catch (err) {
        consoleState.idemLog.unshift({
          step: stepLabel,
          status: err.status,
          idempotentReplay: err.idempotentReplay,
          body: err.rawBody || { error_code: err.errorCode, message: err.message, details: err.details },
        });
        renderIdemLog();
        showToast(`${stepLabel} (HTTP ${err.status})`, err.errorCode, "warning");
      }
    });
  }

  container.querySelector("#idem-step-1").addEventListener("click", (evt) =>
    runIdemStep("Step 1 — Original Request", "#idem-demo-orig-payload", evt.currentTarget)
  );
  container.querySelector("#idem-step-2").addEventListener("click", (evt) =>
    runIdemStep("Step 2 — Identical Retry (Same Key)", "#idem-demo-orig-payload", evt.currentTarget)
  );
  container.querySelector("#idem-step-3").addEventListener("click", (evt) =>
    runIdemStep("Step 3 — Different Payload (Same Key)", "#idem-demo-tampered-payload", evt.currentTarget)
  );
  container.querySelector("#idem-reset-demo-btn").addEventListener("click", () => {
    consoleState.idemKey = generateKey("idem-demo");
    consoleState.idemRecordId = `idem-rec-${Date.now().toString(36).slice(-4)}`;
    container.querySelector("#idem-demo-key").value = consoleState.idemKey;
    container.querySelector("#idem-demo-record-id").value = consoleState.idemRecordId;
    consoleState.idemLog = [];
    renderIdemLog();
  });
  container.querySelector("#idem-clear-log").addEventListener("click", () => {
    consoleState.idemLog = [];
    renderIdemLog();
  });

  renderPushOps();
  if (consoleState.lastPushResult) renderPushResults(consoleState.lastPushResult);
  renderIdemLog();
  await refreshClientDropdown();
  if (consoleState.selectedClientId) {
    await loadClientState(consoleState.selectedClientId);
  }
}
