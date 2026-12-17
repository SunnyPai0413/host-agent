// Direct-connect API client for Host Agent (read-only calls plus the DCG mutations).
// Only functions that return the raw API payload live here; shaping happens in adapt.js.

export const REQUEST_TIMEOUT_MS = 6000;

let mutationHeaderName = "X-Host-Agent-Request";

export function setMutationHeader(name) {
  if (name && typeof name === "string") mutationHeaderName = name;
}

const activeControllers = new Set();

export function abortAllInflight() {
  for (const ctrl of activeControllers) {
    try { ctrl.abort(); } catch (_) { /* ignore */ }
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
  try { body = await resp.json(); } catch (_) { /* non-JSON body */ }
  if (!resp.ok) {
    const detail = body && body.detail ? `${resp.status}: ${body.detail}` : `HTTP ${resp.status}`;
    const err = new Error(detail);
    err.status = resp.status;
    err.latencyMs = latencyMs;
    throw err;
  }
  return { data: body, latencyMs };
}

function describeError(err, timeoutText) {
  return err.name === "AbortError" ? timeoutText : (err.message || "连接失败");
}

export async function loadDashboardConfig() {
  try {
    const { data } = await fetchJson("./dashboard-config.json");
    if (data && data.mutationHeader) setMutationHeader(data.mutationHeader);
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
  const fetchedAt = Date.now();
  try {
    const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/summary`);
    return { node, ok: true, latencyMs, fetchedAt, summary: data };
  } catch (err) {
    return { node, ok: false, latencyMs: err.latencyMs ?? 0, fetchedAt, error: describeError(err, "请求超时或已暂停"), summary: null };
  }
}

export async function fetchHostCurrent(node) {
  const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/current`);
  return { data, latencyMs, fetchedAt: Date.now() };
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

export async function fetchHostInventory(node) {
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/inventory?history=1`, {}, 8000);
  return data;
}

export async function fetchHostServices(node, { includeResources = false } = {}) {
  const query = includeResources ? "?include_resources=1" : "";
  const { data } = await fetchJson(`${node.baseUrl}/api/v1/services${query}`, {}, 8000);
  return data;
}

export async function fetchHostEvents(node, { limit = 200, since } = {}) {
  const params = new URLSearchParams({ limit: String(limit) });
  if (since !== undefined) params.set("since", String(Math.floor(since)));
  try {
    const { data } = await fetchJson(`${node.baseUrl}/api/v1/events?${params.toString()}`);
    return { node, ok: true, events: (data.events || []).map((e) => ({ ...e, hostname: node.hostname })) };
  } catch (err) {
    return { node, ok: false, error: describeError(err, "请求超时"), events: [] };
  }
}

export async function fetchHostDcgQueue(node) {
  try {
    const { data, latencyMs } = await fetchJson(`${node.baseUrl}/api/v1/dcg/queue`);
    const tag = (i) => ({ ...i, hostname: node.hostname, baseUrl: node.baseUrl });
    return {
      node,
      ok: true,
      latencyMs,
      dcgEnabled: Boolean(data.dcg_enabled),
      pending: (data.pending || []).map(tag),
      active: (data.active || []).map(tag),
    };
  } catch (err) {
    return { node, ok: false, latencyMs: err.latencyMs ?? 0, error: describeError(err, "请求超时"), pending: [], active: [] };
  }
}

export async function postDcgMutation(baseUrl, path) {
  const { data } = await fetchJson(`${baseUrl}${path}`, {
    method: "POST",
    headers: { "Content-Type": "application/json", [mutationHeaderName]: "1" },
    body: "{}",
  });
  return data;
}
