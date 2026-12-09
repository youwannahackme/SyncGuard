/**
 * Shared UI helpers: XSS-safe escaping, formatting, status badges, toasts,
 * confirmation modals, JSON validation, and button busy-state management.
 */

export function escapeHtml(value) {
  if (value === null || value === undefined) return "";
  return String(value)
    .replace(/&/g, "&amp;")
    .replace(/</g, "&lt;")
    .replace(/>/g, "&gt;")
    .replace(/"/g, "&quot;")
    .replace(/'/g, "&#39;");
}

export function formatTimestamp(isoString) {
  if (!isoString) return "—";
  const d = new Date(isoString);
  if (Number.isNaN(d.getTime())) return String(isoString);
  return d.toISOString().replace("T", " ").replace(/\.\d+Z$/, " UTC");
}

export function prettyJson(value) {
  if (value === null || value === undefined) return "null";
  try {
    return JSON.stringify(value, null, 2);
  } catch {
    return String(value);
  }
}

export function parseJsonObject(text, fieldLabel = "Payload") {
  const trimmed = (text || "").trim();
  if (!trimmed) {
    return { ok: false, error: `${fieldLabel} cannot be empty.` };
  }
  let parsed;
  try {
    parsed = JSON.parse(trimmed);
  } catch (err) {
    return { ok: false, error: `${fieldLabel} is not valid JSON: ${err.message}` };
  }
  if (parsed === null || typeof parsed !== "object" || Array.isArray(parsed)) {
    return { ok: false, error: `${fieldLabel} must be a JSON object (e.g., {"key": "value"}).` };
  }
  return { ok: true, value: parsed };
}

export function generateKey(prefix = "op") {
  const rand =
    typeof crypto !== "undefined" && crypto.randomUUID
      ? crypto.randomUUID().slice(0, 8)
      : Math.random().toString(36).slice(2, 10);
  return `${prefix}-${Date.now().toString(36)}-${rand}`;
}

export function statusBadge(label, tone = "neutral") {
  return `<span class="badge status-${escapeHtml(tone)}">${escapeHtml(label)}</span>`;
}

export function conflictStatusBadge(status) {
  if (status === "OPEN") return statusBadge("OPEN", "warning");
  if (status === "RESOLVED" || status === "AUTO_RESOLVED" || status === "MANUALLY_RESOLVED") {
    return statusBadge(status, "success");
  }
  return statusBadge(status || "UNKNOWN", "neutral");
}

export function clientStatusBadge(isActive) {
  return isActive ? statusBadge("ACTIVE", "success") : statusBadge("DEACTIVATED", "danger");
}

export function opTypeBadge(opType) {
  if (opType === "CREATE") return statusBadge("CREATE", "info");
  if (opType === "UPDATE") return statusBadge("UPDATE", "neutral");
  if (opType === "DELETE") return statusBadge("DELETE", "danger");
  return statusBadge(opType || "—", "neutral");
}

export function outcomeBadge(outcome) {
  if (["APPLIED", "RESOLVED", "MANUALLY_RESOLVED", "AUTO_RESOLVED", "ACKED", "REGISTERED"].includes(outcome)) {
    return statusBadge(outcome, "success");
  }
  if (["REJECTED", "UNRESOLVED", "CONFLICT"].includes(outcome)) {
    return statusBadge(outcome, "warning");
  }
  if (["DEACTIVATED", "ERROR", "VALIDATION_ERROR", "IDEMPOTENCY_CONFLICT"].includes(outcome)) {
    return statusBadge(outcome, "danger");
  }
  return statusBadge(outcome || "—", "neutral");
}

export function renderErrorBox(err) {
  const code = err?.errorCode ? `[${escapeHtml(err.errorCode)}] ` : "";
  const msg = escapeHtml(err?.message || "An unexpected error occurred.");
  const corr = err?.correlationId
    ? `<div class="field-hint" style="margin-top:6px;">Correlation ID: <span class="mono">${escapeHtml(err.correlationId)}</span></div>`
    : "";
  return `<div class="alert alert-danger" role="alert"><strong>${code}</strong>${msg}${corr}</div>`;
}

export function showToast(title, message = "", tone = "info", durationMs = 3500) {
  const root = document.getElementById("toast-root");
  if (!root) return;
  while (root.children.length >= 2) {
    root.firstElementChild?.remove();
  }
  const toast = document.createElement("div");
  toast.className = `toast toast-${tone}`;
  toast.setAttribute("role", "status");
  toast.innerHTML = `
    <div>
      <div class="toast-title">${escapeHtml(title)}</div>
      ${message ? `<div class="toast-msg">${escapeHtml(message)}</div>` : ""}
    </div>
    <button type="button" class="icon-btn" aria-label="Dismiss notification">&times;</button>
  `;
  const remove = () => toast.remove();
  toast.querySelector("button").addEventListener("click", remove);
  root.appendChild(toast);
  if (durationMs > 0) {
    window.setTimeout(remove, durationMs);
  }
}

export function openModal({ title, bodyHtml, footerHtml, onMount }) {
  const overlay = document.getElementById("modal-root");
  const titleEl = document.getElementById("modal-title");
  const bodyEl = document.getElementById("modal-body");
  const footerEl = document.getElementById("modal-footer");
  const closeBtn = document.getElementById("modal-close-btn");

  titleEl.textContent = title;
  bodyEl.innerHTML = bodyHtml;
  footerEl.innerHTML = footerHtml || "";
  overlay.hidden = false;

  const close = () => {
    overlay.hidden = true;
    bodyEl.innerHTML = "";
    footerEl.innerHTML = "";
    document.removeEventListener("keydown", onKeyDown);
  };

  const onKeyDown = (evt) => {
    if (evt.key === "Escape") close();
  };

  closeBtn.onclick = close;
  overlay.onclick = (evt) => {
    if (evt.target === overlay) close();
  };
  document.addEventListener("keydown", onKeyDown);

  if (typeof onMount === "function") {
    onMount({ bodyEl, footerEl, close });
  }
  return close;
}

export function confirmAction({ title, message, confirmLabel = "Confirm", danger = false }) {
  return new Promise((resolve) => {
    openModal({
      title,
      bodyHtml: `<p style="margin:0;color:var(--text-secondary);">${escapeHtml(message)}</p>`,
      footerHtml: `
        <button type="button" class="btn btn-secondary" data-action="cancel">Cancel</button>
        <button type="button" class="btn ${danger ? "btn-danger" : "btn-primary"}" data-action="confirm">${escapeHtml(confirmLabel)}</button>
      `,
      onMount({ footerEl, close }) {
        footerEl.querySelector('[data-action="cancel"]').addEventListener("click", () => {
          close();
          resolve(false);
        });
        footerEl.querySelector('[data-action="confirm"]').addEventListener("click", () => {
          close();
          resolve(true);
        });
      },
    });
  });
}

export async function withButtonBusy(button, busyLabel, fn) {
  if (!button || button.disabled) return;
  const original = button.textContent;
  button.disabled = true;
  button.textContent = busyLabel;
  try {
    return await fn();
  } finally {
    button.disabled = false;
    button.textContent = original;
  }
}

export function describeAuditEvent(ev) {
  const rec = ev.record_id ? `record ${ev.record_id}` : "";
  const actor = ev.client_id || "system";
  switch (ev.event_type) {
    case "CLIENT_REGISTERED":
      return `Client ${actor} registered with initial cursors (0/0).`;
    case "CLIENT_DEACTIVATED":
      return `Client ${actor} deactivated; history preserved.`;
    case "RECORD_CREATED":
      return `${actor} created ${rec} (v${ev.resulting_version ?? 1}, seq #${ev.sync_seq ?? "—"}).`;
    case "RECORD_UPDATED":
      return `${actor} updated ${rec} from v${ev.previous_version ?? "?"} to v${ev.resulting_version ?? "?"}.`;
    case "RECORD_DELETED":
      return `${actor} soft-deleted ${rec} into tombstone v${ev.resulting_version ?? "?"}.`;
    case "CONFLICT_DETECTED":
      return `Conflict detected on ${rec} from ${actor} (base v${ev.base_version ?? "?"} vs server v${ev.previous_version ?? "?"}).`;
    case "CONFLICT_RESOLVED":
      return `${actor} resolved conflict on ${rec} to v${ev.resulting_version ?? "?"}.`;
    case "CONFLICT_MANUALLY_RESOLVED":
      return `${actor} manually resolved conflict on ${rec} to v${ev.resulting_version ?? "?"}.`;
    case "CONFLICT_RESOLUTION_BLOCKED":
      return `Automatic merge blocked by field conflicts on ${rec}; conflict kept OPEN.`;
    case "SYNC_ACKED":
      return `Client ${actor} acknowledged sync stream up to seq #${ev.sync_seq ?? "?"}.`;
    default:
      return `${ev.event_type} (${ev.outcome}) by ${actor}.`;
  }
}
