// Host detail page: hero, 6-tab navigation, shared data loading and 3s /current polling.

import {
  fetchHostCurrent, fetchHostInventory, fetchHostServices,
} from "../../core/api.js";
import { adaptHostModel, adaptInfo, hostTabsAvailability } from "../../core/adapt.js";
import { h, replace } from "../../core/dom.js";
import {
  fmtAgo, fmtBytes, fmtDateTime, fmtDuration, fmtInt, fmtNum, fmtShortHash, isNum,
} from "../../core/format.js";
import { queryHistory, rangeOf, TAB_HISTORY_METRICS, historyTabsFromPayload } from "../../core/history.js";
import { on, state } from "../../core/store.js";
import {
  chip, emptyBlock, icon, pill, roleChip, toast as defaultToast,
} from "../../ui/components.js";
import { HOST_TABS } from "../../core/router.js";
import { deploymentStatusInfo } from "../../core/status.js";
import { hasText, isRenderable } from "../../core/visibility.js";
import * as overviewTab from "./overview.js";
import * as computeTab from "./compute.js";
import * as storageTab from "./storage.js";
import * as networkTab from "./network.js";
import * as servicesTab from "./services.js";
import * as rolesTab from "./roles.js";
import { createSmartDialog } from "./smart-dialog.js";

export const HOST_TAB_LABELS = {
  overview: "概况",
  compute: "计算",
  storage: "存储",
  network: "网络",
  services: "服务与部署",
  roles: "角色专属指标",
};

const TAB_DEFS = [
  { key: "overview", label: HOST_TAB_LABELS.overview, icon: "layout-dashboard" },
  { key: "compute", label: HOST_TAB_LABELS.compute, icon: "cpu" },
  { key: "storage", label: HOST_TAB_LABELS.storage, icon: "hard-drive" },
  { key: "network", label: HOST_TAB_LABELS.network, icon: "network" },
  { key: "services", label: HOST_TAB_LABELS.services, icon: "server" },
  { key: "roles", label: HOST_TAB_LABELS.roles, icon: "layers" },
];

const TAB_MODULES = {
  overview: overviewTab,
  compute: computeTab,
  storage: storageTab,
  network: networkTab,
  services: servicesTab,
  roles: rolesTab,
};

export function mountHostDetail(root, ctx) {
  const hostname = ctx.route.host;
  const node = state.nodes.find((n) => n.hostname === hostname);
  const showToast = ctx.showToast || defaultToast;

  if (!node) {
    const page = h("div", { class: "page" },
      emptyBlock(`未找到主机 ${hostname}（可能未在 nodes 配置中声明）`),
      h("div", null, h("button", { type: "button", class: "btn", onClick: () => ctx.navigate({ page: "hosts" }) }, icon("arrow-left"), "返回全部主机")),
    );
    root.replaceChildren(page);
    return { kind: "host", hostname, update() {}, destroy() {}, setTab() {} };
  }

  const prefs = ctx.prefs;
  let destroyed = false;
  let currentLoading = false;
  let currentError = null;
  let inventoryLoading = false;
  let servicesLoading = false;
  let pollTimer = null;

  let payload = state.current.get(hostname)?.data || null;
  let cur = payload?.current || {};
  let invEntry = state.inventory.get(hostname) || null;
  let inv = invEntry?.inv || null;
  let servicesEntry = state.services.get(hostname) || null;
  let servicesPayload = servicesEntry?.data || null;
  let includeResources = Boolean(servicesEntry?.includeResources);
  let activeTabKey = HOST_TABS.includes(ctx.route.tab) ? ctx.route.tab : "overview";
  let tabCtrl = null;
  let currentLoaded = Boolean(state.current.get(hostname));
  let historyTabs = null;
  let historyProbeDone = false;
  let historyProbeLoading = false;
  let historyProbe = { range: null, at: 0 };

  const heroEl = h("section", { class: "host-hero glass" });
  const tabsEl = h("nav", { class: "tabs glass host-tabs", role: "tablist", "aria-label": "主机详情标签" });
  const tabBody = h("div", { class: "host-tab-body" });
  const page = h("div", { class: "host-page" }, heroEl, tabsEl, tabBody);
  root.replaceChildren(page);

  function getModel() {
    const latest = state.summaries.get(hostname);
    const lastGood = state.lastGood.get(hostname);
    const model = adaptHostModel(node, latest, lastGood, inv);
    if (payload && payload.profiles && payload.profiles.length && !model.profiles.length) {
      model.profiles = payload.profiles;
      model.roles = payload.profiles.filter((p) => p !== "common");
      model.hostClass = model.hostClass || payload.host_class || null;
    }
    return model;
  }

  function getCur() { return cur; }
  function getInv() { return inv; }
  function getServices() { return servicesPayload; }
  function getIncludeResources() { return includeResources; }
  function setIncludeResources(v) { includeResources = Boolean(v); }

  async function loadHistory(metrics, aggs = "avg,max,min,sum", force = false) {
    const range = rangeOf(prefs.range);
    const key = `${hostname}|${range.key}|${metrics.join(",")}|${aggs}`;
    const cached = state.history.get(key);
    if (!force && cached && Date.now() - cached.fetchedAt < 8000) return cached.payload;
    const data = await queryHistory(node, metrics, range, aggs);
    state.history.set(key, { payload: data, fetchedAt: Date.now() });
    return data;
  }

  const smart = createSmartDialog({
    hostname,
    prefs,
    getCur,
    getInv,
    loadHistory,
  });

  function tabAvailability() {
    if (!currentLoaded || !historyProbeDone) {
      return {
        overview: true,
        compute: true,
        storage: true,
        network: true,
        services: true,
        roles: true,
      };
    }
    return hostTabsAvailability({
      model: getModel(),
      cur: getCur(),
      inv: getInv(),
      services: getServices(),
      history: historyTabs,
    });
  }

  async function refreshHistoryTabs(force = false) {
    if (destroyed || historyProbeLoading) return;
    const range = rangeOf(prefs.range);
    if (!force && historyProbe.range === range.key && Date.now() - historyProbe.at < 30000) {
      return;
    }
    historyProbeLoading = true;
    try {
      const payload = await queryHistory(node, TAB_HISTORY_METRICS, range, "avg,max,min,sum");
      if (destroyed) return;
      historyTabs = historyTabsFromPayload(payload);
      historyProbe = { range: range.key, at: Date.now() };
    } catch (_) {
      if (destroyed) return;
      historyTabs = historyTabs || {};
      historyProbe = { range: null, at: 0 };
    } finally {
      historyProbeLoading = false;
      if (!destroyed) {
        historyProbeDone = true;
        renderTabs();
      }
    }
  }

  function heroItem(iconName, label, valueNode) {
    if (!isRenderable(valueNode)) return null;
    return h("div", { class: "hero-item" },
      h("span", { class: "k" }, icon(iconName, 12), label),
      h("span", { class: "v" }, valueNode),
    );
  }

  function renderHero() {
    const model = getModel();
    const info = adaptInfo(model, cur, inv);
    const latest = state.summaries.get(hostname);
    const level = model.state === "unreachable" ? "crit" : model.level;
    const stateText = model.state === "pending" ? "等待中" : model.state === "unreachable" ? "不可达" : "在线";
    const statePill = model.state === "unreachable"
      ? pill("crit", stateText, "circle-x")
      : model.state === "pending"
        ? pill("", stateText)
        : pill(level === "warn" ? "warn" : level === "crit" ? "crit" : "ok", stateText, level === "warn" || level === "crit" ? "triangle-alert" : "check");
    const latency = latest && latest.ok && isNum(latest.latencyMs) ? chip(`${latest.latencyMs} ms`) : null;
    const badges = h("div", { class: "hero-badges" },
      statePill,
      latency,
      ...model.roles.map(roleChip),
      model.hostClass ? chip(model.hostClass) : null,
      model.dcgEnabled ? chip("DCG") : null,
    );
    const title = h("div", { class: "hero-title" },
      h("h2", null, model.name),
      info.domain ? h("span", { class: "hero-domain" }, info.domain) : null,
    );
    const head = h("div", { class: "hero-head" }, title, badges);

    const osParts = [];
    if (info.os.version) osParts.push(info.os.version);
    if (info.os.kernel) osParts.push(`Linux ${info.os.kernel}`);
    if (info.os.arch) osParts.push(info.os.arch);
    if (info.os.virtualization) osParts.push(info.os.virtualization);
    const osNode = osParts.length ? osParts.join(" · ") : null;

    const cpuParts = [];
    if (info.cpu.physicalCores !== null) cpuParts.push(`${fmtInt(info.cpu.physicalCores)} 物理核`);
    if (info.cpu.threads !== null) cpuParts.push(`${fmtInt(info.cpu.threads)} 线程`);
    if (info.cpu.sockets !== null) cpuParts.push(`${fmtInt(info.cpu.sockets)} 路`);
    const cpuText = [info.cpu.model, cpuParts.length ? cpuParts.join(" / ") : null].filter(Boolean).join(" · ");

    const boardNode = [info.board.text, info.board.chipset].filter(Boolean).join(" · ") || null;

    const gpuNames = [...info.gpus.map((g) => g.name), ...(Array.isArray(cur.gpu?.devices) ? cur.gpu.devices.map((d) => d.name) : [])]
      .filter(isRenderable);
    const uniqueGpuNames = [...new Set(gpuNames)];
    const gpuNode = uniqueGpuNames.length ? h("span", null, uniqueGpuNames.join(" · ")) : null;

    const deployParts = [];
    if (info.deployGeneration !== null) deployParts.push(`generation ${fmtInt(info.deployGeneration)}`);
    const deployInfo = deploymentStatusInfo({ status: info.deployStatus, status_reason: info.deployStatusReason });
    if (hasText(deployInfo.label) && (info.deployStatus || info.deployStatusReason)) deployParts.push(deployInfo.label);
    if (info.deployCommit) deployParts.push(fmtShortHash(info.deployCommit, 12));
    const deployNode = deployParts.length ? h("span", { title: info.deployCommit || "" }, deployParts.join(" · ")) : null;

    const collectedNode = info.collectedAt
      ? h("span", null, `${fmtDateTime(info.collectedAt)}`, h("span", { class: "na-note" }, fmtAgo(info.collectedAt)))
      : null;

    const metaItems = [
      heroItem("map-pin", "位置 / 可用区", info.location || info.zone),
      model.roles.length ? heroItem("layers", "主机角色", h("span", { class: "row wrap" }, ...model.roles.map(roleChip))) : null,
      heroItem("monitor", "操作系统", osNode),
      heroItem("cpu", "CPU", cpuText),
      heroItem("server", "主板 / 芯片组", boardNode),
      heroItem("memory-stick", "内存容量", isNum(info.memTotal) ? fmtBytes(info.memTotal) : null),
      heroItem("zap", "GPU", gpuNode),
      heroItem("clock", "运行时长", isNum(info.uptimeSec) ? fmtDuration(info.uptimeSec) : null),
      heroItem("git-branch", "部署版本", deployNode),
      heroItem("refresh-cw", "最后采集时间", collectedNode),
    ].filter(Boolean);
    const meta = metaItems.length ? h("div", { class: "hero-meta" }, ...metaItems) : null;
    replace(heroEl, head, meta);
    if (currentError) {
      heroEl.append(h("div", { class: "section-note" }, pill("crit", `实时状态拉取失败：${currentError}`, "triangle-alert")));
    }
  }

  function visibleTabs() {
    const availability = tabAvailability();
    return TAB_DEFS.filter((t) => availability[t.key]);
  }

  function renderTabs() {
    const tabs = visibleTabs();
    if (!tabs.some((t) => t.key === activeTabKey)) {
      activeTabKey = "overview";
      try {
        window.history.replaceState(null, "", `#/host/${encodeURIComponent(hostname)}`);
      } catch (_) { /* ignore */ }
      if (tabCtrl) { tabCtrl.destroy?.(); tabCtrl = null; }
      tabBody.replaceChildren();
      activateTab("overview");
    }
    const buttons = tabs.map((t) => {
      const btn = h("button", {
        type: "button",
        class: `tab ${t.key === activeTabKey ? "active" : ""}`,
        role: "tab",
        "aria-selected": t.key === activeTabKey ? "true" : "false",
        onClick: () => {
          if (t.key === activeTabKey) return;
          ctx.navigate({ page: "host", host: hostname, tab: t.key });
        },
      }, icon(t.icon), t.label);
      return btn;
    });
    replace(tabsEl, ...buttons);
  }

  function activateTab(key) {
    if (destroyed) return;
    if (tabCtrl) { tabCtrl.destroy?.(); tabCtrl = null; }
    tabBody.replaceChildren();
    activeTabKey = key;
    const mod = TAB_MODULES[key];
    if (!mod) return;
    const tabCtx = {
      hostname,
      node,
      prefs,
      state,
      getModel,
      getCur,
      getInv,
      getServices,
      loadHistory,
      requestServices: (resources) => loadServices(true, resources),
      getIncludeResources,
      setIncludeResources,
      openSmartDialog: (dev) => smart.open(dev),
      showToast,
      navigate: ctx.navigate,
    };
    tabCtrl = mod.mount(tabBody, tabCtx);
    if (key === "services") {
      loadServices(false, includeResources).then(() => {
        if (!destroyed && activeTabKey === "services" && tabCtrl?.updateLive) tabCtrl.updateLive();
      });
    } else if (key === "compute" || key === "storage" || key === "roles") {
      if (!inv) {
        loadInventory(false).then(() => {
          if (!destroyed && activeTabKey === key && tabCtrl?.updateLive) tabCtrl.updateLive();
        });
      }
    }
  }

  function setTab(tab) {
    if (destroyed) return;
    let next = HOST_TABS.includes(tab) ? tab : "overview";
    const availability = tabAvailability();
    if (!availability[next]) next = "overview";
    if (next === activeTabKey && tabCtrl) return;
    activeTabKey = next;
    renderTabs();
    activateTab(next);
  }

  async function loadCurrent() {
    if (destroyed || currentLoading) return;
    currentLoading = true;
    try {
      const res = await fetchHostCurrent(node);
      if (destroyed) return;
      payload = res.data || null;
      cur = payload?.current || {};
      currentError = null;
      currentLoaded = true;
      state.current.set(hostname, {
        data: payload, fetchedAt: res.fetchedAt, latencyMs: res.latencyMs, error: null,
      });
      renderHero();
      renderTabs();
      if (tabCtrl?.updateLive) tabCtrl.updateLive();
      if (smart.isOpen()) smart.updateLive();
    } catch (err) {
      if (destroyed) return;
      currentLoaded = true;
      currentError = err.name === "AbortError" ? "请求超时或已暂停" : (err.message || "连接失败");
      const prev = state.current.get(hostname);
      state.current.set(hostname, {
        ...(prev || {}), error: currentError, fetchedAt: prev?.fetchedAt || null,
      });
      renderHero();
      renderTabs();
    } finally {
      currentLoading = false;
    }
  }

  async function loadInventory(force = false) {
    if (destroyed || inventoryLoading) return;
    const latest = state.summaries.get(hostname);
    const targetHash = latest?.ok ? latest.summary?.inventory_hash || null : null;
    if (!force && invEntry && (targetHash === null || invEntry.hash === targetHash)) return;
    inventoryLoading = true;
    try {
      const data = await fetchHostInventory(node);
      if (destroyed) return;
      const inner = data.latest?.inventory || null;
      invEntry = {
        hash: data.latest?.content_hash || targetHash,
        inv: inner,
        capturedAt: data.latest?.captured_at ?? null,
        history: data.history || [],
        fetchedAt: Date.now(),
      };
      state.inventory.set(hostname, invEntry);
      inv = inner;
      renderHero();
      renderTabs();
      if (tabCtrl?.updateLive) tabCtrl.updateLive();
      if (smart.isOpen()) smart.updateLive();
    } catch (_) { /* inventory stays empty; views show missing placeholders */ }
    finally { inventoryLoading = false; }
  }

  async function loadServices(force = false, resources = includeResources) {
    if (destroyed || servicesLoading) return;
    if (!force && servicesPayload && servicesEntry?.includeResources === resources) return;
    servicesLoading = true;
    try {
      const data = await fetchHostServices(node, { includeResources: resources });
      if (destroyed) return;
      servicesPayload = data;
      servicesEntry = { data, fetchedAt: Date.now(), includeResources: resources };
      state.services.set(hostname, servicesEntry);
      renderTabs();
      if (tabCtrl?.updateLive) tabCtrl.updateLive();
    } catch (err) {
      showToast(`服务状态拉取失败：${err.message || "请求失败"}`);
    } finally {
      servicesLoading = false;
    }
  }

  function stopPolling() {
    if (pollTimer) {
      clearInterval(pollTimer);
      pollTimer = null;
    }
  }

  function startPolling() {
    stopPolling();
    if (destroyed || document.hidden || !prefs.autoRefresh) return;
    pollTimer = setInterval(() => {
      if (document.hidden || destroyed || !prefs.autoRefresh) return;
      loadCurrent();
    }, 3000);
  }

  function onVisibility() {
    if (document.hidden) stopPolling();
    else {
      loadCurrent();
      startPolling();
    }
  }
  document.addEventListener("visibilitychange", onVisibility);
  const offPrefs = on("prefs", (key) => {
    if (key !== "autoRefresh") return;
    if (prefs.autoRefresh) {
      loadCurrent();
      startPolling();
    } else {
      stopPolling();
    }
  });

  renderHero();
  renderTabs();
  if (!tabCtrl) activateTab(activeTabKey);
  loadCurrent();
  loadInventory(false);
  refreshHistoryTabs(false);
  if (activeTabKey === "services") loadServices(false, includeResources);
  startPolling();

  return {
    kind: "host",
    hostname,
    setTab,
    async update() {
      await loadCurrent();
      await loadInventory(false);
      if (activeTabKey === "services") await loadServices(true, includeResources);
      refreshHistoryTabs(false);
      if (tabCtrl?.update) await tabCtrl.update();
      if (smart.isOpen()) await smart.update();
    },
    destroy() {
      destroyed = true;
      stopPolling();
      document.removeEventListener("visibilitychange", onVisibility);
      offPrefs();
      if (tabCtrl) tabCtrl.destroy?.();
      smart.destroy();
    },
  };
}
