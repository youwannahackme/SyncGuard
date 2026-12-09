/**
 * SyncGuard Operator Console — Application Router, Health Monitor & Shell Controller.
 */

import { api } from "./api.js";
import { renderAudit } from "./views/audit.js";
import { renderClients } from "./views/clients.js";
import { renderConflicts } from "./views/conflicts.js";
import { renderOverview } from "./views/overview.js";
import { renderRecords } from "./views/records.js";
import { renderSyncConsole } from "./views/syncConsole.js";

const ROUTES = {
  overview: {
    title: "Overview",
    subtitle: "Real-time operational snapshot from the SyncGuard SQLite engine",
    render: renderOverview,
  },
  clients: {
    title: "Clients",
    subtitle: "Register synchronization clients, inspect cursors, and manage active status",
    render: renderClients,
  },
  records: {
    title: "Records Explorer",
    subtitle: "Browse versioned records, inspect JSON payloads, and submit version-checked mutations",
    render: renderRecords,
  },
  sync: {
    title: "Sync Console",
    subtitle: "Interactive playground for batch push, paginated pull, bounded ack, and idempotency",
    render: renderSyncConsole,
  },
  conflicts: {
    title: "Conflict Management",
    subtitle: "Compare Base, Server, and Client snapshots and execute LWW, Three-Way Merge, or Manual resolution",
    render: renderConflicts,
  },
  audit: {
    title: "Audit Log",
    subtitle: "Strictly read-only immutable ledger of synchronization, conflict, and client events",
    render: renderAudit,
  },
};

const appContext = {
  selectedSyncClientId: null,
  updateOpenConflictsBadge(count) {
    const badge = document.getElementById("nav-open-conflicts-badge");
    if (!badge) return;
    if (count > 0) {
      badge.textContent = String(count);
      badge.hidden = false;
    } else {
      badge.hidden = true;
    }
  },
  async refreshHeaderBadges() {
    try {
      const res = await api.dashboardSummary(1);
      appContext.updateOpenConflictsBadge(res.data.open_conflicts);
    } catch {
      // Ignore transient badge error; main views display explicit errors
    }
  },
};

function resolveRouteKey() {
  const raw = (window.location.hash || "#overview").replace(/^#/, "").trim().toLowerCase();
  return ROUTES[raw] ? raw : "overview";
}

function closeMobileSidebar() {
  document.getElementById("sidebar")?.classList.remove("open");
  const backdrop = document.getElementById("sidebar-backdrop");
  if (backdrop) backdrop.hidden = true;
}

function openMobileSidebar() {
  document.getElementById("sidebar")?.classList.add("open");
  const backdrop = document.getElementById("sidebar-backdrop");
  if (backdrop) backdrop.hidden = false;
}

async function refreshHealthIndicator() {
  const pill = document.getElementById("api-status-pill");
  const label = document.getElementById("api-status-label");
  const sidebarBox = document.getElementById("sidebar-health-box");

  try {
    const res = await api.health();
    const h = res.data;
    const healthy = h.status === "ok" && h.database?.status === "connected";

    pill.className = `status-pill ${healthy ? "status-success" : "status-warning"}`;
    label.textContent = healthy ? "API Healthy" : "API Degraded";

    sidebarBox.innerHTML = `
      <span class="health-dot ${healthy ? "ok" : "error"}"></span>
      <div class="health-meta">
        <span class="health-title">${healthy ? "Engine Healthy" : "Engine Degraded"}</span>
        <span class="health-sub">SQLite ${(h.database?.journal_mode || "").toUpperCase()} &middot; FK ${h.database?.foreign_keys_enabled ? "ON" : "OFF"} &middot; ${h.database?.table_count ?? 0} tables</span>
      </div>
    `;
  } catch {
    pill.className = "status-pill status-danger";
    label.textContent = "API Unreachable";
    sidebarBox.innerHTML = `
      <span class="health-dot error"></span>
      <div class="health-meta">
        <span class="health-title">Disconnected</span>
        <span class="health-sub">Cannot reach /health</span>
      </div>
    `;
  }
}

async function renderCurrentRoute() {
  const key = resolveRouteKey();
  const route = ROUTES[key];

  document.getElementById("page-title").textContent = route.title;
  document.getElementById("page-subtitle").textContent = route.subtitle;

  document.querySelectorAll(".nav-item[data-route]").forEach((el) => {
    const isActive = el.dataset.route === key;
    el.classList.toggle("active", isActive);
    if (isActive) {
      el.setAttribute("aria-current", "page");
    } else {
      el.removeAttribute("aria-current");
    }
  });

  closeMobileSidebar();

  const content = document.getElementById("app-content");
  await route.render(content, appContext);
}

function init() {
  document.getElementById("mobile-menu-btn")?.addEventListener("click", openMobileSidebar);
  document.getElementById("sidebar-close-btn")?.addEventListener("click", closeMobileSidebar);
  document.getElementById("sidebar-backdrop")?.addEventListener("click", closeMobileSidebar);

  document.getElementById("global-refresh-btn")?.addEventListener("click", async () => {
    await Promise.all([refreshHealthIndicator(), appContext.refreshHeaderBadges(), renderCurrentRoute()]);
  });

  window.addEventListener("hashchange", () => {
    renderCurrentRoute();
  });

  refreshHealthIndicator();
  appContext.refreshHeaderBadges();
  renderCurrentRoute();

  // Lightweight periodic health check every 30s
  window.setInterval(refreshHealthIndicator, 30000);
}

init();
