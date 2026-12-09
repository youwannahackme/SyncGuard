/**
 * Conflict Management view — inspect persisted conflicts with Base/Server/Client
 * snapshots and resolve via LATEST_WRITE_WINS, THREE_WAY_MERGE, or MANUAL.
 */

import { api } from "../api.js";
import {
  confirmAction,
  conflictStatusBadge,
  escapeHtml,
  formatTimestamp,
  parseJsonObject,
  prettyJson,
  renderErrorBox,
  showToast,
  statusBadge,
  withButtonBusy,
} from "../ui.js";

const viewState = {
  status: "",
  recordId: "",
  clientId: "",
  conflictType: "",
  limit: 20,
  offset: 0,
  selectedConflictId: null,
  selectedConflict: null,
  lastBlockedMerge: null,
  resolvedBy: "operator-console",
};

export async function renderConflicts(container, ctx) {
  container.innerHTML = `
    <div class="stack-lg">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Conflict Inspection &amp; Resolution</h2>
            <p class="card-desc">
              Review full base/server/client conflict evidence from <span class="mono">GET /api/v1/conflicts</span>
              and execute <span class="mono">LATEST_WRITE_WINS</span>, <span class="mono">THREE_WAY_MERGE</span>, or <span class="mono">MANUAL</span> resolution.
            </p>
          </div>
          <button type="button" id="conf-refresh-btn" class="btn btn-secondary btn-sm">Refresh</button>
        </div>

        <form id="conf-filter-form" class="filter-bar">
          <div class="field">
            <label for="conf-filter-status">Status</label>
            <select id="conf-filter-status" class="select">
              <option value="">All statuses</option>
              <option value="OPEN" ${viewState.status === "OPEN" ? "selected" : ""}>OPEN</option>
              <option value="RESOLVED" ${viewState.status === "RESOLVED" ? "selected" : ""}>RESOLVED</option>
            </select>
          </div>
          <div class="field">
            <label for="conf-filter-record">Record ID</label>
            <input id="conf-filter-record" class="input mono" type="text" placeholder="Filter by record_id" value="${escapeHtml(viewState.recordId)}" />
          </div>
          <div class="field">
            <label for="conf-filter-client">Client ID</label>
            <input id="conf-filter-client" class="input mono" type="text" placeholder="Filter by client_id" value="${escapeHtml(viewState.clientId)}" />
          </div>
          <div class="field">
            <label for="conf-filter-type">Conflict Type</label>
            <select id="conf-filter-type" class="select">
              <option value="">All types</option>
              <option value="STALE_UPDATE" ${viewState.conflictType === "STALE_UPDATE" ? "selected" : ""}>STALE_UPDATE</option>
              <option value="CREATE_COLLISION" ${viewState.conflictType === "CREATE_COLLISION" ? "selected" : ""}>CREATE_COLLISION</option>
              <option value="UPDATE_ON_DELETED" ${viewState.conflictType === "UPDATE_ON_DELETED" ? "selected" : ""}>UPDATE_ON_DELETED</option>
              <option value="DELETE_ON_UPDATED" ${viewState.conflictType === "DELETE_ON_UPDATED" ? "selected" : ""}>DELETE_ON_UPDATED</option>
              <option value="CONCURRENT_DELETE" ${viewState.conflictType === "CONCURRENT_DELETE" ? "selected" : ""}>CONCURRENT_DELETE</option>
            </select>
          </div>
          <div class="btn-group">
            <button type="submit" class="btn btn-secondary btn-sm">Apply</button>
            <button type="button" id="conf-filter-reset" class="btn btn-ghost btn-sm">Reset</button>
          </div>
        </form>

        <div id="conf-table-host">
          <div class="loading-box">Loading persisted conflicts...</div>
        </div>
      </section>

      <section id="conf-detail-host" class="card">
        <div class="card-header">
          <h3 class="card-title">Conflict Detail &amp; Resolution Panel</h3>
        </div>
        <div class="card-body">
          <div class="empty-state" style="padding:20px;">
            <p style="margin:0;">Select a conflict row above to compare Base, Server, and Client payloads and execute a resolution strategy.</p>
          </div>
        </div>
      </section>
    </div>
  `;

  function renderBlockedFieldTable(blockedData) {
    if (!blockedData || !blockedData.field_conflicts) return "";
    const entries = Object.entries(blockedData.field_conflicts);
    return `
      <div class="alert alert-warning" role="alert">
        <strong>THREE_WAY_MERGE Blocked (HTTP 409) — Conflict Remains OPEN</strong>
        <p style="margin:4px 0 8px;">
          Both server and client modified the following field(s) differently. SyncGuard did not silently overwrite either value.
          Review the values below and submit an explicit <strong>MANUAL</strong> merged payload (or confirm full-record LWW).
        </p>
        <div class="table-wrap" style="background:#ffffff;border:1px solid var(--warning-border);border-radius:6px;">
          <table>
            <thead>
              <tr>
                <th>Conflicting Field</th>
                <th>Base Value</th>
                <th>Server Value</th>
                <th>Client Value</th>
              </tr>
            </thead>
            <tbody>
              ${entries
                .map(
                  ([path, fc]) => `
                <tr>
                  <td class="mono" style="font-weight:600;">${escapeHtml(path)}</td>
                  <td class="mono">${fc.base_present ? escapeHtml(JSON.stringify(fc.base)) : "<em>(absent)</em>"}</td>
                  <td class="mono">${fc.server_present ? escapeHtml(JSON.stringify(fc.server)) : "<em>(absent)</em>"}</td>
                  <td class="mono">${fc.client_present ? escapeHtml(JSON.stringify(fc.client)) : "<em>(absent)</em>"}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
      </div>
    `;
  }

  function renderConflictDetail(conflict) {
    const host = container.querySelector("#conf-detail-host");
    if (!conflict) {
      host.innerHTML = `
        <div class="card-header"><h3 class="card-title">Conflict Detail &amp; Resolution Panel</h3></div>
        <div class="card-body"><div class="empty-state" style="padding:20px;"><p style="margin:0;">Select a conflict row above.</p></div></div>
      `;
      return;
    }

    const isOpen = conflict.status === "OPEN";
    const blockedForThis =
      viewState.lastBlockedMerge && viewState.lastBlockedMerge.conflict_id === conflict.id
        ? viewState.lastBlockedMerge
        : null;

    host.innerHTML = `
      <div class="card-header">
        <div>
          <h3 class="card-title mono">Conflict ${escapeHtml(conflict.id)}</h3>
          <p class="card-desc">Record <strong class="mono">${escapeHtml(conflict.record_id)}</strong> &middot; Type <strong class="mono">${escapeHtml(conflict.conflict_type)}</strong></p>
        </div>
        <div class="btn-group">
          ${conflictStatusBadge(conflict.status)}
          ${statusBadge(conflict.resolution_strategy, "neutral")}
        </div>
      </div>
      <div class="card-body stack-lg">
        <div class="kv-grid">
          <div class="kv-item"><div class="kv-label">Base Version</div><div class="kv-value mono">v${conflict.base_version}</div></div>
          <div class="kv-item"><div class="kv-label">Server Version</div><div class="kv-value mono">v${conflict.server_version}</div></div>
          <div class="kv-item"><div class="kv-label">Resulting Version</div><div class="kv-value mono">${conflict.resulting_version ? `v${conflict.resulting_version}` : "—"}</div></div>
          <div class="kv-item"><div class="kv-label">Originating Client</div><div class="kv-value mono">${escapeHtml(conflict.client_id)}</div></div>
          <div class="kv-item"><div class="kv-label">Detected At</div><div class="kv-value" style="font-size:12px;">${escapeHtml(formatTimestamp(conflict.created_at))}</div></div>
          <div class="kv-item"><div class="kv-label">Resolved By / At</div><div class="kv-value" style="font-size:12px;">${conflict.resolved_by ? `${escapeHtml(conflict.resolved_by)} · ${escapeHtml(formatTimestamp(conflict.resolved_at))}` : "Unresolved"}</div></div>
        </div>

        <div class="three-col">
          <div>
            <div class="kv-label" style="margin-bottom:5px;">Base Snapshot (v${conflict.base_version})</div>
            <pre class="json-block">${escapeHtml(prettyJson(conflict.base_payload))}</pre>
          </div>
          <div>
            <div class="kv-label" style="margin-bottom:5px;">Server Snapshot (v${conflict.server_version})</div>
            <pre class="json-block">${escapeHtml(prettyJson(conflict.server_payload))}</pre>
          </div>
          <div>
            <div class="kv-label" style="margin-bottom:5px;">Incoming Client Payload</div>
            <pre class="json-block">${escapeHtml(prettyJson(conflict.client_payload))}</pre>
          </div>
        </div>

        ${
          conflict.resolved_payload
            ? `<div>
                 <div class="kv-label" style="margin-bottom:5px;">Resolved Winning Payload (v${conflict.resulting_version})</div>
                 <pre class="json-block" style="border-color:var(--success-border);background:var(--success-bg);">${escapeHtml(prettyJson(conflict.resolved_payload))}</pre>
                 ${conflict.resolution_notes ? `<p class="field-hint" style="margin-top:6px;">Notes: ${escapeHtml(conflict.resolution_notes)}</p>` : ""}
               </div>`
            : ""
        }

        <div id="conf-resolution-feedback">
          ${blockedForThis ? renderBlockedFieldTable(blockedForThis) : ""}
        </div>

        ${
          isOpen
            ? `
          <div class="stack-md" style="border-top:1px solid var(--border-subtle);padding-top:16px;">
            <h4 class="card-title">Resolve Open Conflict</h4>
            <div class="form-grid">
              <div class="field">
                <label for="resolve-actor">resolved_by (Operator / Client ID) *</label>
                <input id="resolve-actor" class="input mono" type="text" value="${escapeHtml(viewState.resolvedBy)}" />
              </div>
              <div class="field">
                <label for="resolve-notes">Resolution Notes (optional)</label>
                <input id="resolve-notes" class="input" type="text" placeholder="Optional audit note" />
              </div>
            </div>

            <div class="three-col">
              <!-- Strategy 1: LATEST_WRITE_WINS -->
              <div class="op-card">
                <strong>1. LATEST_WRITE_WINS</strong>
                <p class="field-hint" style="margin:0;">
                  Full-record replacement using server-accepted order. Applies the persisted incoming client payload and
                  <strong>may overwrite server-only changes</strong>.
                </p>
                <button type="button" id="btn-resolve-lww" class="btn btn-danger btn-sm">Apply Full-Record LWW</button>
              </div>

              <!-- Strategy 2: THREE_WAY_MERGE -->
              <div class="op-card">
                <strong>2. THREE_WAY_MERGE</strong>
                <p class="field-hint" style="margin:0;">
                  Recursively merges independent field changes from Base, Server, and Client. If genuine same-field or
                  array conflicts exist, keeps conflict <strong>OPEN</strong> (HTTP 409).
                </p>
                <button type="button" id="btn-resolve-3wm" class="btn btn-primary btn-sm">Run Three-Way Merge</button>
              </div>

              <!-- Strategy 3: MANUAL -->
              <div class="op-card">
                <strong>3. MANUAL</strong>
                <p class="field-hint" style="margin:0;">
                  Submit an explicit JSON <span class="mono">merged_payload</span> below. Original base, server, and
                  client evidence stays intact in the database.
                </p>
                <button type="button" id="btn-resolve-manual" class="btn btn-secondary btn-sm">Submit Manual Resolution</button>
              </div>
            </div>

            <div class="field">
              <label for="manual-merged-payload">Manual merged_payload (JSON object — used by Strategy 3: MANUAL)</label>
              <textarea id="manual-merged-payload" class="textarea">${escapeHtml(prettyJson(conflict.server_payload || {}))}</textarea>
            </div>
          </div>`
            : `<div class="alert alert-success">This conflict is already <strong>RESOLVED</strong>. Original snapshots remain preserved for auditability.</div>`
        }
      </div>
    `;

    if (!isOpen) return;

    const fb = host.querySelector("#conf-resolution-feedback");
    const getActorAndNotes = () => {
      const actor = host.querySelector("#resolve-actor").value.trim();
      const notes = host.querySelector("#resolve-notes").value.trim();
      if (!actor) {
        fb.innerHTML = `<div class="alert alert-danger">resolved_by is required.</div>`;
        return null;
      }
      viewState.resolvedBy = actor;
      return { resolved_by: actor, resolution_notes: notes || undefined };
    };

    // LWW button (with mandatory confirmation!)
    host.querySelector("#btn-resolve-lww").addEventListener("click", async (evt) => {
      const meta = getActorAndNotes();
      if (!meta) return;
      const ok = await confirmAction({
        title: "Confirm Full-Record LATEST_WRITE_WINS?",
        message:
          "LATEST_WRITE_WINS replaces the ENTIRE authoritative record payload with the persisted incoming client payload and may overwrite server-only changes. Original server evidence will remain in conflict and audit history. Proceed?",
        confirmLabel: "Confirm Full-Record LWW",
        danger: true,
      });
      if (!ok) return;

      await withButtonBusy(evt.currentTarget, "Applying LWW...", async () => {
        try {
          const res = await api.resolveConflict(conflict.id, {
            strategy: "LATEST_WRITE_WINS",
            ...meta,
          });
          viewState.lastBlockedMerge = null;
          showToast(
            "Conflict resolved (LWW)",
            `Record ${res.data.record_id}: v${res.data.previous_server_version} -> v${res.data.new_version}`,
            "success"
          );
          await refreshAfterResolution(conflict.id);
        } catch (err) {
          fb.innerHTML = renderErrorBox(err);
        }
      });
    });

    // THREE_WAY_MERGE button
    host.querySelector("#btn-resolve-3wm").addEventListener("click", async (evt) => {
      const meta = getActorAndNotes();
      if (!meta) return;
      await withButtonBusy(evt.currentTarget, "Merging...", async () => {
        try {
          const res = await api.resolveConflict(conflict.id, {
            strategy: "THREE_WAY_MERGE",
            ...meta,
          });
          viewState.lastBlockedMerge = null;
          showToast(
            "Three-way merge succeeded",
            `Record ${res.data.record_id}: v${res.data.previous_server_version} -> v${res.data.new_version}`,
            "success"
          );
          await refreshAfterResolution(conflict.id);
        } catch (err) {
          if (err.status === 409 && err.rawBody && err.rawBody.status === "OPEN") {
            viewState.lastBlockedMerge = err.rawBody;
            fb.innerHTML = renderBlockedFieldTable(err.rawBody);
            showToast(
              "Merge blocked by field conflicts",
              `Conflicting fields: ${(err.rawBody.conflicting_fields || []).join(", ")}. Conflict remains OPEN.`,
              "warning"
            );
          } else {
            fb.innerHTML = renderErrorBox(err);
          }
        }
      });
    });

    // MANUAL button
    host.querySelector("#btn-resolve-manual").addEventListener("click", async (evt) => {
      const meta = getActorAndNotes();
      if (!meta) return;
      const parsed = parseJsonObject(
        host.querySelector("#manual-merged-payload").value,
        "Manual merged_payload"
      );
      if (!parsed.ok) {
        fb.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
        return;
      }
      await withButtonBusy(evt.currentTarget, "Submitting Manual...", async () => {
        try {
          const res = await api.resolveConflict(conflict.id, {
            strategy: "MANUAL",
            merged_payload: parsed.value,
            ...meta,
          });
          viewState.lastBlockedMerge = null;
          showToast(
            "Conflict resolved manually",
            `Record ${res.data.record_id}: v${res.data.previous_server_version} -> v${res.data.new_version}`,
            "success"
          );
          await refreshAfterResolution(conflict.id);
        } catch (err) {
          fb.innerHTML = renderErrorBox(err);
        }
      });
    });
  }

  async function refreshAfterResolution(conflictId) {
    await Promise.all([loadConflictsTable(conflictId), ctx.refreshHeaderBadges()]);
  }

  async function loadConflictsTable(reselectId = null) {
    const host = container.querySelector("#conf-table-host");
    host.innerHTML = `<div class="loading-box">Loading conflicts...</div>`;
    try {
      const res = await api.listConflicts({
        status: viewState.status || undefined,
        recordId: viewState.recordId || undefined,
        clientId: viewState.clientId || undefined,
        conflictType: viewState.conflictType || undefined,
        limit: viewState.limit,
        offset: viewState.offset,
      });
      const data = res.data;

      if (data.items.length === 0) {
        host.innerHTML = `
          <div class="empty-state">
            <h3>No conflicts match the current filters</h3>
            <p>Submit a stale update against an older <span class="mono">base_version</span> from Records or the Sync Console to generate a live conflict.</p>
          </div>
        `;
        if (reselectId) {
          // Reload target conflict without status filter if it transitioned out of OPEN filter
          const allRes = await api.listConflicts({ limit: 200, offset: 0 });
          const match = allRes.data.items.find((c) => c.id === reselectId);
          if (match) {
            viewState.selectedConflict = match;
            renderConflictDetail(match);
          }
        }
        return;
      }

      const targetId = reselectId || viewState.selectedConflictId;
      let matched = data.items.find((c) => c.id === targetId);
      if (!matched && reselectId) {
        const allRes = await api.listConflicts({ limit: 200, offset: 0 });
        matched = allRes.data.items.find((c) => c.id === reselectId) || null;
      }

      host.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Conflict ID</th>
                <th>Record</th>
                <th>Type</th>
                <th>Status</th>
                <th>Versions</th>
                <th>Client</th>
                <th>Detected</th>
              </tr>
            </thead>
            <tbody>
              ${data.items
                .map(
                  (c) => `
                <tr class="clickable-row ${viewState.selectedConflictId === c.id ? "selected-row" : ""}" data-conflict-id="${escapeHtml(c.id)}">
                  <td class="mono" style="font-size:12px;">${escapeHtml(c.id.slice(0, 12))}...</td>
                  <td class="mono" style="font-weight:600;">${escapeHtml(c.record_id)}</td>
                  <td class="mono" style="font-size:12px;">${escapeHtml(c.conflict_type)}</td>
                  <td>${conflictStatusBadge(c.status)}</td>
                  <td class="mono">v${c.base_version} &rarr; v${c.server_version}${c.resulting_version ? ` &rarr; v${c.resulting_version}` : ""}</td>
                  <td class="mono">${escapeHtml(c.client_id)}</td>
                  <td>${escapeHtml(formatTimestamp(c.created_at))}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
        <div class="pagination-bar">
          <span>Showing ${viewState.offset + 1}–${viewState.offset + data.items.length} of ${data.total} conflicts</span>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" id="conf-prev" ${viewState.offset === 0 ? "disabled" : ""}>Previous</button>
            <button type="button" class="btn btn-secondary btn-sm" id="conf-next" ${!data.has_more ? "disabled" : ""}>Next</button>
          </div>
        </div>
      `;

      host.querySelectorAll("tr.clickable-row").forEach((row) => {
        row.addEventListener("click", () => {
          const cid = row.dataset.conflictId;
          const found = data.items.find((c) => c.id === cid);
          if (!found) return;
          viewState.selectedConflictId = found.id;
          viewState.selectedConflict = found;
          host.querySelectorAll("tr.clickable-row").forEach((r) => r.classList.remove("selected-row"));
          row.classList.add("selected-row");
          renderConflictDetail(found);
        });
      });

      host.querySelector("#conf-prev").addEventListener("click", () => {
        viewState.offset = Math.max(0, viewState.offset - viewState.limit);
        loadConflictsTable();
      });
      host.querySelector("#conf-next").addEventListener("click", () => {
        viewState.offset += viewState.limit;
        loadConflictsTable();
      });

      if (matched) {
        viewState.selectedConflictId = matched.id;
        viewState.selectedConflict = matched;
        renderConflictDetail(matched);
      }
    } catch (err) {
      host.innerHTML = `<div class="card-body">${renderErrorBox(err)}</div>`;
    }
  }

  container.querySelector("#conf-filter-form").addEventListener("submit", (evt) => {
    evt.preventDefault();
    viewState.status = container.querySelector("#conf-filter-status").value;
    viewState.recordId = container.querySelector("#conf-filter-record").value.trim();
    viewState.clientId = container.querySelector("#conf-filter-client").value.trim();
    viewState.conflictType = container.querySelector("#conf-filter-type").value;
    viewState.offset = 0;
    loadConflictsTable();
  });

  container.querySelector("#conf-filter-reset").addEventListener("click", () => {
    viewState.status = "";
    viewState.recordId = "";
    viewState.clientId = "";
    viewState.conflictType = "";
    viewState.offset = 0;
    container.querySelector("#conf-filter-status").value = "";
    container.querySelector("#conf-filter-record").value = "";
    container.querySelector("#conf-filter-client").value = "";
    container.querySelector("#conf-filter-type").value = "";
    loadConflictsTable();
  });

  container.querySelector("#conf-refresh-btn").addEventListener("click", () => loadConflictsTable(viewState.selectedConflictId));

  await loadConflictsTable(viewState.selectedConflictId);
}
