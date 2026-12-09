/**
 * Client Management view — register clients idempotently, inspect cursor watermarks,
 * filter/paginate all registered clients, and deactivate clients without deleting history.
 */

import { api } from "../api.js";
import {
  clientStatusBadge,
  confirmAction,
  escapeHtml,
  formatTimestamp,
  parseJsonObject,
  prettyJson,
  renderErrorBox,
  showToast,
  withButtonBusy,
} from "../ui.js";

const viewState = {
  filterActive: "",
  limit: 20,
  offset: 0,
  selectedClientId: null,
};

export async function renderClients(container, ctx) {
  container.innerHTML = `
    <div class="stack-lg">
      <div class="two-col">
        <section class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Register Sync Client</h2>
              <p class="card-desc">
                Calls <span class="mono">POST /api/v1/clients/register</span>. Re-submitting an existing
                <span class="mono">client_id</span> returns its preserved state without resetting cursors.
              </p>
            </div>
          </div>
          <div class="card-body">
            <form id="register-client-form" class="stack-md">
              <div class="form-grid">
                <div class="field">
                  <label for="reg-client-id">Client ID *</label>
                  <input id="reg-client-id" class="input mono" type="text" required placeholder="e.g., edge-tablet-1" maxlength="128" />
                </div>
                <div class="field">
                  <label for="reg-client-name">Display Name (optional)</label>
                  <input id="reg-client-name" class="input" type="text" placeholder="e.g., Field Tablet Alpha" maxlength="255" />
                </div>
                <div class="field full">
                  <label for="reg-client-meta">Metadata JSON (optional)</label>
                  <textarea id="reg-client-meta" class="textarea" style="min-height:64px;" placeholder='{"platform": "windows", "region": "us-east"}'></textarea>
                </div>
              </div>
              <div id="register-client-feedback"></div>
              <div class="btn-group">
                <button type="submit" id="register-client-submit" class="btn btn-primary">Register Client</button>
              </div>
            </form>
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Direct Client Lookup</h2>
              <p class="card-desc">Fetch live status and cursor watermarks via <span class="mono">GET /api/v1/clients/{client_id}</span>.</p>
            </div>
          </div>
          <div class="card-body">
            <form id="lookup-client-form" class="form-row">
              <div class="field" style="flex:1;">
                <label for="lookup-client-id">Client ID</label>
                <input id="lookup-client-id" class="input mono" type="text" required placeholder="Enter registered client_id" />
              </div>
              <button type="submit" id="lookup-client-submit" class="btn btn-secondary">Inspect Client</button>
            </form>
            <div id="lookup-client-error" style="margin-top:12px;"></div>
            <div id="client-detail-panel" style="margin-top:14px;">
              <div class="empty-state" style="padding:18px;">
                <p style="margin:0;">Select a client from the table below or look up a client ID above.</p>
              </div>
            </div>
          </div>
        </section>
      </div>

      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Registered Clients</h2>
            <p class="card-desc">Authoritative <span class="mono">sync_clients</span> cursor watermarks (<span class="mono">last_synced_seq &le; last_offered_seq</span>).</p>
          </div>
          <div class="btn-group">
            <select id="clients-active-filter" class="select" style="width:auto;" aria-label="Filter clients by status">
              <option value="">All statuses</option>
              <option value="true">Active only</option>
              <option value="false">Deactivated only</option>
            </select>
            <button type="button" id="clients-refresh-btn" class="btn btn-secondary btn-sm">Refresh</button>
          </div>
        </div>
        <div id="clients-table-container">
          <div class="loading-box">Loading registered clients...</div>
        </div>
      </section>
    </div>
  `;

  const filterSelect = container.querySelector("#clients-active-filter");
  filterSelect.value = viewState.filterActive;

  async function loadClientDetail(clientId) {
    const detailPanel = container.querySelector("#client-detail-panel");
    const errBox = container.querySelector("#lookup-client-error");
    if (!clientId) return;
    errBox.innerHTML = "";
    detailPanel.innerHTML = `<div class="loading-box" style="padding:16px;">Loading client ${escapeHtml(clientId)}...</div>`;
    try {
      const res = await api.getClient(clientId);
      const c = res.data;
      viewState.selectedClientId = c.client_id;
      detailPanel.innerHTML = `
        <div class="stack-md">
          <div style="display:flex;align-items:center;justify-content:space-between;gap:8px;flex-wrap:wrap;">
            <div>
              <strong class="mono" style="font-size:14.5px;">${escapeHtml(c.client_id)}</strong>
              ${c.name ? `<span style="color:var(--text-secondary);margin-left:8px;">${escapeHtml(c.name)}</span>` : ""}
            </div>
            <div>${clientStatusBadge(c.is_active)}</div>
          </div>
          <div class="kv-grid">
            <div class="kv-item">
              <div class="kv-label">last_synced_seq</div>
              <div class="kv-value mono">#${c.last_synced_seq}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">last_offered_seq</div>
              <div class="kv-value mono">#${c.last_offered_seq}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Registered</div>
              <div class="kv-value" style="font-size:12px;">${escapeHtml(formatTimestamp(c.created_at))}</div>
            </div>
            <div class="kv-item">
              <div class="kv-label">Last Synced At</div>
              <div class="kv-value" style="font-size:12px;">${escapeHtml(formatTimestamp(c.last_synced_at))}</div>
            </div>
          </div>
          ${
            c.metadata
              ? `<div><div class="kv-label" style="margin-bottom:4px;">Metadata</div><pre class="json-block">${escapeHtml(prettyJson(c.metadata))}</pre></div>`
              : ""
          }
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" id="detail-refresh-client">Refresh Client</button>
            <button type="button" class="btn btn-secondary btn-sm" id="detail-open-sync">Open in Sync Console</button>
            ${
              c.is_active
                ? `<button type="button" class="btn btn-danger btn-sm" id="detail-deactivate-client">Deactivate Client</button>`
                : `<span class="field-hint">Deactivated at ${escapeHtml(formatTimestamp(c.deactivated_at))}</span>`
            }
          </div>
        </div>
      `;

      detailPanel.querySelector("#detail-refresh-client").addEventListener("click", () => loadClientDetail(c.client_id));
      detailPanel.querySelector("#detail-open-sync").addEventListener("click", () => {
        ctx.selectedSyncClientId = c.client_id;
        window.location.hash = "#sync";
      });
      const deactBtn = detailPanel.querySelector("#detail-deactivate-client");
      if (deactBtn) {
        deactBtn.addEventListener("click", () => handleDeactivate(c.client_id, deactBtn));
      }
    } catch (err) {
      detailPanel.innerHTML = "";
      errBox.innerHTML = renderErrorBox(err);
    }
  }

  async function handleDeactivate(clientId, btn) {
    const confirmed = await confirmAction({
      title: `Deactivate client "${clientId}"?`,
      message:
        "Deactivating this client prevents it from pushing, pulling, or acknowledging changes. All historical records, conflicts, and audit events are preserved.",
      confirmLabel: "Deactivate Client",
      danger: true,
    });
    if (!confirmed) return;

    await withButtonBusy(btn, "Deactivating...", async () => {
      try {
        await api.deactivateClient(clientId);
        showToast("Client deactivated", `${clientId} is now inactive; sync history preserved.`, "warning");
        await Promise.all([loadClientsTable(), loadClientDetail(clientId)]);
      } catch (err) {
        showToast("Deactivation failed", err.message, "danger");
      }
    });
  }

  async function loadClientsTable() {
    const tableHost = container.querySelector("#clients-table-container");
    tableHost.innerHTML = `<div class="loading-box">Loading clients...</div>`;
    try {
      const isActiveParam = viewState.filterActive === "" ? undefined : viewState.filterActive;
      const res = await api.listClients({
        isActive: isActiveParam,
        limit: viewState.limit,
        offset: viewState.offset,
      });
      const data = res.data;

      if (data.items.length === 0) {
        tableHost.innerHTML = `
          <div class="empty-state">
            <h3>No matching clients</h3>
            <p>Register your first synchronization client above to begin pushing, pulling, and acknowledging changes.</p>
          </div>
        `;
        return;
      }

      tableHost.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>Client ID</th>
                <th>Name</th>
                <th>Status</th>
                <th>last_synced_seq</th>
                <th>last_offered_seq</th>
                <th>Registered</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${data.items
                .map(
                  (c) => `
                <tr class="clickable-row ${viewState.selectedClientId === c.client_id ? "selected-row" : ""}" data-client-id="${escapeHtml(c.client_id)}">
                  <td class="mono" style="font-weight:600;">${escapeHtml(c.client_id)}</td>
                  <td>${escapeHtml(c.name || "—")}</td>
                  <td>${clientStatusBadge(c.is_active)}</td>
                  <td class="mono">#${c.last_synced_seq}</td>
                  <td class="mono">#${c.last_offered_seq}</td>
                  <td>${escapeHtml(formatTimestamp(c.created_at))}</td>
                  <td>
                    <div class="btn-group">
                      <button type="button" class="btn btn-secondary btn-sm" data-action="inspect" data-id="${escapeHtml(c.client_id)}">Inspect</button>
                      ${
                        c.is_active
                          ? `<button type="button" class="btn btn-danger btn-sm" data-action="deactivate" data-id="${escapeHtml(c.client_id)}">Deactivate</button>`
                          : ""
                      }
                    </div>
                  </td>
                </tr>`
                )
                .join("")}
            </tbody>
          </table>
        </div>
        <div class="pagination-bar">
          <span>Showing ${viewState.offset + 1}–${viewState.offset + data.items.length} of ${data.total} clients</span>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" id="clients-prev" ${viewState.offset === 0 ? "disabled" : ""}>Previous</button>
            <button type="button" class="btn btn-secondary btn-sm" id="clients-next" ${!data.has_more ? "disabled" : ""}>Next</button>
          </div>
        </div>
      `;

      tableHost.querySelectorAll('button[data-action="inspect"]').forEach((btn) => {
        btn.addEventListener("click", (evt) => {
          evt.stopPropagation();
          loadClientDetail(btn.dataset.id);
        });
      });

      tableHost.querySelectorAll('button[data-action="deactivate"]').forEach((btn) => {
        btn.addEventListener("click", (evt) => {
          evt.stopPropagation();
          handleDeactivate(btn.dataset.id, btn);
        });
      });

      tableHost.querySelectorAll("tr.clickable-row").forEach((row) => {
        row.addEventListener("click", () => loadClientDetail(row.dataset.clientId));
      });

      tableHost.querySelector("#clients-prev").addEventListener("click", () => {
        viewState.offset = Math.max(0, viewState.offset - viewState.limit);
        loadClientsTable();
      });
      tableHost.querySelector("#clients-next").addEventListener("click", () => {
        viewState.offset += viewState.limit;
        loadClientsTable();
      });
    } catch (err) {
      tableHost.innerHTML = `<div class="card-body">${renderErrorBox(err)}</div>`;
    }
  }

  // Register client form
  const regForm = container.querySelector("#register-client-form");
  regForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const feedback = container.querySelector("#register-client-feedback");
    const submitBtn = container.querySelector("#register-client-submit");
    feedback.innerHTML = "";

    const clientId = container.querySelector("#reg-client-id").value.trim();
    const name = container.querySelector("#reg-client-name").value.trim();
    const metaRaw = container.querySelector("#reg-client-meta").value.trim();

    const body = { client_id: clientId };
    if (name) body.name = name;
    if (metaRaw) {
      const parsed = parseJsonObject(metaRaw, "Metadata");
      if (!parsed.ok) {
        feedback.innerHTML = `<div class="alert alert-danger">${escapeHtml(parsed.error)}</div>`;
        return;
      }
      body.metadata = parsed.value;
    }

    await withButtonBusy(submitBtn, "Registering...", async () => {
      try {
        const res = await api.registerClient(body);
        const c = res.data;
        if (c.already_registered) {
          feedback.innerHTML = `<div class="alert alert-warning">Client <strong class="mono">${escapeHtml(c.client_id)}</strong> is already registered (HTTP 200). Existing cursors (<span class="mono">synced=${c.last_synced_seq}, offered=${c.last_offered_seq}</span>) and status were preserved unchanged.</div>`;
          showToast("Existing client returned", `${c.client_id} cursors preserved.`, "warning");
        } else {
          feedback.innerHTML = `<div class="alert alert-success">Registered client <strong class="mono">${escapeHtml(c.client_id)}</strong> (HTTP 201) with initial cursors 0/0.</div>`;
          showToast("Client registered", `${c.client_id} is active.`, "success");
          regForm.reset();
        }
        await Promise.all([loadClientsTable(), loadClientDetail(c.client_id)]);
      } catch (err) {
        feedback.innerHTML = renderErrorBox(err);
      }
    });
  });

  // Lookup client form
  const lookupForm = container.querySelector("#lookup-client-form");
  lookupForm.addEventListener("submit", async (evt) => {
    evt.preventDefault();
    const id = container.querySelector("#lookup-client-id").value.trim();
    if (!id) return;
    await loadClientDetail(id);
  });

  filterSelect.addEventListener("change", () => {
    viewState.filterActive = filterSelect.value;
    viewState.offset = 0;
    loadClientsTable();
  });

  container.querySelector("#clients-refresh-btn").addEventListener("click", () => loadClientsTable());

  await loadClientsTable();
  if (viewState.selectedClientId) {
    await loadClientDetail(viewState.selectedClientId);
  }
}
