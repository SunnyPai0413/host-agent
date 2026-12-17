// 去中心化监控与可选 DCG 审批面板主入口：无节点启用 DCG 时自动隐藏所有 DCG 入口与统计。

import {
  abortAllInflight,
  fetchHostDcgQueue,
  fetchHostSummary,
  loadDashboardConfig,
  loadNodes,
} from "./js/api.js";
import { renderDcgView } from "./js/views/dcg.js";
import { HostDetailController } from "./js/views/host-detail.js";
import { renderOverview } from "./js/views/overview.js";

const OVERVIEW_POLL_MS = 10000;

const state = {
  nodes: [],
  dcgAvailable: false,
  activeTab: "overview",
  scope: "dedup",
  selectedHost: null,
  summaryMap: new Map(),
  dcgPending: [],
  dcgActive: [],
  timerId: null,
  refreshing: false,
};

const els = {
  brandTitle: document.getElementById("brandTitle"),
  brandSubtitle: document.getElementById("brandSubtitle"),
  autoRefreshToggle: document.getElementById("autoRefreshToggle"),
  refreshBtn: document.getElementById("refreshBtn"),
  lastUpdated: document.getElementById("lastUpdated"),
  navOverview: document.getElementById("navOverview"),
  navDetail: document.getElementById("navDetail"),
  navDcg: document.getElementById("navDcg"),
  navDcgBadge: document.getElementById("navDcgBadge"),
  viewOverview: document.getElementById("viewOverview"),
  viewDetail: document.getElementById("viewDetail"),
  viewDcg: document.getElementById("viewDcg"),
  previewDialog: document.getElementById("previewDialog"),
  previewTitle: document.getElementById("previewTitle"),
  previewMeta: document.getElementById("previewMeta"),
  previewCommand: document.getElementById("previewCommand"),
  previewActions: document.getElementById("previewActions"),
  previewCloseBtn: document.getElementById("previewCloseBtn"),
  toast: document.getElementById("toast"),
};

let toastTimer = null;
function showToast(message) {
  els.toast.textContent = message;
  els.toast.classList.add("visible");
  if (toastTimer) clearTimeout(toastTimer);
  toastTimer = setTimeout(() => els.toast.classList.remove("visible"), 4000);
}

const detailCtrl = new HostDetailController(els.viewDetail, {
  onBack: () => switchTab("overview"),
  showToast,
});

function updateDcgVisibility() {
  const fromNodes = state.nodes.some((n) => n.dcgEnabled === true);
  let fromSummaries = false;
  for (const r of state.summaryMap.values()) {
    if (r.ok && r.summary && r.summary.dcg_enabled === true) {
      fromSummaries = true;
      break;
    }
  }
  state.dcgAvailable = fromNodes || fromSummaries;
  els.navDcg.hidden = !state.dcgAvailable;
  els.brandSubtitle.textContent = state.dcgAvailable
    ? "去中心化直连 · 多精度本地历史 · DCG 审批队列"
    : "去中心化直连 · 多精度本地历史监控";
  if (!state.dcgAvailable && state.activeTab === "dcg") {
    switchTab("overview");
  }
}

function switchTab(tab) {
  if (tab === "dcg" && !state.dcgAvailable) tab = "overview";
  state.activeTab = tab;
  els.navOverview.classList.toggle("active", tab === "overview");
  els.navDetail.classList.toggle("active", tab === "detail");
  els.navDcg.classList.toggle("active", tab === "dcg");

  els.viewOverview.hidden = tab !== "overview";
  els.viewDetail.hidden = tab !== "detail";
  els.viewDcg.hidden = tab !== "dcg";

  if (tab !== "detail") {
    detailCtrl.stopPolling();
  } else {
    detailCtrl.startPolling();
  }
  if (tab === "dcg") {
    refreshDcg();
  }
  renderCurrentView();
}

function selectHost(hostname) {
  const node = state.nodes.find((n) => n.hostname === hostname);
  if (!node) return;
  state.selectedHost = hostname;
  const cached = state.summaryMap.get(hostname);
  const invHash = cached && cached.summary ? cached.summary.inventory_hash : null;
  detailCtrl.setHost(node, invHash);
  switchTab("detail");
}

function renderCurrentView() {
  if (state.activeTab === "overview") {
    renderOverview(els.viewOverview, {
      nodes: state.nodes,
      summaryMap: state.summaryMap,
      scope: state.scope,
      showDcg: state.dcgAvailable,
      onScopeChange: (nextScope) => {
        state.scope = nextScope;
        renderCurrentView();
      },
      onSelectHost: selectHost,
    });
  } else if (state.activeTab === "dcg" && state.dcgAvailable) {
    renderDcgView(els.viewDcg, {
      pending: state.dcgPending,
      active: state.dcgActive,
      dialogEls: els,
      showToast,
      onRefresh: refreshDcg,
    });
  }
}

async function refreshSummaries() {
  if (state.refreshing || document.hidden) return;
  state.refreshing = true;
  els.refreshBtn.disabled = true;
  try {
    const settled = await Promise.allSettled(state.nodes.map(fetchHostSummary));
    let pendingTotal = 0;
    for (const item of settled) {
      if (item.status !== "fulfilled") continue;
      const r = item.value;
      state.summaryMap.set(r.node.hostname, r);
      if (r.ok && r.summary && typeof r.summary.dcg_pending_count === "number") {
        pendingTotal += r.summary.dcg_pending_count;
      }
    }
    updateDcgVisibility();
    els.navDcgBadge.textContent = String(pendingTotal);
    els.lastUpdated.textContent = `同步于 ${new Date().toLocaleTimeString("zh-CN", { hour12: false })}`;
    if (state.activeTab === "overview") renderCurrentView();
  } finally {
    state.refreshing = false;
    els.refreshBtn.disabled = false;
  }
}

async function refreshDcg() {
  if (!state.dcgAvailable) return;
  const dcgNodes = state.nodes.filter((n) => {
    const s = state.summaryMap.get(n.hostname);
    if (s && s.ok && s.summary) return s.summary.dcg_enabled === true;
    return n.dcgEnabled === true;
  });
  const settled = await Promise.allSettled(dcgNodes.map(fetchHostDcgQueue));
  const pendingAll = [];
  const activeAll = [];
  for (const item of settled) {
    if (item.status !== "fulfilled") continue;
    pendingAll.push(...item.value.pending);
    activeAll.push(...item.value.active);
  }
  pendingAll.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
  activeAll.sort((a, b) => String(b.created_at).localeCompare(String(a.created_at)));
  state.dcgPending = pendingAll;
  state.dcgActive = activeAll;
  els.navDcgBadge.textContent = String(pendingAll.length);
  if (state.activeTab === "dcg") renderCurrentView();
}

function resetAutoRefresh() {
  if (state.timerId) {
    clearInterval(state.timerId);
    state.timerId = null;
  }
  if (!document.hidden && els.autoRefreshToggle.checked) {
    state.timerId = setInterval(() => {
      if (document.hidden) return;
      if (state.activeTab === "overview") refreshSummaries();
      else if (state.activeTab === "dcg") refreshDcg();
    }, OVERVIEW_POLL_MS);
  }
}

document.addEventListener("visibilitychange", () => {
  if (document.hidden) {
    if (state.timerId) {
      clearInterval(state.timerId);
      state.timerId = null;
    }
    abortAllInflight();
    detailCtrl.onVisibilityChange(true);
  } else {
    resetAutoRefresh();
    if (state.activeTab === "overview") refreshSummaries();
    else if (state.activeTab === "dcg") refreshDcg();
    else if (state.activeTab === "detail") detailCtrl.onVisibilityChange(false);
  }
});

els.navOverview.addEventListener("click", () => switchTab("overview"));
els.navDetail.addEventListener("click", () => {
  if (!state.selectedHost && state.nodes.length > 0) selectHost(state.nodes[0].hostname);
  else switchTab("detail");
});
els.navDcg.addEventListener("click", () => switchTab("dcg"));
els.refreshBtn.addEventListener("click", () => {
  if (state.activeTab === "overview") refreshSummaries();
  else if (state.activeTab === "dcg") refreshDcg();
  else if (state.activeTab === "detail") detailCtrl.loadActiveSubTab();
});
els.autoRefreshToggle.addEventListener("change", resetAutoRefresh);
els.previewCloseBtn.addEventListener("click", () => els.previewDialog.close());

async function init() {
  try {
    const uiCfg = await loadDashboardConfig();
    if (uiCfg.title) {
      document.title = uiCfg.title;
      els.brandTitle.textContent = uiCfg.title;
    }
    state.nodes = await loadNodes();
    updateDcgVisibility();
    renderCurrentView();
    await refreshSummaries();
    resetAutoRefresh();
  } catch (err) {
    showToast(err.message);
  }
}

init();
