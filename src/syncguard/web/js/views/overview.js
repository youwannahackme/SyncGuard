/**
 * Overview Dashboard view — live operational metrics, recent change_log stream,
 * and recent audit trail sourced exclusively from /api/v1/dashboard/summary and /health.
 */

import { api } from "../api.js";
import {
  describeAuditEvent,
  escapeHtml,
  formatTimestamp,
  opTypeBadge,
  outcomeBadge,
  renderErrorBox,
  statusBadge,
} from "../ui.js";

export async function renderOverview(container, ctx) {
  container.innerHTML = `<div class="loading-box">Loading live synchronization summary...</div>`;

  try {
    const [summaryRes, healthRes] = await Promise.all([api.dashboardSummary(8), api.health()]);
    const s = summaryRes.data;
    const h = healthRes.data;

    ctx.updateOpenConflictsBadge(s.open_conflicts);

    const recentChangesHtml =
      s.recent_changes.length === 0
        ? `<div class="empty-state">
            <h3>No synchronization changes yet</h3>
            <p>Create a record or push a batch in the Sync Console to populate the monotonic change log.</p>
            <a href="#sync" class="btn btn-primary btn-sm">Open Sync Console</a>
          </div>`
        : `<div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>Seq</th>
                  <th>Op</th>
                  <th>Record ID</th>
                  <th>Ver</th>
                  <th>Client</th>
                  <th>Committed</th>
                </tr>
              </thead>
              <tbody>
                ${s.recent_changes
                  .map(
                    (c) => `
                  <tr>
                    <td class="mono">#${c.sync_seq}</td>
                    <td>${opTypeBadge(c.operation_type)} ${c.is_deleted ? statusBadge("TOMBSTONE", "danger") : ""}</td>
                    <td class="mono">${escapeHtml(c.record_id)}</td>
                    <td class="mono">v${c.version}</td>
                    <td class="mono">${escapeHtml(c.client_id)}</td>
                    <td>${escapeHtml(formatTimestamp(c.timestamp))}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;

    const recentAuditsHtml =
      s.recent_audit_events.length === 0
        ? `<div class="empty-state">
            <h3>No audit events recorded</h3>
            <p>Registrations, mutations, conflicts, resolutions, and acknowledgements are logged here immutably.</p>
          </div>`
        : `<div class="table-wrap">
            <table>
              <thead>
                <tr>
                  <th>ID</th>
                  <th>Event</th>
                  <th>Outcome</th>
                  <th>Summary</th>
                </tr>
              </thead>
              <tbody>
                ${s.recent_audit_events
                  .map(
                    (ev) => `
                  <tr>
                    <td class="mono">#${ev.id}</td>
                    <td><span class="mono" style="font-size:12px;">${escapeHtml(ev.event_type)}</span></td>
                    <td>${outcomeBadge(ev.outcome)}</td>
                    <td style="color:var(--text-secondary);">${escapeHtml(describeAuditEvent(ev))}</td>
                  </tr>`
                  )
                  .join("")}
              </tbody>
            </table>
          </div>`;

    container.innerHTML = `
      <div class="stack-lg">
        <div class="alert alert-info" role="note">
          <strong>Local Development &amp; Hackathon Operator Console:</strong>
          Connected to single-node SQLite (${escapeHtml((h.database?.journal_mode || "unknown").toUpperCase())} mode, foreign keys ${h.database?.foreign_keys_enabled ? "ON" : "OFF"}, ${h.database?.table_count ?? 0}/7 tables ready).
          Client identity is based solely on <span class="mono">client_id</span> without authentication.
        </div>

        <section class="metrics-grid" aria-label="Key synchronization metrics">
          <div class="metric-card">
            <div class="metric-label">
              <span>Active Clients</span>
              ${statusBadge("SYNC", "info")}
            </div>
            <div class="metric-value" data-metric="active-clients">${s.active_clients}</div>
            <div class="metric-foot">${s.total_clients} registered &middot; ${s.inactive_clients} deactivated</div>
          </div>

          <div class="metric-card">
            <div class="metric-label">
              <span>Active Records</span>
              ${statusBadge("VERSIONED", "success")}
            </div>
            <div class="metric-value" data-metric="active-records">${s.active_records}</div>
            <div class="metric-foot">${s.deleted_records} tombstones &middot; ${s.total_records} total rows</div>
          </div>

          <div class="metric-card">
            <div class="metric-label">
              <span>Open Conflicts</span>
              ${s.open_conflicts > 0 ? statusBadge("ACTION NEEDED", "warning") : statusBadge("CLEAR", "success")}
            </div>
            <div class="metric-value" data-metric="open-conflicts">${s.open_conflicts}</div>
            <div class="metric-foot">${s.resolved_conflicts} resolved &middot; ${s.total_conflicts} total logged</div>
          </div>

          <div class="metric-card">
            <div class="metric-label">
              <span>Latest Sync Sequence</span>
              ${statusBadge("MONOTONIC", "neutral")}
            </div>
            <div class="metric-value mono" data-metric="latest-sync-seq">#${s.latest_sync_seq}</div>
            <div class="metric-foot">Snapshot at ${escapeHtml(formatTimestamp(s.generated_at))}</div>
          </div>
        </section>

        <section class="card">
          <div class="card-header">
            <div>
              <h2 class="card-title">Quick Operator Workflows</h2>
              <p class="card-desc">Every control executes directly against the local SyncGuard REST API.</p>
            </div>
            <div class="btn-group">
              <a href="#clients" class="btn btn-primary btn-sm">Manage Clients</a>
              <a href="#records" class="btn btn-secondary btn-sm">Explore Records</a>
              <a href="#sync" class="btn btn-secondary btn-sm">Run Sync Console</a>
              <a href="#conflicts" class="btn btn-secondary btn-sm">Inspect Conflicts (${s.open_conflicts})</a>
              <a href="#audit" class="btn btn-secondary btn-sm">View Audit Log</a>
            </div>
          </div>
        </section>

        <div class="two-col">
          <section class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Recent Synchronization Operations</h2>
                <p class="card-desc">Latest committed <span class="mono">change_log</span> entries (descending <span class="mono">sync_seq</span>).</p>
              </div>
              <a href="#sync" class="btn btn-ghost btn-sm">Sync Console &rarr;</a>
            </div>
            ${recentChangesHtml}
          </section>

          <section class="card">
            <div class="card-header">
              <div>
                <h2 class="card-title">Recent Audit Activity</h2>
                <p class="card-desc">Latest immutable <span class="mono">audit_events</span> ledger entries.</p>
              </div>
              <a href="#audit" class="btn btn-ghost btn-sm">Full Audit Log &rarr;</a>
            </div>
            ${recentAuditsHtml}
          </section>
        </div>
      </div>
    `;
  } catch (err) {
    container.innerHTML = renderErrorBox(err);
  }
}
