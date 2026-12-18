// History queries and columnar-payload helpers.
// Rules: missing buckets stay `null` (never interpolated) and a gap in collection is not
// interpreted as the host being offline.

import { fetchHostMetrics } from "./api.js";
import { isNum } from "./format.js";

// Resolution follows agent retention: 1m (24 h), 1h (30 d), 1d (long-term). `raw` is the in-memory ring.
export const RANGES = [
  { key: "30m", label: "30 分钟", sec: 1800, res: "raw" },
  { key: "24h", label: "24 小时", sec: 86400, res: "1m" },
  { key: "7d", label: "7 天", sec: 7 * 86400, res: "1h" },
  { key: "30d", label: "30 天", sec: 30 * 86400, res: "1h" },
  { key: "1y", label: "1 年", sec: 365 * 86400, res: "1d" },
];

export function rangeOf(key) {
  return RANGES.find((r) => r.key === key) || RANGES[1];
}

export async function queryHistory(node, metrics, range, aggs = "avg,max,min,sum", nowSec = Math.floor(Date.now() / 1000)) {
  return fetchHostMetrics(node, {
    metrics,
    start: nowSec - range.sec,
    end: nowSec,
    resolution: range.res,
    aggs,
  });
}

function labelOf(series, key) {
  const values = Object.values(series.labels || {});
  if (values.length) return values.join(" / ");
  return key.split("|")[0];
}

// Representative history metrics for host-detail tabs. Used only to decide whether a tab
// still has historical curves when the latest /current sample is missing.
export const TAB_HISTORY_SPECS = {
  compute: {
    agg: "avg",
    metrics: ["cpu.total_pct", "cpu.softirq_pct", "cpu.steal_pct", "mem.used_pct", "gpu.util_pct", "gpu.vram_used_bytes", "temp.cpu_c", "temp.gpu_c"],
  },
  storage: {
    agg: "avg",
    metrics: ["zfs.pool_used_pct", "fs.used_pct", "disk.dev_read_bps", "disk.dev_write_bps", "disk.dev_read_await_ms", "disk.dev_write_await_ms"],
  },
  network: {
    agg: "avg",
    metrics: ["net.total_rx_bps", "net.total_tx_bps", "net.public_rx_bps", "net.public_tx_bps", "net.iface_rx_bps", "net.iface_tx_bps", "wan.rtt_ms", "wan.loss_pct"],
  },
  services: {
    agg: "sum",
    metrics: ["service.up_sec", "service.down_sec", "service.restarts"],
  },
  roles: {
    agg: "avg",
    metrics: ["hysteria2.rx_bps", "hysteria2.tx_bps", "battery.pct", "battery.power_w"],
  },
};

export const TAB_HISTORY_METRICS = [...new Set(
  Object.values(TAB_HISTORY_SPECS).flatMap((spec) => spec.metrics),
)];

export function historyTabsFromPayload(payload) {
  const out = {};
  for (const [key, spec] of Object.entries(TAB_HISTORY_SPECS)) {
    out[key] = spec.metrics.some((metric) => hasAnyValue(pickSeries(payload, metric, spec.agg)));
  }
  return out;
}

/** Extract series of one metric name from a columnar payload. */
export function pickSeries(payload, metric, agg = "avg") {
  const out = [];
  if (!payload || !payload.series) return out;
  for (const [key, s] of Object.entries(payload.series)) {
    if (s.metric !== metric && key.split("|")[0] !== metric) continue;
    const values = s[agg] || s.val || s.avg || s.max || s.sum || s.min || [];
    const band = agg === "avg" && s.max ? s.max : null;
    out.push({ key, label: labelOf(s, key), unit: s.unit || "", values, band, labels: s.labels || {} });
  }
  return out.sort((a, b) => a.label.localeCompare(b.label));
}

export function seriesFor(payload, metric, label, agg = "avg") {
  const found = pickSeries(payload, metric, agg);
  return found.map((s) => ({ ...s, label: label || s.label }));
}

/** Nominal bucket width in seconds (server step, else the median positive delta). */
export function stepOf(payload) {
  if (payload && isNum(payload.step_sec)) return payload.step_sec;
  const ts = (payload && payload.timestamps) || [];
  const deltas = [];
  for (let i = 1; i < ts.length; i += 1) if (ts[i] > ts[i - 1]) deltas.push(ts[i] - ts[i - 1]);
  if (!deltas.length) return null;
  deltas.sort((a, b) => a - b);
  return deltas[Math.floor(deltas.length / 2)];
}

export function hasAnyValue(series) {
  return series.some((s) => s.values.some((v) => isNum(v)));
}

function sumPayload(payload, metric) {
  let total = 0;
  let lastTs = null;
  let any = false;
  const ts = (payload && payload.timestamps) || [];
  for (const s of pickSeries(payload, metric, "sum")) {
    s.values.forEach((v, i) => {
      if (isNum(v)) {
        total += v;
        any = true;
        if (lastTs === null || ts[i] > lastTs) lastTs = ts[i];
      }
    });
  }
  return { total, any, lastTs };
}

/**
 * Month-to-date public traffic for one host, stitched from non-overlapping tiers:
 *   1d (days older than the 1h retention) + 1h (completed hours) + 1m (hours not rolled up yet).
 * Counter sums are exact byte deltas recorded by the agent (net.public_{rx,tx}_bytes).
 */
export async function monthPublicTraffic(node, nowMs = Date.now()) {
  const now = Math.floor(nowMs / 1000);
  const d = new Date(nowMs);
  const monthStart = Math.floor(new Date(d.getFullYear(), d.getMonth(), 1).getTime() / 1000);
  const HOUR = 3600;
  const DAY = 86400;
  const metrics = ["net.public_rx_bytes", "net.public_tx_bytes"];
  const horizon1h = Math.floor((now - 30 * DAY) / HOUR) * HOUR + HOUR;

  let rx = 0;
  let tx = 0;
  let any = false;
  let from1h = monthStart;

  if (monthStart < horizon1h) {
    const dayFrom = Math.ceil(monthStart / DAY) * DAY;
    const dayTo = Math.ceil(horizon1h / DAY) * DAY;
    if (dayTo > dayFrom) {
      const p = await fetchHostMetrics(node, { metrics, start: dayFrom, end: dayTo - 1, resolution: "1d", aggs: "sum" });
      const a = sumPayload(p, metrics[0]);
      const b = sumPayload(p, metrics[1]);
      rx += a.total; tx += b.total; any = any || a.any || b.any;
    }
    from1h = dayTo;
  }

  const hourly = await fetchHostMetrics(node, { metrics, start: from1h, end: now, resolution: "1h", aggs: "sum" });
  const ha = sumPayload(hourly, metrics[0]);
  const hb = sumPayload(hourly, metrics[1]);
  rx += ha.total; tx += hb.total; any = any || ha.any || hb.any;

  const lastHour = Math.max(ha.lastTs ?? 0, hb.lastTs ?? 0);
  const tailFrom = lastHour ? lastHour + HOUR : Math.max(from1h, now - DAY);
  if (tailFrom < now) {
    const minute = await fetchHostMetrics(node, { metrics, start: tailFrom, end: now, resolution: "1m", aggs: "sum" });
    const ma = sumPayload(minute, metrics[0]);
    const mb = sumPayload(minute, metrics[1]);
    rx += ma.total; tx += mb.total; any = any || ma.any || mb.any;
  }
  return { rxBytes: any ? rx : null, txBytes: any ? tx : null, since: monthStart, until: now };
}
