// Application shell: theme, navigation, topbar controls, data scheduling and view switching.

import {
  abortAllInflight, fetchHostInventory, fetchHostSummary,
  loadDashboardConfig, loadNodes,
} from "./core/api.js";
import { adaptHostModel } from "./core/adapt.js";
import { aggregateGlobal } from "./core/aggregate.js";
import { h, replace } from "./core/dom.js";
import { fmtDateTime } from "./core/format.js";
import { RANGES, monthPublicTraffic, queryHistory, rangeOf } from "./core/history.js";
import { recordObservations } from "./core/observations.js";
import { on, prefs, setPref, state } from "./core/store.js";
import { navigate, parseRoute, hrefFor } from "./core/router.js";
import { icon, segmented, toast } from "./ui/components.js";
import { redrawCharts } from "./ui/charts.js";
import { mountOverview } from "./views/overview.js";
import { mountHosts } from "./views/hosts.js";
import { mountNotifications } from "./views/notifications.js";
import { mountDcgView } from "./views/dcg.js";
import { mountHostDetail, HOST_TAB_LABELS } from "./views/host/index.js";

const POLL_MS = 10000;
const THEME_ORDER = ["system", "dark", "light"];
const THEME_LABEL = { system: "跟随系统", dark: "深色", light: "浅色" };

const els = {
  brandMark: document.getElementById("brandMark"),
  brandTitle: document.getElementById("brandTitle"),
  nav: document.getElementById("nav"),
  sidebarFoot: document.getElementById("sidebarFoot"),
  pageTitle: document.getElementById("pageTitle"),
  pageCrumb: document.getElementById("pageCrumb"),
  topbarTools: document.getElementById("topbarTools"),
  view: document.getElementById("view"),
};

const media = window.matchMedia("(prefers-color-scheme: dark)");
const app = {
  activeView: null,
  currentRoute: parseRoute(),
  timerId: null,
  refreshing: false,
  dcgAvailable: false,
  elements: {},
};

function modelsOf() {
  return state.nodes.map((node) => {
    const name = node.hostname;
    return adaptHostModel(
      node,
      state.summaries.get(name),
      state.lastGood.get(name),
      state.inventory.get(name)?.inv,
    );
  });
}

function isDcgAvailable() {
  const models = modelsOf();
  return models.some((m) => m.dcgEnabled) || state.nodes.some((n) => n.dcgEnabled === true);
}

// ---------------------------------------------------------------------------
// Theme
// ---------------------------------------------------------------------------

function resolvedTheme() {
  if (prefs.theme === "dark" || prefs.theme === "light") return prefs.theme;
  return media.matches ? "dark" : "light";
}

function applyTheme() {
  document.documentElement.dataset.theme = resolvedTheme();
  updateThemeButton();
}

function updateThemeButton() {
  const btn = app.elements.themeBtn;
  if (!btn) return;
  const theme = prefs.theme || "system";
  const iconName = theme === "dark" ? "moon" : theme === "light" ? "sun" : "monitor";
  replace(btn, icon(iconName));
  btn.title = `主题：${THEME_LABEL[theme] || theme}（点击切换）`;
  btn.setAttribute("aria-label", `主题：${THEME_LABEL[theme] || theme}`);
}

function cycleTheme() {
  const idx = THEME_ORDER.indexOf(prefs.theme);
  const next = THEME_ORDER[(idx + 1) % THEME_ORDER.length];
  setPref("theme", next);
  applyTheme();
  redrawCharts();
}

media.addEventListener("change", () => {
  if (prefs.theme === "system") {
    applyTheme();
    redrawCharts();
  }
});

// ---------------------------------------------------------------------------
// Navigation / header
// ---------------------------------------------------------------------------

function badgeNode(count, level) {
  if (!count) return null;
  const text = count > 99 ? "99+" : String(count);
  return h("span", { class: `nav-badge ${level || ""}` }, text);
}

function navItem({ href, active, iconName, label, badge }) {
  const link = h("a", {
    class: `nav-item ${active ? "active" : ""}`,
    href,
    title: label,
    "aria-current": active ? "page" : null,
  }, icon(iconName), h("span", { class: "nav-label" }, label), badge);
  return link;
}

function updateNav() {
  const models = modelsOf();
  const agg = aggregateGlobal(models);
  app.dcgAvailable = agg.dcgAvailable || isDcgAvailable();

  if (app.currentRoute.page === "dcg" && !app.dcgAvailable && state.lastRefresh) {
    navigate({ page: "overview" });
    return;
  }

  const route = app.currentRoute;
  const alertCount = models.reduce((n, m) => n + (m.state === "unreachable" ? 1 : m.issues.length), 0);
  const hostTarget = route.page === "host"
    ? route.host
    : (state.selectedHost || state.nodes[0]?.hostname || null);
  const hostHref = hostTarget ? `#/host/${encodeURIComponent(hostTarget)}` : "#/hosts";
  const dcgPending = state.dcg.fetchedAt ? state.dcg.pending.length : agg.dcgPending;

  const items = [
    navItem({
      href: hrefFor({ page: "overview" }),
      active: route.page === "overview",
      iconName: "layout-dashboard",
      label: "全局概览",
    }),
    navItem({
      href: hrefFor({ page: "hosts" }),
      active: route.page === "hosts",
      iconName: "server",
      label: "全部主机",
    }),
    navItem({
      href: hostHref,
      active: route.page === "host",
      iconName: "monitor",
      label: "主机详情",
    }),
    navItem({
      href: hrefFor({ page: "notifications" }),
      active: route.page === "notifications",
      iconName: "bell",
      label: "异常通知中心",
      badge: badgeNode(alertCount, alertCount ? "crit" : ""),
    }),
  ];
  if (app.dcgAvailable) {
    items.push(navItem({
      href: hrefFor({ page: "dcg" }),
      active: route.page === "dcg",
      iconName: "shield-check",
      label: "DCG 审批",
      badge: badgeNode(dcgPending, dcgPending ? "warn" : ""),
    }));
  }
  replace(els.nav, ...items);
  if (els.sidebarFoot) {
    els.sidebarFoot.textContent = `${state.nodes.length} 台主机 · ${agg.onlineCount} 在线 · 多精度本地历史`;
  }
}

function updateHeader(route) {
  let title = "全局概览";
  let crumb = "所有主机 · 实时状态";
  if (route.page === "hosts") {
    title = "全部主机";
    crumb = "筛选 · 分组 · 排序";
  } else if (route.page === "host") {
    title = route.host;
    crumb = `全部主机 / ${route.host} / ${HOST_TAB_LABELS[route.tab] || HOST_TAB_LABELS.overview}`;
  } else if (route.page === "notifications") {
    title = "异常通知中心";
    crumb = "事件流与实时告警";
  } else if (route.page === "dcg") {
    title = "DCG 审批队列";
    crumb = "一次性授权管理";
  }
  els.pageTitle.textContent = title;
  els.pageCrumb.textContent = crumb;
  document.title = state.title && state.title !== "Host Agent Dashboard"
    ? `${title} · ${state.title}`
    : `${title} · Host Agent Dashboard`;
}

// ---------------------------------------------------------------------------
// Topbar
// ---------------------------------------------------------------------------

function updateAutoButton() {
  const btn = app.elements.autoBtn;
  if (!btn) return;
  btn.classList.toggle("is-on", Boolean(prefs.autoRefresh));
  btn.setAttribute("aria-pressed", prefs.autoRefresh ? "true" : "false");
  replace(btn, icon("refresh-cw"), h("span", null, "自动 10s"));
}

function updateMonitorButton() {
  const btn = app.elements.monitorBtn;
  if (!btn) return;
  const on = document.body.classList.contains("monitor-mode");
  replace(btn, icon(on ? "minimize" : "maximize"));
  btn.title = on ? "退出全屏监控模式" : "全屏监控模式";
  btn.setAttribute("aria-label", btn.title);
}

function toggleMonitorMode() {
  const on = !document.body.classList.contains("monitor-mode");
  document.body.classList.toggle("monitor-mode", on);
  updateMonitorButton();
  try {
    if (on && document.documentElement.requestFullscreen) {
      const p = document.documentElement.requestFullscreen();
      if (p && p.catch) p.catch(() => {});
    } else if (!on && document.fullscreenElement && document.exitFullscreen) {
      const p = document.exitFullscreen();
      if (p && p.catch) p.catch(() => {});
    }
  } catch (_) { /* Fullscreen API optional */ }
}

function renderRange() {
  const wrap = app.elements.rangeWrap;
  if (!wrap) return;
  replace(wrap, segmented(
    RANGES.map((r) => ({ value: r.key, label: r.key, title: r.label })),
    prefs.range,
    async (value) => {
      if (value === prefs.range) return;
      setPref("range", value);
      state.sparks.clear();
      renderRange();
      await refreshSparks();
      if (app.activeView?.update) await app.activeView.update();
    },
    { label: "历史时间范围" },
  ));
}

function buildTopbar() {
  const rangeWrap = h("div", { class: "hide-in-monitor" });
  const themeBtn = h("button", { type: "button", class: "btn btn-icon hide-in-monitor" });
  themeBtn.addEventListener("click", cycleTheme);
  const autoBtn = h("button", { type: "button", class: "btn btn-sm hide-in-monitor" });
  autoBtn.addEventListener("click", () => {
    setPref("autoRefresh", !prefs.autoRefresh);
    updateAutoButton();
    scheduleTimer();
  });
  const refreshBtn = h("button", { type: "button", class: "btn btn-icon", title: "立即刷新", "aria-label": "立即刷新" }, icon("refresh-cw"));
  refreshBtn.addEventListener("click", manualRefresh);
  const monitorBtn = h("button", { type: "button", class: "btn btn-icon", title: "全屏监控模式", "aria-label": "全屏监控模式" }, icon("maximize"));
  monitorBtn.addEventListener("click", toggleMonitorMode);
  const lastUpdated = h("span", { class: "updated" }, "尚未刷新");

  app.elements = { rangeWrap, themeBtn, autoBtn, refreshBtn, monitorBtn, lastUpdated };
  replace(els.topbarTools, rangeWrap, themeBtn, autoBtn, refreshBtn, monitorBtn, lastUpdated);
  renderRange();
  updateThemeButton();
  updateAutoButton();
  updateMonitorButton();
  updateLastUpdated();
}

function updateLastUpdated() {
  const el = app.elements.lastUpdated;
  if (!el) return;
  if (!state.lastRefresh) {
    el.textContent = "尚未刷新";
    el.title = "";
    return;
  }
  el.textContent = `更新于 ${new Date(state.lastRefresh).toLocaleTimeString("zh-CN", { hour12: false })}`;
  el.title = fmtDateTime(state.lastRefresh);
}

// ---------------------------------------------------------------------------
// Data refresh
// ---------------------------------------------------------------------------

async function refreshInventories() {
  const models = modelsOf();
  const jobs = [];
  for (const m of models) {
    if (m.state !== "online" || !m.inventoryHash) continue;
    const existing = state.inventory.get(m.name);
    if (existing && existing.hash === m.inventoryHash) continue;
    const node = state.nodes.find((n) => n.hostname === m.name);
    if (!node) continue;
    jobs.push((async () => {
      try {
        const data = await fetchHostInventory(node);
        const inner = data.latest?.inventory || null;
        state.inventory.set(m.name, {
          hash: data.latest?.content_hash || m.inventoryHash,
          inv: inner,
          capturedAt: data.latest?.captured_at ?? null,
          history: data.history || [],
          fetchedAt: Date.now(),
        });
      } catch (_) { /* retried on next refresh */ }
    })());
  }
  await Promise.allSettled(jobs);
}

async function refreshSparks() {
  const range = rangeOf(prefs.range);
  const models = modelsOf();
  const jobs = [];
  for (const m of models) {
    if (m.state !== "online") continue;
    const node = state.nodes.find((n) => n.hostname === m.name);
    if (!node) continue;
    jobs.push((async () => {
      try {
        const payload = await queryHistory(
          node,
          ["cpu.total_pct", "net.total_rx_bps", "net.total_tx_bps"],
          range,
          "avg",
        );
        state.sparks.set(m.name, { rangeKey: prefs.range, payload, fetchedAt: Date.now() });
      } catch (err) {
        state.sparks.set(m.name, { rangeKey: prefs.range, payload: null, error: err.message, fetchedAt: Date.now() });
      }
    })());
  }
  await Promise.allSettled(jobs);
}

async function refreshMonthTraffic() {
  const models = modelsOf();
  const agg = aggregateGlobal(models);
  const hosts = [...agg.egressHosts].sort();
  const now = Date.now();
  const d = new Date(now);
  const monthKey = `${d.getFullYear()}-${d.getMonth() + 1}`;
  const key = `${hosts.join(",")}|${monthKey}`;
  if (!hosts.length) {
    state.monthTraffic = {
      key, rxBytes: null, txBytes: null, since: null, until: null, hosts: [], fetchedAt: now,
    };
    return;
  }
  const prev = state.monthTraffic;
  if (prev && prev.key === key && now - prev.fetchedAt < 60000) return;
  const monthStart = Math.floor(new Date(d.getFullYear(), d.getMonth(), 1).getTime() / 1000);
  const settled = await Promise.allSettled(hosts.map((name) => {
    const node = state.nodes.find((n) => n.hostname === name);
    if (!node) return Promise.reject(new Error(`missing node ${name}`));
    return monthPublicTraffic(node, now);
  }));
  let rx = 0;
  let tx = 0;
  let any = false;
  for (const item of settled) {
    if (item.status !== "fulfilled") continue;
    const r = item.value;
    if (r.rxBytes !== null) { rx += r.rxBytes; any = true; }
    if (r.txBytes !== null) { tx += r.txBytes; any = true; }
  }
  state.monthTraffic = {
    key,
    rxBytes: any ? rx : null,
    txBytes: any ? tx : null,
    since: monthStart,
    until: Math.floor(now / 1000),
    hosts,
    fetchedAt: now,
  };
}

async function refreshSummaries({ manual = false } = {}) {
  if (app.refreshing || document.hidden) return;
  app.refreshing = true;
  const refreshBtn = app.elements.refreshBtn;
  if (manual) refreshBtn?.classList.add("spin");
  try {
    const observedAt = Date.now();
    const settled = await Promise.allSettled(state.nodes.map(fetchHostSummary));
    const observations = [];
    for (const item of settled) {
      if (item.status !== "fulfilled") continue;
      const res = item.value;
      state.summaries.set(res.node.hostname, res);
      if (res.ok) state.lastGood.set(res.node.hostname, res);
      observations.push({
        hostname: res.node.hostname,
        ok: Boolean(res.ok),
        ts: res.fetchedAt || observedAt,
      });
    }
    for (const node of state.nodes) {
      if (!observations.some((o) => o.hostname === node.hostname)) {
        observations.push({ hostname: node.hostname, ok: false, ts: observedAt });
      }
    }
    recordObservations(observations);
    await Promise.allSettled([
      refreshInventories(),
      refreshSparks(),
      refreshMonthTraffic(),
    ]);
    state.lastRefresh = Date.now();
    updateLastUpdated();
    updateNav();
    if (app.activeView?.update) await app.activeView.update();
    updateNav();
  } finally {
    app.refreshing = false;
    refreshBtn?.classList.remove("spin");
  }
}

async function manualRefresh() {
  if (app.refreshing) return;
  await refreshSummaries({ manual: true });
}

function scheduleTimer() {
  if (app.timerId) {
    clearInterval(app.timerId);
    app.timerId = null;
  }
  if (!prefs.autoRefresh || document.hidden) return;
  app.timerId = setInterval(() => {
    if (!document.hidden) refreshSummaries();
  }, POLL_MS);
}

// ---------------------------------------------------------------------------
// Routing / view lifecycle
// ---------------------------------------------------------------------------

async function renderRoute() {
  const route = parseRoute();
  app.currentRoute = route;

  if (route.page === "dcg" && !isDcgAvailable() && state.lastRefresh) {
    navigate({ page: "overview" });
    return;
  }

  updateHeader(route);

  if (route.page === "host" && app.activeView?.kind === "host" && app.activeView.hostname === route.host) {
    app.activeView.setTab(route.tab);
    updateNav();
    return;
  }

  if (app.activeView?.destroy) app.activeView.destroy();
  app.activeView = null;
  els.view.replaceChildren();

  const ctx = {
    state,
    prefs,
    setPref,
    refresh: refreshSummaries,
    manualRefresh,
    showToast: toast,
    navigate,
    route,
  };
  let view = null;
  if (route.page === "overview") view = mountOverview(els.view, ctx);
  else if (route.page === "hosts") view = mountHosts(els.view, ctx);
  else if (route.page === "host") {
    state.selectedHost = route.host;
    view = mountHostDetail(els.view, ctx);
  } else if (route.page === "notifications") view = mountNotifications(els.view, ctx);
  else if (route.page === "dcg") view = mountDcgView(els.view, ctx);
  app.activeView = view;
  updateNav();
  updateHeader(route);
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (app.timerId) {
      clearInterval(app.timerId);
      app.timerId = null;
    }
    abortAllInflight();
  } else {
    refreshSummaries();
    scheduleTimer();
  }
});

window.addEventListener("hashchange", () => { renderRoute(); });
on("dcg", updateNav);

async function init() {
  if (els.brandMark) els.brandMark.append(icon("activity", 18));
  buildTopbar();
  applyTheme();

  try {
    const cfg = await loadDashboardConfig();
    if (cfg.title) {
      state.title = cfg.title;
      els.brandTitle.textContent = cfg.title;
      document.title = cfg.title;
    }
  } catch (_) { /* optional config */ }

  try {
    state.nodes = await loadNodes();
  } catch (err) {
    state.nodes = [];
    toast(`加载 nodes.json 失败：${err.message || "请求失败"}`);
  }
  state.selectedHost = state.nodes[0]?.hostname || null;
  app.currentRoute = parseRoute();
  updateHeader(app.currentRoute);
  updateNav();

  await refreshSummaries();
  app.currentRoute = parseRoute();
  await renderRoute();
  scheduleTimer();
}

init();
