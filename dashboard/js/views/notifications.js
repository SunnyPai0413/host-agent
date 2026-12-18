// Notifications page: merged event streams + realtime derived host/service alerts.

import { adaptHostModel, EVENT_CATEGORY_LABEL, eventTab } from "../core/adapt.js";
import { fetchHostEvents } from "../core/api.js";
import { h, replace } from "../core/dom.js";
import { fmtDateTime, isNum } from "../core/format.js";
import { hasText } from "../core/visibility.js";
import { prefs, setPref, state } from "../core/store.js";
import {
  chip, emptyBlock, icon, panel, pill, segmented,
} from "../ui/components.js";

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

function derivedAlerts(models) {
  const nowSec = Math.floor((state.lastRefresh || Date.now()) / 1000);
  const alerts = [];
  for (const m of models) {
    if (m.state === "unreachable") {
      alerts.push({
        synthetic: true,
        hostname: m.name,
        ts: nowSec,
        severity: "error",
        category: "system",
        source: "dashboard",
        event_type: "host_unreachable",
        message: `主机不可达：${m.error || "连接失败"}`,
        tab: "overview",
      });
    } else if (isNum(m.servicesFailed) && m.servicesFailed > 0) {
      alerts.push({
        synthetic: true,
        hostname: m.name,
        ts: nowSec,
        severity: "error",
        category: "systemd",
        source: "services",
        event_type: "services_failed",
        message: `${m.servicesFailed} 个服务异常`,
        tab: "services",
      });
    }
  }
  return alerts;
}

export function mountNotifications(root, ctx) {
  let destroyed = false;
  let loading = false;
  let pendingRefresh = false;
  let hostFilter = "all";
  let categoryFilter = "all";

  const hostSelect = h("select", { class: "select", "aria-label": "主机筛选" });
  hostSelect.addEventListener("change", () => { hostFilter = hostSelect.value; renderList(); });
  const categorySelect = h("select", { class: "select", "aria-label": "异常分类筛选" });
  categorySelect.append(h("option", { value: "all" }, "全部分类"));
  for (const [key, label] of Object.entries(EVENT_CATEGORY_LABEL)) {
    categorySelect.append(h("option", { value: key }, label));
  }
  categorySelect.addEventListener("change", () => { categoryFilter = categorySelect.value; renderList(); });
  const scopeWrap = h("div");

  function renderScope() {
    replace(scopeWrap, segmented(
      [
        { value: "abnormal", label: "仅异常 (warn/error)" },
        { value: "all", label: "全部事件" },
      ],
      prefs.eventScope,
      (v) => { setPref("eventScope", v); renderScope(); renderList(); },
      { label: "事件范围" },
    ));
  }

  function renderHostOptions() {
    const current = hostFilter;
    hostSelect.replaceChildren(h("option", { value: "all" }, "全部主机"));
    for (const node of state.nodes) hostSelect.append(h("option", { value: node.hostname }, node.hostname));
    hostSelect.value = state.nodes.some((n) => n.hostname === current) ? current : "all";
    hostFilter = hostSelect.value;
  }

  const countEl = h("span", { class: "small muted" });
  const toolbar = h("div", { class: "toolbar" },
    h("div", { class: "toolbar-group event-filters" },
      h("label", { class: "small muted" }, "主机"), hostSelect,
      h("label", { class: "small muted" }, "分类"), categorySelect,
      scopeWrap,
    ),
    h("div", { class: "toolbar-group" }, countEl),
  );
  const listEl = h("div", { class: "event-list" });
  const panelEl = panel("通知事件", { iconName: "bell", sub: "事件流与实时告警合并去重" }, listEl);
  const page = h("div", { class: "page" }, toolbar, panelEl);
  root.replaceChildren(page);

  renderScope();
  renderHostOptions();

  function allEvents() {
    const models = modelsOf();
    const alerts = derivedAlerts(models);
    const real = [];
    for (const node of state.nodes) {
      const entry = state.events.get(node.hostname);
      if (!entry) continue;
      for (const ev of entry.events || []) real.push({ ...ev, hostname: ev.hostname || node.hostname });
    }
    const seen = new Set();
    const merged = [];
    for (const ev of [...alerts, ...real]) {
      const key = `${ev.hostname}|${ev.category}|${ev.event_type || ""}|${ev.message || ""}`;
      if (seen.has(key)) continue;
      seen.add(key);
      merged.push(ev);
    }
    return merged;
  }

  function renderList() {
    if (destroyed) return;
    const models = modelsOf();
    const all = allEvents();
    const filtered = all
      .filter((ev) => {
        if (prefs.eventScope === "abnormal" && ev.severity !== "warn" && ev.severity !== "error") return false;
        if (hostFilter !== "all" && ev.hostname !== hostFilter) return false;
        if (categoryFilter !== "all" && ev.category !== categoryFilter) return false;
        return true;
      })
      .sort((a, b) => (b.ts || 0) - (a.ts || 0));

    const bad = all.filter((e) => e.severity === "warn" || e.severity === "error").length;
    countEl.textContent = `显示 ${filtered.length} / 共 ${all.length} 条 · 异常 ${bad} 条 · 在线主机 ${models.filter((m) => m.state === "online").length} 台`;

    if (!filtered.length) {
      replace(listEl, emptyBlock("没有符合条件的通知事件"));
      return;
    }
    replace(listEl, ...filtered.map((ev) => {
      const sevClass = ev.severity === "error" ? "error" : ev.severity === "warn" ? "warn" : "info";
      const sevPill = ev.severity === "error" ? pill("crit", "error")
        : ev.severity === "warn" ? pill("warn", "warn")
          : pill("info", ev.severity || "info");
      const targetTab = ev.tab || eventTab(ev);
      const row = h("button", {
        type: "button",
        class: `event-row ${sevClass}`,
        onClick: () => ctx.navigate({ page: "host", host: ev.hostname, tab: targetTab }),
      },
        h("span", { class: "event-bar" }),
        h("span", { class: "event-time" }, fmtDateTime(ev.ts)),
        h("span", { class: "event-main" },
          h("span", { class: "event-top" },
            hasText(ev.hostname) ? h("span", { class: "dcg-tag host" }, icon("server", 12), ev.hostname) : null,
            EVENT_CATEGORY_LABEL[ev.category] ? chip(EVENT_CATEGORY_LABEL[ev.category]) : null,
            sevPill,
            ev.synthetic ? chip("实时推导") : null,
          ),
          h("span", { class: "event-msg" }, hasText(ev.message) ? ev.message : (hasText(ev.event_type) ? ev.event_type : null)),
        ),
        h("span", { class: "icon arrow" }, icon("chevron-right")),
      );
      return row;
    }));
  }

  async function fetchEvents() {
    if (destroyed) return;
    if (loading) { pendingRefresh = true; return; }
    loading = true;
    try {
      const nodes = state.nodes.filter((node) => {
        const latest = state.summaries.get(node.hostname);
        return !latest || latest.ok;
      });
      const settled = await Promise.allSettled(nodes.map((node) => fetchHostEvents(node, { limit: 200 })));
      if (destroyed) return;
      for (const item of settled) {
        if (item.status !== "fulfilled") continue;
        const res = item.value;
        state.events.set(res.node.hostname, {
          events: res.ok ? res.events : [],
          ok: res.ok,
          error: res.error || null,
          fetchedAt: Date.now(),
        });
      }
      renderHostOptions();
      renderList();
    } finally {
      loading = false;
      if (pendingRefresh && !destroyed) {
        pendingRefresh = false;
        fetchEvents();
      }
    }
  }

  renderList();
  fetchEvents();

  return {
    kind: "notifications",
    update() { renderHostOptions(); renderList(); return fetchEvents(); },
    destroy() { destroyed = true; },
  };
}
