/**
 * Records Explorer view — paginated browsing, tombstone toggle, JSON detail inspector,
 * version-guarded Create / Edit / Soft-Delete modals with Idempotency-Key support.
 */

import { api } from "../api.js";
import {
  escapeHtml,
  formatTimestamp,
  generateKey,
  openModal,
  parseJsonObject,
  prettyJson,
  renderErrorBox,
  showToast,
  statusBadge,
  withButtonBusy,
} from "../ui.js";

const viewState = {
  entityType: "",
  includeDeleted: false,
  limit: 20,
  offset: 0,
  selectedRecordId: null,
  lastClientId: "operator-console",
};

export async function renderRecords(container, ctx) {
  container.innerHTML = `
    <div class="stack-lg">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Records Explorer</h2>
            <p class="card-desc">
              Browse versioned records via <span class="mono">/api/v1/records</span>. All edits enforce
              <span class="mono">base_version</span> checks and soft-delete tombstones.
            </p>
          </div>
          <div class="btn-group">
            <button type="button" id="records-create-btn" class="btn btn-primary btn-sm">+ Create Record</button>
            <button type="button" id="records-refresh-btn" class="btn btn-secondary btn-sm">Refresh</button>
          </div>
        </div>

        <form id="records-filter-form" class="filter-bar">
          <div class="field">
            <label for="rec-filter-entity">Entity Type</label>
            <input id="rec-filter-entity" class="input mono" type="text" placeholder="e.g., task" value="${escapeHtml(viewState.entityType)}" />
          </div>
          <div class="field" style="justify-content:flex-end;">
            <label class="checkbox-label" style="padding:7px 0;">
              <input id="rec-filter-deleted" type="checkbox" ${viewState.includeDeleted ? "checked" : ""} />
              <span>Include tombstones (deleted)</span>
            </label>
          </div>
          <div class="btn-group">
            <button type="submit" class="btn btn-secondary btn-sm">Apply Filters</button>
            <button type="button" id="rec-filter-clear" class="btn btn-ghost btn-sm">Reset</button>
          </div>
        </form>

        <div class="split-layout" style="padding:18px;">
          <div id="records-table-host" class="card" style="box-shadow:none;">
            <div class="loading-box">Loading records...</div>
          </div>

          <div id="record-detail-host" class="card" style="box-shadow:none;">
            <div class="card-header">
              <h3 class="card-title">Record Inspector</h3>
            </div>
            <div class="card-body">
              <div class="empty-state" style="padding:20px;">
                <p style="margin:0;">Select a record row to inspect its version, sync sequence, and JSON payload.</p>
              </div>
            </div>
          </div>
        </div>
      </section>
    </div>
  `;

  async function loadRecordDetail(recordId) {
    const detailHost = container.querySelector("#record-detail-host");
    if (!recordId) return;
    viewState.selectedRecordId = recordId;
    detailHost.innerHTML = `<div class="card-header"><h3 class="card-title">Record Inspector</h3></div><div class="loading-box">Loading ${escapeHtml(recordId)}...</div>`;

    try {
      const res = await api.getRecord(recordId, { includeDeleted: true });
      const rec = res.data;

      detailHost.innerHTML = `
        <div class="card-header">
          <div>
            <h3 class="card-title mono">${escapeHtml(rec.id)}</h3>
            <p class="card-desc">Entity: <span class="mono">${escapeHtml(rec.entity_type)}</span></p>
          </div>
          <div>${rec.is_deleted ? statusBadge("TOMBSTONE", "danger") : statusBadge("ACTIVE", "success")}</div>
        </div>
        <div class="card-body stack-md">
          <div class="kv-grid">
            <div class="kv-item">
              <div class="kv-label">Version</div>
              <div class="kv-value mono">v${rec.version}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Last Sync Seq</div>
              <div class="kv-value mono">#${rec.last_sync_seq}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Created By</div>
              <div class="kv-value mono" style="font-size:12.5px;">${escapeHtml(rec.created_by)}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Updated By</div>
              <div class="kv-value mono" style="font-size:12.5px;">${escapeHtml(rec.updated_by)}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Created At</div>
              <div class="kv-value" style="font-size:11.5px;">${escapeHtml(formatTimestamp(rec.created_at))}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Updated At</div>
              <div class="kv-value" style="font-size:11.5px;">${escapeHtml(formatTimestamp(rec.updated_at))}</div>
            </div>
          </div>
          ${
            rec.is_deleted
              ? `<div class="alert alert-warning">Soft-deleted tombstone by <strong class="mono">${escapeHtml(rec.deleted_by || "unknown")}</strong> at ${escapeHtml(formatTimestamp(rec.deleted_at))}. Updates cannot resurrect tombstones.</div>`
              : ""
          }
          <div>
            <div class="kv-label" style="margin-bottom:5px;">Authoritative JSON Payload</div>
            <pre class="json-block">${escapeHtml(prettyJson(rec.payload))}</pre>
          </div>
          <div class="btn-group">
            <button type="button" class="btn btn-primary btn-sm" id="detail-edit-record">Edit / Submit Update</button>
            ${
              !rec.is_deleted
                ? `<button type="button" class="btn btn-danger btn-sm" id="detail-delete-record">Soft Delete</button>`
                : ""
            }
            <button type="button" class="btn btn-secondary btn-sm" id="detail-refresh-record">Refresh</button>
          </div>
        </div>
      `;

      detailHost.querySelector("#detail-edit-record").addEventListener("click", () => openEditModal(rec));
      const delBtn = detailHost.querySelector("#detail-delete-record");
      if (delBtn) {
        delBtn.addEventListener("click", () => openDeleteModal(rec));
      }
      detailHost.querySelector("#detail-refresh-record").addEventListener("click", () => loadRecordDetail(rec.id));
    } catch (err) {
      detailHost.innerHTML = `<div class="card-header"><h3 class="card-title">Record Inspector</h3></div><div class="card-body">${renderErrorBox(err)}</div>`;
    }
  }

  async function loadRecordsTable() {
    const tableHost = container.querySelector("#records-table-host");
    tableHost.innerHTML = `<div class="loading-box">Loading records...</div>`;
    try {
      const res = await api.listRecords({
        entityType: viewState.entityType || undefined,
        includeDeleted: viewState.includeDeleted,
        limit: viewState.limit,
        offset: viewState.offset,
      });
      const data = res.data;

      if (data.items.length === 0) {
        tableHost.innerHTML = `
          <div class="empty-state">
            <h3>No records found</h3>
            <p>Create a record or adjust the entity type and tombstone filters above.</p>
          </div>
        `;
        return;
      }

      tableHost.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Record ID</th>
                <th>Entity</th>
                <th>Ver</th>
                <th>Seq</th>
                <th>Status</th>
                <th>Updated By</th>
              </tr>
            </thead>
            <tbody>
              ${data.items
                .map(
                  (r) => `
                <tr class="clickable-row ${viewState.selectedRecordId === r.id ? "selected-row" : ""}" data-record-id="${escapeHtml(r.id)}">
                  <td class="mono" style="font-weight:600;">${escapeHtml(r.id)}</td>
                  <td class="mono">${escapeHtml(r.entity_type)}</td>
                  <td class="mono">v${r.version}</td>
                  <td class="mono">#${r.last_sync_seq}</td>
                  <td>${r.is_deleted ? statusBadge("TOMBSTONE", "danger") : statusBadge("ACTIVE", "success")}</td>
                  <td class="mono">${escapeHtml(r.updated_by)}</td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
        <div class="pagination-bar">
          <span>Showing ${viewState.offset + 1}–${viewState.offset + data.items.length} of ${data.total}</span>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" id="rec-prev" ${viewState.offset === 0 ? "disabled" : ""}>Previous</button>
            <button type="button" class="btn btn-secondary btn-sm" id="rec-next" ${!data.has_more ? "disabled" : ""}>Next</button>
          </div>
        </div>
      `;

      tableHost.querySelectorAll("tr.clickable-row").forEach((row) => {
        row.addEventListener("click", () => {
          tableHost.querySelectorAll("tr.clickable-row").forEach((r) => r.classList.remove("selected-row"));
          row.classList.add("selected-row");
          loadRecordDetail(row.dataset.recordId);
        });
      });

      tableHost.querySelector("#rec-prev").addEventListener("click", () => {
        viewState.offset = Math.max(0, viewState.offset - viewState.limit);
        loadRecordsTable();
      });
      tableHost.querySelector("#rec-next").addEventListener("click", () => {
        viewState.offset += viewState.limit;
        loadRecordsTable();
      });
    } catch (err) {
      tableHost.innerHTML = `<div class="card-body">${renderErrorBox(err)}</div>`;
    }
  }

  function openCreateModal() {
    const initialKey = generateKey("create");
    openModal({
      title: "Create Synchronized Record",
      bodyHtml: `
        <form id="create-record-modal-form" class="stack-md">
          <div class="form-grid">
            <div class="field">
              <label for="m-create-id">Record ID (optional)</label>
              <input id="m-create-id" class="input mono" type="text" placeholder="Auto-generated UUID if blank" />
            </div>
            <div class="field">
              <label for="m-create-entity">Entity Type *</label>
              <input id="m-create-entity" class="input mono" type="text" required value="task" />
            </div>
            <div class="field">
              <label for="m-create-client">Client ID *</label>
              <input id="m-create-client" class="input mono" type="text" required value="${escapeHtml(viewState.lastClientId)}" />
            </div>
            <div class="field">
              <label for="m-create-idem">Idempotency-Key (optional)</label>
              <div style="display:flex;gap:6px;">
                <input id="m-create-idem" class="input mono" type="text" value="${escapeHtml(initialKey)}" />
                <button type="button" id="m-create-new-key" class="btn btn-secondary btn-sm">New</button>
              </div>
              <span class="field-hint">Keep the same key to test idempotent retry.</span>
            </div>
            <div class="field full">
              <label for="m-create-payload">JSON Payload *</label>
              <textarea id="m-create-payload" class="textarea" required>{\n  "title": "New Task",\n  "status": "open"\n}</textarea>
            </div>
          </div>
          <div id="m-create-feedback"></div>
        </form>
      `,
      footerHtml: `
        <button type="button" class="btn btn-secondary" data-action="close">Close</button>
        <button type="button" class="btn btn-primary" id="m-create-submit">Create Record</button>
      `,
      onMount({ bodyEl, footerEl, close }) {
        footerEl.querySelector('[data-action="close"]').addEventListener("click", close);
        bodyEl.querySelector("#m-create-new-key").addEventListener("click", () => {
          bodyEl.querySelector("#m-create-idem").value = generateKey("create");
        });

        const submitBtn = footerEl.querySelector("#m-create-submit");
        submitBtn.addEventListener("click", async () => {
          const fb = bodyEl.querySelector("#m-create-feedback");
          fb.innerHTML = "";
          const id = bodyEl.querySelector("#m-create-id").value.trim();
          const entityType = bodyEl.querySelector("#m-create-entity").value.trim();
          const clientId = bodyEl.querySelector("#m-create-client").value.trim();
          const idemKey = bodyEl.querySelector("#m-create-idem").value.trim();
          const parsed = parseJsonObject(bodyEl.querySelector("#m-create-payload").value, "Payload");
          if (!parsed.ok) {
            fb.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
            return;
          }
          if (!entityType || !clientId) {
            fb.innerHTML = `<div class="alert alert-danger">entity_type and client_id are required.</div>`;
            return;
          }
          viewState.lastClientId = clientId;
          const payload = { entity_type: entityType, client_id: clientId, payload: parsed.value };
          if (id) payload.id = id;

          await withButtonBusy(submitBtn, "Creating...", async () => {
            try {
              const res = await api.createRecord(payload, { idempotencyKey: idemKey || undefined });
              const rec = res.data;
              const replayNote = res.headers.idempotentReplay
                ? " (Replayed via X-Idempotent-Replay: true)"
                : "";
              fb.innerHTML = `<div class="alert alert-success">Created <strong class="mono">${escapeHtml(rec.id)}</strong> at v${rec.version} (seq #${rec.last_sync_seq})${replayNote}.</div>`;
              showToast("Record created", `${rec.id} (v${rec.version})${replayNote}`, "success");
              await Promise.all([loadRecordsTable(), loadRecordDetail(rec.id), ctx.refreshHeaderBadges()]);
            } catch (err) {
              fb.innerHTML = renderErrorBox(err);
              await ctx.refreshHeaderBadges();
            }
          });
        });
      },
    });
  }

  function openEditModal(rec) {
    const initialKey = generateKey("update");
    openModal({
      title: `Update Record: ${rec.id}`,
      bodyHtml: `
        <form class="stack-md">
          <div class="alert alert-info">
            Server version is <strong class="mono">v${rec.version}</strong>. Submitting a lower
            <span class="mono">base_version</span> intentionally triggers real conflict detection (<span class="mono">HTTP 409</span>) and persists a conflict record.
          </div>
          <div class="form-grid">
            <div class="field">
              <label for="m-edit-client">Client ID *</label>
              <input id="m-edit-client" class="input mono" type="text" required value="${escapeHtml(viewState.lastClientId)}" />
            </div>
            <div class="field">
              <label for="m-edit-base-ver">base_version *</label>
              <input id="m-edit-base-ver" class="input mono" type="number" min="1" required value="${rec.version}" />
            </div>
            <div class="field full">
              <label for="m-edit-idem">Idempotency-Key (optional)</label>
              <div style="display:flex;gap:6px;">
                <input id="m-edit-idem" class="input mono" type="text" value="${escapeHtml(initialKey)}" />
                <button type="button" id="m-edit-new-key" class="btn btn-secondary btn-sm">New Key</button>
              </div>
            </div>
            <div class="field full">
              <label for="m-edit-payload">JSON Payload *</label>
              <textarea id="m-edit-payload" class="textarea" required>${escapeHtml(prettyJson(rec.payload))}</textarea>
            </div>
          </div>
          <div id="m-edit-feedback"></div>
        </form>
      `,
      footerHtml: `
        <button type="button" class="btn btn-secondary" data-action="close">Close</button>
        <button type="button" class="btn btn-primary" id="m-edit-submit">Submit Update</button>
      `,
      onMount({ bodyEl, footerEl, close }) {
        footerEl.querySelector('[data-action="close"]').addEventListener("click", close);
        bodyEl.querySelector("#m-edit-new-key").addEventListener("click", () => {
          bodyEl.querySelector("#m-edit-idem").value = generateKey("update");
        });

        const submitBtn = footerEl.querySelector("#m-edit-submit");
        submitBtn.addEventListener("click", async () => {
          const fb = bodyEl.querySelector("#m-edit-feedback");
          fb.innerHTML = "";
          const clientId = bodyEl.querySelector("#m-edit-client").value.trim();
          const baseVersion = Number.parseInt(bodyEl.querySelector("#m-edit-base-ver").value, 10);
          const idemKey = bodyEl.querySelector("#m-edit-idem").value.trim();
          const parsed = parseJsonObject(bodyEl.querySelector("#m-edit-payload").value, "Payload");
          if (!parsed.ok) {
            fb.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
            return;
          }
          if (!clientId || Number.isNaN(baseVersion) || baseVersion < 1) {
            fb.innerHTML = `<div class="alert alert-danger">Valid client_id and positive base_version are required.</div>`;
            return;
          }
          viewState.lastClientId = clientId;

          await withButtonBusy(submitBtn, "Updating...", async () => {
            try {
              const res = await api.updateRecord(
                rec.id,
                { client_id: clientId, base_version: baseVersion, payload: parsed.value },
                { idempotencyKey: idemKey || undefined }
              );
              const updated = res.data;
              const replayNote = res.headers.idempotentReplay
                ? " (Replayed via X-Idempotent-Replay: true)"
                : "";
              fb.innerHTML = `<div class="alert alert-success">Updated <strong class="mono">${escapeHtml(updated.id)}</strong> to v${updated.version} (seq #${updated.last_sync_seq})${replayNote}.</div>`;
              showToast("Record updated", `${updated.id} -> v${updated.version}${replayNote}`, "success");
              await Promise.all([loadRecordsTable(), loadRecordDetail(updated.id), ctx.refreshHeaderBadges()]);
            } catch (err) {
              const conflictId = err.details?.conflict_id;
              const extra = conflictId
                ? `<div style="margin-top:8px;">Persisted Conflict ID: <strong class="mono">${escapeHtml(conflictId)}</strong> &mdash; <a href="#conflicts" id="jump-to-conflicts-link">Inspect in Conflicts</a></div>`
                : "";
              fb.innerHTML = renderErrorBox(err) + extra;
              const jump = fb.querySelector("#jump-to-conflicts-link");
              if (jump) jump.addEventListener("click", close);
              await ctx.refreshHeaderBadges();
            }
          });
        });
      },
    });
  }

  function openDeleteModal(rec) {
    const initialKey = generateKey("delete");
    openModal({
      title: `Soft-Delete Record: ${rec.id}`,
      bodyHtml: `
        <div class="stack-md">
          <div class="alert alert-warning">
            Soft-deleting creates a versioned <strong>tombstone</strong> (v${rec.version} &rarr; v${rec.version + 1}) so offline clients receive the deletion during incremental pull. No physical row is removed.
          </div>
          <div class="form-grid">
            <div class="field">
              <label for="m-del-client">Client ID *</label>
              <input id="m-del-client" class="input mono" type="text" required value="${escapeHtml(viewState.lastClientId)}" />
            </div>
            <div class="field">
              <label for="m-del-base-ver">base_version *</label>
              <input id="m-del-base-ver" class="input mono" type="number" min="1" required value="${rec.version}" />
            </div>
            <div class="field full">
              <label for="m-del-idem">Idempotency-Key (optional)</label>
              <input id="m-del-idem" class="input mono" type="text" value="${escapeHtml(initialKey)}" />
            </div>
          </div>
          <div id="m-del-feedback"></div>
        </div>
      `,
      footerHtml: `
        <button type="button" class="btn btn-secondary" data-action="close">Cancel</button>
        <button type="button" class="btn btn-danger" id="m-del-submit">Confirm Soft Delete</button>
      `,
      onMount({ bodyEl, footerEl, close }) {
        footerEl.querySelector('[data-action="close"]').addEventListener("click", close);
        const submitBtn = footerEl.querySelector("#m-del-submit");
        submitBtn.addEventListener("click", async () => {
          const fb = bodyEl.querySelector("#m-del-feedback");
          fb.innerHTML = "";
          const clientId = bodyEl.querySelector("#m-del-client").value.trim();
          const baseVersion = Number.parseInt(bodyEl.querySelector("#m-del-base-ver").value, 10);
          const idemKey = bodyEl.querySelector("#m-del-idem").value.trim();
          if (!clientId || Number.isNaN(baseVersion) || baseVersion < 1) {
            fb.innerHTML = `<div class="alert alert-danger">Valid client_id and base_version are required.</div>`;
            return;
          }
          viewState.lastClientId = clientId;

          await withButtonBusy(submitBtn, "Deleting...", async () => {
            try {
              const res = await api.deleteRecord(
                rec.id,
                { client_id: clientId, base_version: baseVersion },
                { idempotencyKey: idemKey || undefined }
              );
              const tomb = res.data;
              showToast("Tombstone created", `${tomb.id} soft-deleted at v${tomb.version}`, "warning");
              close();
              await Promise.all([loadRecordsTable(), loadRecordDetail(tomb.id), ctx.refreshHeaderBadges()]);
            } catch (err) {
              fb.innerHTML = renderErrorBox(err);
              await ctx.refreshHeaderBadges();
            }
          });
        });
      },
    });
  }

  // Event wiring
  container.querySelector("#records-create-btn").addEventListener("click", openCreateModal);
  container.querySelector("#records-refresh-btn").addEventListener("click", () => loadRecordsTable());

  container.querySelector("#records-filter-form").addEventListener("submit", (evt) => {
    evt.preventDefault();
    viewState.entityType = container.querySelector("#rec-filter-entity").value.trim();
    viewState.includeDeleted = container.querySelector("#rec-filter-deleted").checked;
    viewState.offset = 0;
    loadRecordsTable();
  });

  container.querySelector("#rec-filter-clear").addEventListener("click", () => {
    viewState.entityType = "";
    viewState.includeDeleted = false;
    viewState.offset = 0;
    container.querySelector("#rec-filter-entity").value = "";
    container.querySelector("#rec-filter-deleted").checked = false;
    loadRecordsTable();
  });

  await loadRecordsTable();
  if (viewState.selectedRecordId) {
    await loadRecordDetail(viewState.selectedRecordId);
  }
}
