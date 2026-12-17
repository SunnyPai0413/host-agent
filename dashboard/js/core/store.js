// Application state, persisted user preferences and a minimal event bus.

const PREF_KEY = "host-agent-dashboard:prefs:v1";

const DEFAULT_PREFS = {
  theme: "system",       // system | dark | light
  groupBy: "zone",       // zone | role
  view: "cards",         // cards | list
  range: "24h",          // global history range (see history.js RANGES)
  autoRefresh: true,
  collapsed: {},         // groupBy -> { groupName: true }
  hostFilter: "all",     // all | abnormal | offline | online  (全部主机)
  hostSort: "severity",  // severity | name
  eventScope: "abnormal", // abnormal | all
};

function loadPrefs() {
  try {
    const raw = JSON.parse(localStorage.getItem(PREF_KEY) || "{}");
    return { ...DEFAULT_PREFS, ...(raw && typeof raw === "object" ? raw : {}) };
  } catch (_) {
    return { ...DEFAULT_PREFS };
  }
}

export const prefs = loadPrefs();

export function setPref(key, value) {
  prefs[key] = value;
  try { localStorage.setItem(PREF_KEY, JSON.stringify(prefs)); } catch (_) { /* storage unavailable */ }
  emit("prefs", key);
}

export function isCollapsed(groupBy, name) {
  return Boolean(prefs.collapsed[groupBy] && prefs.collapsed[groupBy][name]);
}

export function toggleCollapsed(groupBy, name) {
  const all = { ...prefs.collapsed };
  const cur = { ...(all[groupBy] || {}) };
  if (cur[name]) delete cur[name]; else cur[name] = true;
  all[groupBy] = cur;
  setPref("collapsed", all);
}

// ---------------------------------------------------------------------------
// Runtime state
// ---------------------------------------------------------------------------

export const state = {
  title: "Host Agent Dashboard",
  nodes: [],
  summaries: new Map(),     // hostname -> latest fetch result
  lastGood: new Map(),      // hostname -> last successful fetch result
  inventory: new Map(),     // hostname -> { hash, inv, capturedAt, history }
  current: new Map(),       // hostname -> { data, fetchedAt, latencyMs, error }
  services: new Map(),      // hostname -> services payload
  history: new Map(),       // cacheKey -> { payload, fetchedAt }
  sparks: new Map(),        // hostname -> { rangeKey, payload, fetchedAt }
  monthTraffic: null,       // { rxBytes, txBytes, since, until, hosts, fetchedAt }
  events: new Map(),        // hostname -> { events, ok, error, fetchedAt }
  dcg: { pending: [], active: [], fetchedAt: null },
  lastRefresh: null,
  refreshing: false,
};

const listeners = new Map();

export function on(event, fn) {
  if (!listeners.has(event)) listeners.set(event, new Set());
  listeners.get(event).add(fn);
  return () => listeners.get(event).delete(fn);
}

export function emit(event, payload) {
  const set = listeners.get(event);
  if (set) for (const fn of [...set]) fn(payload);
}
