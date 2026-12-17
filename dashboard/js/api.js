// Generic decentralized direct-connect API client for Host Agent.

export const REQUEST_TIMEOUT_MS = 6000;

let mutationHeaderName = "X-Host-Agent-Request";

export function setMutationHeader(name) {
  if (name && typeof name === "string") {
    mutationHeaderName = name;
  }
}

const activeControllers = new Set();

export function abortAllInflight() {
  for (const ctrl of activeControllers) {
    try {
      ctrl.abort();
    } catch (_) {}
  }
  activeControllers.clear();
}

export async function fetchWithTimeout(url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const controller = new AbortController();
  activeControllers.add(controller);
  const timer = setTimeout(() => controller.abort(), timeoutMs);
  try {
    return await fetch(url, { ...options, signal: controller.signal });
  } finally {
    clearTimeout(timer);
    activeControllers.delete(controller);
  }
}

export async function fetchJson(url, options = {}, timeoutMs = REQUEST_TIMEOUT_MS) {
  const started = performance.now();
  const resp = await fetchWithTimeout(url, { cache: "no-store", ...options }, timeoutMs);
  const latencyMs = Math.round(performance.now() - started);
  let body = null;
  try {
    body = await resp.json();
  } catch (_) {}
  if (!resp.ok) {
    const detail = (body && body.detail) ? `${resp.status}: ${body.detail}` : `HTTP ${resp.status}`;
    const err = new Error(detail);
    err.status = resp.status;
    err.latencyMs = latencyMs;
    throw err;
  }
  return { data: body, latencyMs };
}

export async function loadDashboardConfig() {
  try {
    const { data } = await fetchJson("./dashboard-config.json");
    if (data && data.mutationHeader) {
      setMutationHeader(data.mutationHeader);
    }
    return data || {};
  } catch (_) {
    return {};
  }
}

export async function loadNodes() {
  const { data } = await fetchJson("./nodes.json");
  return Array.isArray(data.nodes) ? data.nodes : [];
}

export async function fetchHostSummary(node) {
  try {
    const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/summary`);
    return { node, ok: true, latencyMs, summary: data };
  } catch (err) {
    return {
      node,
      ok: false,
      latencyMs: err.latencyMs ?? 0,
      error: err.name === "AbortError" ? "请求超时或已暂停" : (err.message || "连接失败"),
      summary: null,
    };
  }
}

export async function fetchHostCurrent(node) {
  const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/current`);
  return { data, latencyMs };
}

export async function fetchHostMetrics(node, { metrics, start, end, resolution = "auto", aggs = "avg,max" }) {
  const params = new URLSearchParams({
    metrics: Array.isArray(metrics) ? metrics.join(",") : String(metrics),
    resolution,
    aggs,
  });
  if (start !== undefined && start !== null) params.set("start", String(Math.floor(start)));
  if (end !== undefined && end !== null) params.set("end", String(Math.floor(end)));
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/metrics?${params.toString()}`, {}, 10000);
  return data;
}

export async function fetchHostSeries(node) {
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/series`);
  return data;
}

export async function fetchHostInventory(node, { history = true } = {}) {
  const q = history ? "?history=1" : "";
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/inventory${q}`, {}, 8000);
  return data;
}

export async function fetchHostServices(node, { includeResources = false } = {}) {
  const q = includeResources ? "?include_resources=1" : "";
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/services${q}`, {}, 8000);
  return data;
}

export async function fetchHostEvents(node, { category = "", severity = "", limit = 100 } = {}) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (category) params.set("category", category);
  if (severity) params.set("severity", severity);
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/events?${params.toString()}`);
  return data;
}

export async function fetchHostDcgQueue(node) {
  try {
    const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/dcg/queue`);
    return {
      node,
      ok: true,
      latencyMs,
      dcgEnabled: Boolean(data.dcg_enabled),
      pending: (data.pending || []).map((i) => ({ ...i, hostname: node.hostname, baseUrl: node.baseUrl })),
      active: (data.active || []).map((i) => ({ ...i, hostname: node.hostname, baseUrl: node.baseUrl })),
    };
  } catch (err) {
    return {
      node,
      ok: false,
      latencyMs: err.latencyMs ?? 0,
      error: err.name === "AbortError" ? "请求超时" : (err.message || "连接失败"),
      pending: [],
      active: [],
    };
  }
}

export async function postDcgMutation(baseUrl, path) {
  const { data } = await fetchJson(`${baseUrl}${path}`, {
    method: "POST",
    headers: {
      "Content-Type": "application/json",
      [mutationHeaderName]: "1",
    },
    body: "{}",
  });
  return data;
}
