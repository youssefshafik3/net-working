/**
 * client/js/api.js -- REST API client wrappers.
 *
 * All endpoints match the server contract in server/routes_http.py and
 * server/metrics.py. Errors throw ApiError with { status, code, message }.
 */

export class ApiError extends Error {
  constructor(status, code, message) {
    super(message || code || `HTTP ${status}`);
    this.name = "ApiError";
    this.status = status;
    this.code = code || "internal_error";
  }
}

async function requestJson(path, { method = "GET", token = null, body = null } = {}) {
  const headers = {};
  if (token) {
    headers.Authorization = `Bearer ${token}`;
  }
  if (body !== null) {
    headers["Content-Type"] = "application/json";
  }

  let res;
  try {
    res = await fetch(path, {
      method,
      headers,
      body: body !== null ? JSON.stringify(body) : undefined,
      cache: "no-store",
    });
  } catch (err) {
    throw new ApiError(0, "network_error", "Cannot reach the server");
  }

  let data = null;
  try {
    data = await res.json();
  } catch {
    data = null;
  }

  if (!res.ok) {
    const code = data?.error?.code || (res.status === 401 ? "unauthenticated" : "internal_error");
    const message = data?.error?.message || `Request failed (HTTP ${res.status})`;
    throw new ApiError(res.status, code, message);
  }

  return data;
}

export function register(username, password) {
  return requestJson("/api/register", {
    method: "POST",
    body: { username, password },
  });
}

export function login(username, password) {
  return requestJson("/api/login", {
    method: "POST",
    body: { username, password },
  });
}

export function listUsers(token) {
  return requestJson("/api/users", { token });
}

export function listGroups(token) {
  return requestJson("/api/groups", { token });
}

export function createGroup(token, name, memberIds) {
  return requestJson("/api/groups", {
    method: "POST",
    token,
    body: { name, member_ids: memberIds },
  });
}

export function fetchStats() {
  return requestJson("/api/stats");
}
