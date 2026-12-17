// Pure formatting helpers. A missing value always formats to NA ("—"); the *reason*
// it is missing is decided separately (see gaps.js and ui/components.js `missing`).

export const NA = "—";

export const isNum = (v) => typeof v === "number" && Number.isFinite(v);

export function fmtNum(v, digits = 1) {
  if (!isNum(v)) return NA;
  return Math.abs(v) >= 1000 ? Math.round(v).toLocaleString("en-US") : v.toFixed(digits).replace(/\.0+$/, "");
}

export function fmtInt(v) {
  return isNum(v) ? Math.round(v).toLocaleString("en-US") : NA;
}

export function fmtPct(v, digits = 1) {
  return isNum(v) ? `${v.toFixed(digits)}%` : NA;
}

export function fmtTemp(v) {
  return isNum(v) ? `${v.toFixed(v >= 100 ? 0 : 1)} °C` : NA;
}

export function fmtMs(v) {
  return isNum(v) ? `${v >= 100 ? v.toFixed(0) : v.toFixed(2)} ms` : NA;
}

export function fmtWatts(v) {
  return isNum(v) ? `${v.toFixed(1)} W` : NA;
}

export function fmtHours(v) {
  if (!isNum(v)) return NA;
  if (v >= 24 * 365) return `${(v / 24 / 365).toFixed(1)} 年 (${Math.round(v).toLocaleString("en-US")} h)`;
  if (v >= 48) return `${Math.floor(v / 24)} 天 (${Math.round(v).toLocaleString("en-US")} h)`;
  return `${Math.round(v)} h`;
}

const BYTE_UNITS = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];

export function fmtBytes(v, digits = 1) {
  if (!isNum(v)) return NA;
  let x = v;
  let i = 0;
  while (Math.abs(x) >= 1024 && i < BYTE_UNITS.length - 1) {
    x /= 1024;
    i += 1;
  }
  return `${x.toFixed(i === 0 ? 0 : digits)} ${BYTE_UNITS[i]}`;
}

export function fmtRate(bps) {
  return isNum(bps) ? `${fmtBytes(bps)}/s` : NA;
}

export function fmtBits(bytesPerSec) {
  if (!isNum(bytesPerSec)) return NA;
  let x = bytesPerSec * 8;
  const units = ["bps", "Kbps", "Mbps", "Gbps", "Tbps"];
  let i = 0;
  while (x >= 1000 && i < units.length - 1) {
    x /= 1000;
    i += 1;
  }
  return `${x.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function fmtMbps(mbps) {
  if (!isNum(mbps)) return NA;
  return mbps >= 1000 ? `${(mbps / 1000).toFixed(mbps % 1000 === 0 ? 0 : 1)} Gbps` : `${mbps} Mbps`;
}

export function fmtDuration(sec) {
  if (!isNum(sec) || sec < 0) return NA;
  const s = Math.floor(sec);
  const d = Math.floor(s / 86400);
  const hr = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d} 天 ${hr} 小时`;
  if (hr > 0) return `${hr} 小时 ${m} 分`;
  return `${m} 分钟`;
}

/** Accepts unix seconds, a Date, or an ISO string. Returns epoch milliseconds or null. */
export function toMs(t) {
  if (t === null || t === undefined || t === "") return null;
  if (t instanceof Date) return t.getTime();
  if (typeof t === "number") return t < 1e11 ? t * 1000 : t;
  const parsed = Date.parse(t);
  return Number.isNaN(parsed) ? null : parsed;
}

export function fmtDateTime(t) {
  const ms = toMs(t);
  if (ms === null) return NA;
  return new Date(ms).toLocaleString("zh-CN", { hour12: false });
}

export function fmtClock(t) {
  const ms = toMs(t);
  if (ms === null) return NA;
  return new Date(ms).toLocaleTimeString("zh-CN", { hour12: false });
}

export function fmtAgo(t, nowMs = Date.now()) {
  const ms = toMs(t);
  if (ms === null) return NA;
  const sec = Math.max(0, Math.round((nowMs - ms) / 1000));
  if (sec < 5) return "刚刚";
  if (sec < 60) return `${sec} 秒前`;
  if (sec < 3600) return `${Math.floor(sec / 60)} 分钟前`;
  if (sec < 86400) return `${Math.floor(sec / 3600)} 小时前`;
  return `${Math.floor(sec / 86400)} 天前`;
}

export function fmtShortHash(hash, n = 12) {
  if (!hash) return NA;
  return hash.length > n ? `${hash.slice(0, n)}…` : hash;
}

export function clamp(v, lo, hi) {
  return Math.min(hi, Math.max(lo, v));
}
