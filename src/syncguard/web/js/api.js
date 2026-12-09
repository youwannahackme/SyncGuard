/**
 * Centralized SyncGuard HTTP API client.
 *
 * Uses the same-origin local FastAPI backend, parses JSON safely, preserves HTTP
 * status codes and diagnostic headers (X-Idempotent-Replay, X-Correlation-ID),
 * and returns uniform structured ApiError objects on 4xx/5xx responses.
 */

export class ApiError extends Error {
  constructor({ status, errorCode, message, details, correlationId, idempotentReplay, rawBody }) {
    super(message || `Request failed with HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.errorCode = errorCode || `HTTP_${status}`;
    this.details = details ?? null;
    this.correlationId = correlationId ?? null;
    this.idempotentReplay = Boolean(idempotentReplay);
    this.rawBody = rawBody ?? null;
  }
}

const API_BASE = "";

function buildQuery(params = {}) {
  const qs = new URLSearchParams();
  for (const [key, value] of Object.entries(params)) {
    if (value !== undefined && value !== null && value !== "") {
      qs.set(key, String(value));
    }
  }
  const encoded = qs.toString();
  return encoded ? `?${encoded}` : "";
}

async function request(method, path, { params, body, headers = {} } = {}) {
  const url = `${API_BASE}${path}${buildQuery(params)}`;
  const reqHeaders = { Accept: "application/json", ...headers };
  const options = { method, headers: reqHeaders };

  if (body !== undefined) {
    reqHeaders["Content-Type"] = "application/json";
    options.body = JSON.stringify(body);
  }

  let response;
  try {
    response = await fetch(url, options);
  } catch (_networkErr) {
    throw new ApiError({
      status: 0,
      errorCode: "NETWORK_ERROR",
      message: "Unable to reach the local SyncGuard API server. Verify Uvicorn is running.",
    });
  }

  const contentType = response.headers.get("content-type") || "";
  const idempotentReplay = response.headers.get("x-idempotent-replay") === "true";
  const correlationId = response.headers.get("x-correlation-id");

  let parsed = null;
  let rawText = null;
  try {
    if (contentType.includes("application/json")) {
      parsed = await response.json();
    } else {
      rawText = await response.text();
    }
  } catch (_parseErr) {
    rawText = "Received an unreadable response payload from the server.";
  }

  if (!response.ok) {
    const errorCode =
      (parsed && (parsed.error_code || (parsed.status === "OPEN" ? "MERGE_FIELD_CONFLICT" : null))) ||
      `HTTP_${response.status}`;
    const message =
      (parsed && parsed.message) ||
      (parsed && parsed.status === "OPEN"
        ? `Three-way merge blocked by field conflict(s): ${(parsed.conflicting_fields || []).join(", ")}`
        : null) ||
      rawText ||
      `Request failed with status ${response.status}.`;
    throw new ApiError({
      status: response.status,
      errorCode,
      message,
      details: parsed && parsed.details !== undefined ? parsed.details : parsed,
      correlationId: (parsed && parsed.correlation_id) || correlationId,
      idempotentReplay,
      rawBody: parsed,
    });
  }

  return {
    status: response.status,
    data: parsed,
    headers: {
      correlationId,
      idempotentReplay,
      rawIdempotentReplay: response.headers.get("x-idempotent-replay"),
    },
  };
}

export const api = {
  health() {
    return request("GET", "/health");
  },

  dashboardSummary(recentLimit = 8) {
    return request("GET", "/api/v1/dashboard/summary", {
      params: { recent_limit: recentLimit },
    });
  },

  // Clients
  listClients({ isActive, limit = 50, offset = 0 } = {}) {
    return request("GET", "/api/v1/clients", {
      params: { is_active: isActive, limit, offset },
    });
  },

  getClient(clientId) {
    return request("GET", `/api/v1/clients/${encodeURIComponent(clientId)}`);
  },

  registerClient(payload) {
    return request("POST", "/api/v1/clients/register", { body: payload });
  },

  deactivateClient(clientId) {
    return request("POST", `/api/v1/clients/${encodeURIComponent(clientId)}/deactivate`);
  },

  // Records
  listRecords({ entityType, includeDeleted = false, limit = 25, offset = 0 } = {}) {
    return request("GET", "/api/v1/records", {
      params: {
        entity_type: entityType,
        include_deleted: includeDeleted,
        limit,
        offset,
      },
    });
  },

  getRecord(recordId, { includeDeleted = true } = {}) {
    return request("GET", `/api/v1/records/${encodeURIComponent(recordId)}`, {
      params: { include_deleted: includeDeleted },
    });
  },

  createRecord(payload, { idempotencyKey } = {}) {
    const headers = idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {};
    return request("POST", "/api/v1/records", { body: payload, headers });
  },

  updateRecord(recordId, payload, { idempotencyKey } = {}) {
    const headers = idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {};
    return request("PUT", `/api/v1/records/${encodeURIComponent(recordId)}`, {
      body: payload,
      headers,
    });
  },

  deleteRecord(recordId, payload, { idempotencyKey } = {}) {
    const headers = idempotencyKey ? { "Idempotency-Key": idempotencyKey } : {};
    return request("DELETE", `/api/v1/records/${encodeURIComponent(recordId)}`, {
      body: payload,
      headers,
    });
  },

  // Synchronization Protocol
  syncPush(payload) {
    return request("POST", "/api/v1/sync/push", { body: payload });
  },

  syncPull({ clientId, cursor, limit } = {}) {
    return request("GET", "/api/v1/sync/pull", {
      params: { client_id: clientId, cursor, limit },
    });
  },

  syncAck(payload) {
    return request("POST", "/api/v1/sync/ack", { body: payload });
  },

  // Conflicts
  listConflicts({ status, recordId, clientId, conflictType, createdFrom, createdTo, limit = 25, offset = 0 } = {}) {
    return request("GET", "/api/v1/conflicts", {
      params: {
        status,
        record_id: recordId,
        client_id: clientId,
        conflict_type: conflictType,
        created_from: createdFrom,
        created_to: createdTo,
        limit,
        offset,
      },
    });
  },

  resolveConflict(conflictId, payload) {
    return request("POST", `/api/v1/conflicts/${encodeURIComponent(conflictId)}/resolve`, {
      body: payload,
    });
  },

  // Audit
  listAudit({ recordId, clientId, eventType, outcome, conflictId, createdFrom, createdTo, limit = 25, offset = 0 } = {}) {
    return request("GET", "/api/v1/audit", {
      params: {
        record_id: recordId,
        client_id: clientId,
        event_type: eventType,
        outcome,
        conflict_id: conflictId,
        created_from: createdFrom,
        created_to: createdTo,
        limit,
        offset,
      },
    });
  },
};
