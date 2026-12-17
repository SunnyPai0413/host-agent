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
  if (m.deployStatus === "error") issues.push({ level: "crit", key: "deploy", text: "部署状态异常", tab: "services" });
  else if (m.deployStatus === "warn") issues.push({ level: "warn", key: "deploy", text: "部署需关注（已回滚或被阻止）", tab: "services" });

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
