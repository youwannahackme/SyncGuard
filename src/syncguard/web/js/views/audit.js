/**
 * Audit Log view — strictly read-only paginated inspection of immutable audit_events
 * with multi-field filtering, date ranges, human-readable summaries, and expandable JSON details.
 */

import { api } from "../api.js";
import {
  describeAuditEvent,
  escapeHtml,
  formatTimestamp,
  outcomeBadge,
  prettyJson,
  renderErrorBox,
} from "../ui.js";

const AUDIT_EVENT_TYPES = [
  "CLIENT_REGISTERED",
  "CLIENT_DEACTIVATED",
  "RECORD_CREATED",
  "RECORD_UPDATED",
  "RECORD_DELETED",
  "CONFLICT_DETECTED",
  "CONFLICT_RESOLVED",
  "CONFLICT_RESOLUTION_BLOCKED",
  "CONFLICT_MANUALLY_RESOLVED",
  "SYNC_ACKED",
];

const AUDIT_OUTCOMES = [
  "APPLIED",
  "RESOLVED",
  "UNRESOLVED",
  "REJECTED",
  "MANUALLY_RESOLVED",
  "REGISTERED",
  "DEACTIVATED",
  "ACKED",
];

const viewState = {
  recordId: "",
  clientId: "",
  eventType: "",
  outcome: "",
  conflictId: "",
  createdFrom: "",
  createdTo: "",
  limit: 25,
  offset: 0,
  expandedIds: new Set(),
};

function toIsoIfSet(localDatetimeValue) {
  if (!localDatetimeValue) return undefined;
  const dt = new Date(localDatetimeValue);
  return Number.isNaN(dt.getTime()) ? undefined : dt.toISOString();
}

export async function renderAudit(container) {
  container.innerHTML = `
    <div class="stack-lg">
      <section class="card">
        <div class="card-header">
          <div>
            <h2 class="card-title">Immutable Audit Log</h2>
            <p class="card-desc">
              Strictly read-only ledger backed by <span class="mono">GET /api/v1/audit</span> ordered deterministically by ascending event ID.
            </p>
          </div>
          <button type="button" id="audit-refresh-btn" class="btn btn-secondary btn-sm">Refresh</button>
        </div>

        <form id="audit-filter-form" class="filter-bar">
          <div class="field">
            <label for="aud-record">Record ID</label>
            <input id="aud-record" class="input mono" type="text" placeholder="Filter record_id" value="${escapeHtml(viewState.recordId)}" />
          </div>
          <div class="field">
            <label for="aud-client">Client ID</label>
            <input id="aud-client" class="input mono" type="text" placeholder="Filter client_id" value="${escapeHtml(viewState.clientId)}" />
          </div>
          <div class="field">
            <label for="aud-event-type">Event Type</label>
            <select id="aud-event-type" class="select">
              <option value="">All event types</option>
              ${AUDIT_EVENT_TYPES.map((t) => `<option value="${t}" ${viewState.eventType === t ? "selected" : ""}>${t}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="aud-outcome">Outcome</label>
            <select id="aud-outcome" class="select">
              <option value="">All outcomes</option>
              ${AUDIT_OUTCOMES.map((o) => `<option value="${o}" ${viewState.outcome === o ? "selected" : ""}>${o}</option>`).join("")}
            </select>
          </div>
          <div class="field">
            <label for="aud-conflict">Conflict ID</label>
            <input id="aud-conflict" class="input mono" type="text" placeholder="Filter conflict_id" value="${escapeHtml(viewState.conflictId)}" />
          </div>
          <div class="field">
            <label for="aud-from">Created From</label>
            <input id="aud-from" class="input" type="datetime-local" value="${escapeHtml(viewState.createdFrom)}" />
          </div>
          <div class="field">
            <label for="aud-to">Created To</label>
            <input id="aud-to" class="input" type="datetime-local" value="${escapeHtml(viewState.createdTo)}" />
          </div>
          <div class="btn-group">
            <button type="submit" class="btn btn-secondary btn-sm">Apply Filters</button>
            <button type="button" id="aud-reset-btn" class="btn btn-ghost btn-sm">Reset</button>
          </div>
        </form>

        <div id="audit-table-host">
          <div class="loading-box">Loading immutable audit log...</div>
        </div>
      </section>
    </div>
  `;

  async function loadAuditTable() {
    const host = container.querySelector("#audit-table-host");
    host.innerHTML = `<div class="loading-box">Loading audit events...</div>`;
    try {
      const res = await api.listAudit({
        recordId: viewState.recordId || undefined,
        clientId: viewState.clientId || undefined,
        eventType: viewState.eventType || undefined,
        outcome: viewState.outcome || undefined,
        conflictId: viewState.conflictId || undefined,
        createdFrom: toIsoIfSet(viewState.createdFrom),
        createdTo: toIsoIfSet(viewState.createdTo),
        limit: viewState.limit,
        offset: viewState.offset,
      });
      const data = res.data;

      if (data.items.length === 0) {
        host.innerHTML = `
          <div class="empty-state">
            <h3>No audit events found</h3>
            <p>Adjust your filters or perform client registrations, record mutations, conflict resolutions, or sync acknowledgements.</p>
          </div>
        `;
        return;
      }

      const rowsHtml = data.items
        .map((ev) => {
          const isExpanded = viewState.expandedIds.has(ev.id);
          return `
            <tr>
              <td class="mono">#${ev.id}</td>
              <td style="font-size:12px;white-space:nowrap;">${escapeHtml(formatTimestamp(ev.created_at))}</td>
              <td class="mono">${escapeHtml(ev.client_id || "—")}</td>
              <td class="mono" style="font-size:12px;">${escapeHtml(ev.event_type)}</td>
              <td>${outcomeBadge(ev.outcome)}</td>
              <td class="mono" style="font-size:12px;">${escapeHtml(ev.record_id || "—")}</td>
              <td style="color:var(--text-secondary);">${escapeHtml(describeAuditEvent(ev))}</td>
              <td>
                <button type="button" class="btn btn-ghost btn-sm" data-toggle-audit="${ev.id}" aria-expanded="${isExpanded}">
                  ${isExpanded ? "Hide" : "Details"}
                </button>
              </td>
            </tr>
            ${
              isExpanded
                ? `<tr class="audit-detail-row">
                    <td colspan="8">
                      <div class="kv-grid" style="margin-bottom:10px;">
                        <div class="kv-item"><div class="kv-label">Correlation ID</div><div class="kv-value mono" style="font-size:12px;">${escapeHtml(ev.correlation_id || "—")}</div></div>
                        <div class="kv-item"><div class="kv-label">Idempotency Key</div><div class="kv-value mono" style="font-size:12px;">${escapeHtml(ev.idempotency_key || "—")}</div></div>
                        <div class="kv-item"><div class="kv-label">Conflict ID</div><div class="kv-value mono" style="font-size:12px;">${escapeHtml(ev.conflict_id || "—")}</div></div>
                        <div class="kv-item"><div class="kv-label">Versions / Seq</div><div class="kv-value mono" style="font-size:12px;">base=${ev.base_version ?? "—"} prev=${ev.previous_version ?? "—"} res=${ev.resulting_version ?? "—"} seq=${ev.sync_seq ?? "—"}</div></div>
                      </div>
                      <pre class="json-block">${escapeHtml(prettyJson(ev.details))}</pre>
                    </td>
                  </tr>`
                : ""
            }
          `;
        })
        .join("");

      host.innerHTML = `
        <div class="table-wrap">
          <table>
            <thead>
              <tr>
                <th>ID</th>
                <th>Timestamp</th>
                <th>Client</th>
                <th>Event Type</th>
                <th>Outcome</th>
                <th>Record ID</th>
                <th>Description</th>
                <th></th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
        <div class="pagination-bar">
          <span>Showing ${viewState.offset + 1}–${viewState.offset + data.items.length} of ${data.total} audit events</span>
          <div class="btn-group">
            <button type="button" class="btn btn-secondary btn-sm" id="aud-prev" ${viewState.offset === 0 ? "disabled" : ""}>Previous</button>
            <button type="button" class="btn btn-secondary btn-sm" id="aud-next" ${!data.has_more ? "disabled" : ""}>Next</button>
          </div>
        </div>
      `;

      host.querySelectorAll("[data-toggle-audit]").forEach((btn) => {
        btn.addEventListener("click", () => {
          const id = Number.parseInt(btn.dataset.toggleAudit, 10);
          if (viewState.expandedIds.has(id)) {
            viewState.expandedIds.delete(id);
          } else {
            viewState.expandedIds.add(id);
          }
          loadAuditTable();
        });
      });

      host.querySelector("#aud-prev").addEventListener("click", () => {
        viewState.offset = Math.max(0, viewState.offset - viewState.limit);
        loadAuditTable();
      });
      host.querySelector("#aud-next").addEventListener("click", () => {
        viewState.offset += viewState.limit;
        loadAuditTable();
      });
    } catch (err) {
      host.innerHTML = `<div class="card-body">${renderErrorBox(err)}</div>`;
    }
  }

  container.querySelector("#audit-filter-form").addEventListener("submit", (evt) => {
    evt.preventDefault();
    viewState.recordId = container.querySelector("#aud-record").value.trim();
    viewState.clientId = container.querySelector("#aud-client").value.trim();
    viewState.eventType = container.querySelector("#aud-event-type").value;
    viewState.outcome = container.querySelector("#aud-outcome").value;
    viewState.conflictId = container.querySelector("#aud-conflict").value.trim();
    viewState.createdFrom = container.querySelector("#aud-from").value;
    viewState.createdTo = container.querySelector("#aud-to").value;
    viewState.offset = 0;
    loadAuditTable();
  });

  container.querySelector("#aud-reset-btn").addEventListener("click", () => {
    viewState.recordId = "";
    viewState.clientId = "";
    viewState.eventType = "";
    viewState.outcome = "";
    viewState.conflictId = "";
    viewState.createdFrom = "";
    viewState.createdTo = "";
    viewState.offset = 0;
    viewState.expandedIds.clear();
    container.querySelector("#audit-filter-form").reset();
    loadAuditTable();
  });

  container.querySelector("#audit-refresh-btn").addEventListener("click", () => loadAuditTable());

  await loadAuditTable();
}
