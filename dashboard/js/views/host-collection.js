// Shared host collection used by 全局概览 and 全部主机: search, grouping, card/list views,
// collapsible groups, abnormal-first ordering and in-place (keyed) updates so auto refresh never
// resets focus, scroll position or the search box.

import { h, reconcile } from "../core/dom.js";
import {
  fmtAgo, fmtDateTime, fmtPct, fmtRate, fmtTemp, isNum, NA,
} from "../core/format.js";
import { pickSeries, stepOf } from "../core/history.js";
import { isCollapsed, prefs, setPref, state, toggleCollapsed } from "../core/store.js";
import { LEVEL_RANK, levelHigh, THRESHOLDS } from "../core/status.js";
import {
  chip, emptyBlock, icon, LEVEL_LABEL, missing, pill, progress, roleChip, segmented,
} from "../ui/components.js";
import { sparkline } from "../ui/charts.js";

const UNZONED = "未分区";
const NO_ROLE = "通用 (common)";

export function groupName(m, groupBy) {
  if (groupBy === "role") return m.roles.length ? m.roles.join(" + ") : NO_ROLE;
  return m.zone || UNZONED;
}

function severity(m) {
  return m.state === "unreachable" ? 4 : (LEVEL_RANK[m.level] ?? 0);
}

export function sortModels(models, mode) {
  const list = [...models];
  list.sort((a, b) => {
    if (mode === "severity") {
      const d = severity(b) - severity(a);
      if (d) return d;
    }
    return a.name.localeCompare(b.name);
  });
  return list;
}

function matches(m, q) {
  if (!q) return true;
  const hay = [m.name, m.domain, m.zone, m.hostClass, m.kernel, ...m.roles].filter(Boolean).join(" ").toLowerCase();
  return q.toLowerCase().split(/\s+/).every((part) => hay.includes(part));
}

function levelOfValue(v, thr) {
  const l = levelHigh(v, thr);
  return l === "warn" || l === "crit" ? l : "";
}

function sparkSeries(name) {
  const entry = state.sparks.get(name);
  if (!entry || !entry.payload || entry.rangeKey !== prefs.range) return null;
  const p = entry.payload;
  const cpu = pickSeries(p, "cpu.total_pct", "avg")[0];
  const rx = pickSeries(p, "net.total_rx_bps", "avg")[0];
  const tx = pickSeries(p, "net.total_tx_bps", "avg")[0];
  let net = null;
  if (rx || tx) {
    const n = (p.timestamps || []).length;
    net = Array.from({ length: n }, (_, i) => {
      const a = rx ? rx.values[i] : null;
      const b = tx ? tx.values[i] : null;
      return isNum(a) || isNum(b) ? (a || 0) + (b || 0) : null;
    });
  }
  return { timestamps: p.timestamps || [], stepSec: stepOf(p), cpu: cpu ? cpu.values : null, net };
}

function trend(label, name, key, opts) {
  const sp = sparkSeries(name);
  const box = h("div", { class: "hc-spark" });
  const body = h("div");
  box.append(h("span", { class: "hc-spark-label" }, label), body);
  if (!sp || !sp[key]) {
    body.append(h("div", { class: "spark-empty" }, sp ? "未采集" : "加载中…"));
  } else {
    sparkline(body, {
      timestamps: sp.timestamps, stepSec: sp.stepSec, height: 30,
      series: [{ values: sp[key], color: opts.color }], emptyText: "该范围无数据",
    });
  }
  return box;
}

function placeText(m) {
  if (m.zone) return m.zone;
  return missing({ kind: "not_collected", gap: "host.location", note: "未配置位置" });
}

function netCell(m) {
  const pub = isNum(m.pubRxBps) || isNum(m.pubTxBps);
  const rx = pub ? m.pubRxBps : m.rxBps;
  const tx = pub ? m.pubTxBps : m.txBps;
  if (!isNum(rx) && !isNum(tx)) return { node: missing({ kind: "unavailable", note: false }), scope: null };
  return {
    node: h("span", { class: "num" }, `↓ ${fmtRate(rx)}  ↑ ${fmtRate(tx)}`),
    scope: pub ? "公网" : "总计",
  };
}

function osCell(m) {
  if (m.kernel) return `Linux ${m.kernel}`;
  return missing({ kind: "not_collected", gap: "host.os_version", note: false });
}

function statusPill(m) {
  if (m.state === "pending") return pill("", "等待中");
  if (m.state === "unreachable") return pill("crit", "不可达", "circle-x");
  if (m.level === "crit") return pill("crit", "异常", "triangle-alert");
  if (m.level === "warn") return pill("warn", "需关注", "triangle-alert");
  return h("span", { class: "hc-ok" }, h("span", { class: "dot ok" }), "在线");
}

function metric(label, valueNode, { level, bar, sub } = {}) {
  const cell = h("div", { class: `hc-metric ${level || ""}` }, h("span", { class: "hc-label" }, label), h("span", { class: "hc-value num" }, valueNode));
  if (isNum(bar)) cell.append(progress(bar, level));
  if (sub) cell.append(h("span", { class: "hc-sub" }, sub));
  return cell;
}

function cardChildren(m) {
  const dim = m.stale || m.state === "pending";
  const cpuLevel = levelOfValue(m.cpuPct, THRESHOLDS.cpu);
  const memLevel = levelOfValue(m.memPct, THRESHOLDS.mem);
  const tempLevel = levelOfValue(m.tempC, THRESHOLDS.temp);
  const net = netCell(m);
  const failed = m.servicesFailed;

  const head = h(
    "div", { class: "hc-head" },
    h("div", { class: "hc-title" }, h("span", { class: "hc-name" }, m.name), statusPill(m)),
    h("div", { class: "hc-zone" }, icon("map-pin", 13), placeText(m)),
  );
  const roles = h("div", { class: "hc-roles" }, m.roles.length ? m.roles.map(roleChip) : chip("common"), m.hostClass ? chip(m.hostClass) : null);

  const issues = m.issues.length
    ? h("div", { class: "hc-issues" }, m.issues.slice(0, 3).map((i) => h("span", { class: `hc-issue ${i.level}` }, i.text)),
      m.issues.length > 3 ? h("span", { class: "hc-issue" }, `+${m.issues.length - 3}`) : null)
    : null;

  const grid = h(
    "div", { class: `hc-metrics ${dim ? "is-dim" : ""}` },
    metric("CPU", isNum(m.cpuPct) ? fmtPct(m.cpuPct) : missing({ note: false }), { level: cpuLevel, bar: m.cpuPct }),
    metric("内存", isNum(m.memPct) ? fmtPct(m.memPct) : missing({ note: false }), { level: memLevel, bar: m.memPct }),
    metric("网络", net.node, { sub: net.scope }),
    metric("温度", isNum(m.tempC) ? fmtTemp(m.tempC) : missing({ note: false }), { level: tempLevel }),
    metric("异常服务", isNum(failed) ? String(failed) : missing({ note: false }), { level: failed > 0 ? "crit" : "" }),
    metric("系统", h("span", { class: "hc-os" }, osCell(m))),
  );

  const trends = h(
    "div", { class: "hc-trends" },
    trend("CPU", m.name, "cpu", { color: "var(--chart-1)" }),
    trend("网络", m.name, "net", { color: "var(--chart-2)" }),
  );

  const foot = h(
    "div", { class: "hc-foot" },
    h("span", { title: m.collectedAt ? fmtDateTime(m.collectedAt) : "" }, icon("clock", 12), m.collectedAt ? `${m.stale ? "最后数据 " : ""}${fmtAgo(m.collectedAt)}` : "尚无数据"),
    m.stale ? h("span", { class: "na-note stale" }, "数据过期") : null,
    isNum(m.latencyMs) && m.state === "online" ? h("span", { class: "num" }, `${m.latencyMs} ms`) : null,
  );
  return [head, roles, issues, grid, trends, foot];
}

function createCard(m, onOpen) {
  const el = h("article", { class: "host-card glass", tabindex: "0", role: "link", dataset: { host: m.name } });
  el.addEventListener("click", () => onOpen(el.dataset.host));
  el.addEventListener("keydown", (ev) => {
    if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); onOpen(el.dataset.host); }
  });
  return el;
}

function updateCard(el, m) {
  el.className = `host-card glass lv-${m.state === "unreachable" ? "crit" : m.level} ${m.stale ? "is-stale" : ""}`;
  el.setAttribute("aria-label", `${m.name}，${m.state === "unreachable" ? "不可达" : LEVEL_LABEL[m.level] || ""}`);
  el.replaceChildren(...cardChildren(m).filter(Boolean));
}

function createRow(m, onOpen) {
  const tr = h("tr", { class: "clickable", tabindex: "0", dataset: { host: m.name } });
  tr.addEventListener("click", () => onOpen(tr.dataset.host));
  tr.addEventListener("keydown", (ev) => { if (ev.key === "Enter") onOpen(tr.dataset.host); });
  return tr;
}

function updateRow(tr, m) {
  tr.className = `clickable ${m.state === "unreachable" || m.level === "crit" ? "row-crit" : m.level === "warn" ? "row-warn" : ""} ${m.stale ? "is-stale" : ""}`;
  const net = netCell(m);
  const sp = sparkSeries(m.name);
  const trendCell = h("td", { class: "list-trend" });
  if (sp && sp.cpu) sparkline(trendCell, { timestamps: sp.timestamps, stepSec: sp.stepSec, height: 24, series: [{ values: sp.cpu, color: "var(--chart-1)" }] });
  else trendCell.append(h("span", { class: "muted" }, sp ? NA : "…"));
  const val = (v, fmt, thr) => (isNum(v) ? h("span", { class: `num ${thr ? levelOfValue(v, thr) : ""}` }, fmt(v)) : missing({ note: false }));
  tr.replaceChildren(
    h("td", null, statusPill(m)),
    h("td", null, h("strong", null, m.name), m.domain ? h("div", { class: "muted mono small" }, m.domain) : null),
    h("td", null, placeText(m)),
    h("td", null, h("div", { class: "hc-roles" }, m.roles.length ? m.roles.map(roleChip) : chip("common"))),
    h("td", { class: "r" }, val(m.cpuPct, fmtPct, THRESHOLDS.cpu)),
    h("td", { class: "r" }, val(m.memPct, fmtPct, THRESHOLDS.mem)),
    h("td", { class: "r" }, net.node, net.scope ? h("span", { class: "muted small" }, ` ${net.scope}`) : null),
    h("td", { class: "r" }, val(m.tempC, fmtTemp, THRESHOLDS.temp)),
    h("td", { class: "r" }, isNum(m.servicesFailed) ? h("span", { class: `num ${m.servicesFailed > 0 ? "crit" : ""}` }, String(m.servicesFailed)) : missing({ note: false })),
    h("td", null, osCell(m)),
    h("td", { class: "muted" }, m.collectedAt ? fmtAgo(m.collectedAt) : NA),
    trendCell,
  );
}

const LIST_HEAD = ["状态", "主机", "位置", "角色", "CPU", "内存", "网络", "温度", "异常服务", "系统", "更新", "CPU 趋势"];

export function mountHostCollection(root, { getModels, onOpen, withFilters = false }) {
  let query = "";
  const groupsCache = new Map();

  const search = h("input", { class: "input", type: "search", placeholder: "搜索主机、位置、角色…", "aria-label": "搜索主机" });
  search.addEventListener("input", () => { query = search.value.trim(); update(); });

  const bar = h("div", { class: "toolbar" });
  const barLeft = h("div", { class: "toolbar-group" });
  const barRight = h("div", { class: "toolbar-group" });
  bar.append(barLeft, barRight);
  const content = h("div", { class: "collection" });
  root.append(bar, content);

  function renderToolbar() {
    barLeft.replaceChildren(h("label", { class: "search" }, icon("search"), search));
    if (withFilters) {
      barLeft.append(segmented(
        [
          { value: "all", label: "全部" }, { value: "abnormal", label: "异常" },
          { value: "offline", label: "不可达" }, { value: "online", label: "在线" },
        ],
        prefs.hostFilter, (v) => { setPref("hostFilter", v); renderToolbar(); update(); }, { label: "状态筛选" },
      ));
    }
    barRight.replaceChildren(
      withFilters ? segmented(
        [{ value: "severity", label: "异常优先" }, { value: "name", label: "名称" }],
        prefs.hostSort, (v) => { setPref("hostSort", v); renderToolbar(); update(); }, { label: "排序" },
      ) : null,
      segmented(
        [{ value: "zone", label: "可用区", icon: "map-pin" }, { value: "role", label: "角色", icon: "layers" }],
        prefs.groupBy, (v) => { setPref("groupBy", v); renderToolbar(); update(); }, { label: "分组方式" },
      ),
      segmented(
        [{ value: "cards", icon: "layout-grid", title: "卡片视图" }, { value: "list", icon: "list", title: "紧凑列表" }],
        prefs.view, (v) => { setPref("view", v); renderToolbar(); update(); }, { label: "视图" },
      ),
    );
  }

  function visibleModels() {
    let list = getModels().filter((m) => matches(m, query));
    if (withFilters) {
      if (prefs.hostFilter === "abnormal") list = list.filter((m) => m.state === "unreachable" || m.level === "warn" || m.level === "crit");
      else if (prefs.hostFilter === "offline") list = list.filter((m) => m.state === "unreachable");
      else if (prefs.hostFilter === "online") list = list.filter((m) => m.state === "online");
    }
    return sortModels(list, withFilters ? prefs.hostSort : "severity");
  }

  function update() {
    const models = visibleModels();
    const groupBy = prefs.groupBy;
    if (!models.length) {
      groupsCache.clear();
      content.replaceChildren(emptyBlock(getModels().length ? "没有匹配的主机" : "尚未配置任何节点（nodes.json 为空）"));
      return;
    }
    const buckets = new Map();
    for (const m of models) {
      const key = groupName(m, groupBy);
      if (!buckets.has(key)) buckets.set(key, []);
      buckets.get(key).push(m);
    }
    const groups = [...buckets.entries()].sort(([an, am], [bn, bm]) => {
      const ra = Math.max(...am.map(severity));
      const rb = Math.max(...bm.map(severity));
      if (ra !== rb) return rb - ra;
      if (an === UNZONED || an === NO_ROLE) return 1;
      if (bn === UNZONED || bn === NO_ROLE) return -1;
      return an.localeCompare(bn);
    });

    const view = prefs.view;
    const entries = groups.map(([name, list]) => [
      `${groupBy}:${name}`,
      () => createGroup(),
      (el) => updateGroup(el, name, list, groupBy, view),
    ]);
    // Groups of the other grouping/view are dropped by reconcile (keys differ).
    reconcile(content, entries, groupsCache);
  }

  function createGroup() {
    const head = h("button", { type: "button", class: "group-head" });
    const body = h("div", { class: "group-body" });
    const el = h("section", { class: "group" }, head, body);
    el._head = head;
    el._body = body;
    el._cards = new Map(); // per-group caches: a host may move between groups
    el._rows = new Map();
    return el;
  }

  function updateGroup(el, name, list, groupBy, view) {
    const collapsed = isCollapsed(groupBy, name);
    const bad = list.filter((m) => m.state === "unreachable" || m.level === "crit").length;
    const warn = list.filter((m) => m.state !== "unreachable" && m.level === "warn").length;
    el.classList.toggle("collapsed", collapsed);
    el._head.replaceChildren(
      icon("chevron-down"),
      h("span", { class: "group-name" }, groupBy === "zone" ? icon("map-pin", 14) : icon("layers", 14), name),
      h("span", { class: "chip" }, `${list.length} 台`),
      bad ? h("span", { class: "pill crit" }, `${bad} 异常`) : null,
      warn ? h("span", { class: "pill warn" }, `${warn} 关注`) : null,
    );
    el._head.onclick = () => { toggleCollapsed(groupBy, name); update(); };
    el._head.setAttribute("aria-expanded", collapsed ? "false" : "true");
    el._body.hidden = collapsed;
    if (collapsed) return;

    if (view === "cards") {
      if (el._body._mode !== "cards") { el._body.replaceChildren(); el._body._mode = "cards"; el._body.className = "group-body host-grid"; }
      reconcile(el._body, list.map((m) => [m.name, () => createCard(m, onOpen), (c) => updateCard(c, m)]), el._cards);
    } else {
      if (el._body._mode !== "list") {
        el._body.replaceChildren();
        el._body._mode = "list";
        el._body.className = "group-body table-wrap glass-inset";
        const table = h("table", { class: "table host-table" }, h("thead", null, h("tr", null, LIST_HEAD.map((t, i) => h("th", { class: i >= 4 && i <= 8 ? "r" : "" }, t)))), h("tbody"));
        el._body.append(table);
      }
      reconcile(el._body.querySelector("tbody"), list.map((m) => [m.name, () => createRow(m, onOpen), (tr) => updateRow(tr, m)]), el._rows);
    }
  }

  renderToolbar();
  update();
  return { update, destroy() { groupsCache.clear(); } };
}
