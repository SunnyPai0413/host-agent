// Host health evaluation: thresholds live here so cards, lists and notifications agree.

import { isNum } from "./format.js";

// [warn, crit] for "higher is worse"; ssdLife is "lower is worse".
export const THRESHOLDS = {
  cpu: [85, 95],
  mem: [88, 95],
  temp: [75, 85],
  storage: [85, 95],
  ssdLife: [20, 10],
  hddTemp: [50, 60],
  ssdTemp: [70, 80],
};

export const LEVEL_RANK = { pending: 0, ok: 1, info: 1, warn: 2, crit: 3 };

// Shared deployment status text + severity mapping for overview, host detail and services panel.
export const DEPLOYMENT_STATUS_META = {
  rollback_failed: { key: "rollback_failed", status: "error", level: "crit", label: "回滚失败", pillLevel: "crit", icon: "triangle-alert" },
  deploying: { key: "deploying", status: "in_progress", level: "info", label: "部署中", pillLevel: "info", icon: "refresh-cw" },
  rolled_back: { key: "rolled_back", status: "warn", level: "warn", label: "已回滚", pillLevel: "warn", icon: "triangle-alert" },
  target_blocked: { key: "target_blocked", status: "warn", level: "warn", label: "当前目标被阻止", pillLevel: "warn", icon: "triangle-alert" },
  committed: { key: "committed", status: "ok", level: "ok", label: "部署成功", pillLevel: "ok", icon: "circle-check" },
  unknown: { key: "unknown", status: "unknown", level: "neutral", label: "状态未知", pillLevel: "", icon: null },
};

const LEGACY_DEPLOYMENT_META = {
  ok: { key: "legacy_ok", status: "ok", level: "ok", label: "部署成功", pillLevel: "ok", icon: "circle-check" },
  in_progress: DEPLOYMENT_STATUS_META.deploying,
  warn: { key: "legacy_warn", status: "warn", level: "warn", label: "部署需关注", pillLevel: "warn", icon: "triangle-alert" },
  error: { key: "legacy_error", status: "error", level: "crit", label: "部署异常", pillLevel: "crit", icon: "triangle-alert" },
  idle: { key: "legacy_idle", status: "idle", level: "neutral", label: "空闲", pillLevel: "", icon: null },
};

/** Resolve a deployment object (or status + reason) to the shared label/severity descriptor. */
export function deploymentStatusInfo(input, reasonMaybe = null) {
  let status = null;
  let reason = null;
  if (input && typeof input === "object") {
    status = typeof input.status === "string" ? input.status : null;
    reason = typeof input.status_reason === "string"
      ? input.status_reason
      : (typeof input.statusReason === "string" ? input.statusReason : null);
  } else {
    status = typeof input === "string" ? input : null;
    reason = typeof reasonMaybe === "string" ? reasonMaybe : null;
  }
  if (reason && DEPLOYMENT_STATUS_META[reason]) return DEPLOYMENT_STATUS_META[reason];
  if (status && LEGACY_DEPLOYMENT_META[status]) return LEGACY_DEPLOYMENT_META[status];
  return DEPLOYMENT_STATUS_META.unknown;
}

export function levelHigh(value, [warn, crit]) {
  if (!isNum(value)) return null;
  if (value >= crit) return "crit";
  if (value >= warn) return "warn";
  return "ok";
}

export function levelLow(value, [warn, crit]) {
  if (!isNum(value)) return null;
  if (value <= crit) return "crit";
  if (value <= warn) return "warn";
  return "ok";
}

export function worstLevel(levels) {
  let worst = "ok";
  for (const l of levels) {
    if (l && (LEVEL_RANK[l] || 0) > LEVEL_RANK[worst]) worst = l;
  }
  return worst;
}

/** Issues for a host model from adaptHostModel(); each issue links to a detail tab. */
export function evaluateHost(m) {
  const issues = [];
  if (m.state === "pending") return { issues, level: "pending" };
  if (m.state === "unreachable") {
    // Last-known values are stale; only the reachability issue is meaningful.
    issues.push({ level: "crit", key: "unreachable", text: `主机不可达：${m.error || "连接失败"}`, tab: "overview" });
    return { issues, level: "crit" };
  }
  if (isNum(m.servicesFailed) && m.servicesFailed > 0) {
    issues.push({ level: "crit", key: "services", text: `${m.servicesFailed} 个服务异常`, tab: "services" });
  }
  const deployInfo = deploymentStatusInfo({ status: m.deployStatus, status_reason: m.deployStatusReason });
  if (deployInfo.level === "crit" || deployInfo.level === "warn") {
    issues.push({ level: deployInfo.level, key: "deploy", text: deployInfo.label, tab: "services" });
  }

  const add = (key, value, thr, label, tab, fmt) => {
    const lvl = levelHigh(value, thr);
    if (lvl === "warn" || lvl === "crit") issues.push({ level: lvl, key, text: `${label} ${fmt(value)}`, tab });
  };
  add("cpu", m.cpuPct, THRESHOLDS.cpu, "CPU", "compute", (v) => `${v.toFixed(0)}%`);
  add("mem", m.memPct, THRESHOLDS.mem, "内存", "compute", (v) => `${v.toFixed(0)}%`);
  add("temp", m.tempC, THRESHOLDS.temp, "温度", "compute", (v) => `${v.toFixed(0)}°C`);
  add("storage", m.storagePct, THRESHOLDS.storage, "存储", "storage", (v) => `${v.toFixed(0)}%`);
  const life = levelLow(m.ssdLifePct, THRESHOLDS.ssdLife);
  if (life === "warn" || life === "crit") {
    issues.push({ level: life, key: "ssd", text: `SSD 剩余寿命 ${m.ssdLifePct.toFixed(0)}%`, tab: "storage" });
  }
  return { issues, level: worstLevel(issues.map((i) => i.level)) };
}
