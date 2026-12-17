// Browser-side host reachability observations. The dashboard is a direct client: it records what
// this browser actually observed while open. Unobserved periods stay unknown (never inferred offline).

const KEY = "host-agent-dashboard:observations:v1";
const MAX_PER_HOST = 3000;
const MAX_AGE_SEC = 120 * 86400;

function load() {
  try {
    const raw = JSON.parse(localStorage.getItem(KEY) || "{}");
    if (raw && typeof raw === "object" && raw.hosts && typeof raw.hosts === "object") return raw;
  } catch (_) { /* storage unavailable */ }
  return { hosts: {} };
}

function save(data) {
  try { localStorage.setItem(KEY, JSON.stringify(data)); } catch (_) { /* storage unavailable */ }
}

export function recordObservations(entries) {
  if (!Array.isArray(entries) || !entries.length) return;
  const data = load();
  const cutoff = Math.floor(Date.now() / 1000) - MAX_AGE_SEC;
  for (const item of entries) {
    if (!item || !item.hostname) continue;
    const sec = Math.floor((item.ts || Date.now()) / 1000);
    let list = data.hosts[item.hostname];
    if (!Array.isArray(list)) list = [];
    const last = list[list.length - 1];
    if (last && last[0] === sec) last[1] = item.ok ? 1 : 0;
    else list.push([sec, item.ok ? 1 : 0]);
    if (list.length > MAX_PER_HOST) list = list.slice(list.length - MAX_PER_HOST);
    while (list.length && list[0][0] < cutoff) list.shift();
    data.hosts[item.hostname] = list;
  }
  save(data);
}

export function getObservations(hostname) {
  const data = load();
  const list = Array.isArray(data.hosts[hostname]) ? data.hosts[hostname] : [];
  return list
    .filter((item) => Array.isArray(item) && item.length >= 2)
    .map(([ts, ok]) => ({ ts, ok: ok === 1 }));
}
