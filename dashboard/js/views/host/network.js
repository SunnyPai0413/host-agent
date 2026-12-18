// Host detail · Network tab: addresses, traffic, interfaces, WAN links and history.

import { adaptNetwork } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtInt, fmtMbps, fmtMs, fmtNum, fmtPct, fmtRate, isNum, toMs,
} from "../../core/format.js";
import { monthPublicTraffic, pickSeries } from "../../core/history.js";
import { hasText, isRenderable } from "../../core/visibility.js";
import {
  chip, dataTable, panel, pill, tile, tiles,
} from "../../ui/components.js";
import { bidirChart, lineChart } from "../../ui/charts.js";

function dateTimeOrNull(value) {
  return toMs(value) === null ? null : fmtDateTime(value);
}

function trafficText(rx, tx) {
  const parts = [];
  if (isNum(rx)) parts.push(`↓ ${fmtRate(rx)}`);
  if (isNum(tx)) parts.push(`↑ ${fmtRate(tx)}`);
  return parts.length ? parts.join(" · ") : null;
}

function familyCell(fam) {
  if (!fam) return null;
  const parts = [];
  if (hasText(fam.state)) parts.push(fam.state);
  if (isNum(fam.rttMs)) parts.push(fmtMs(fam.rttMs));
  if (isNum(fam.lossPct)) parts.push(fmtPct(fam.lossPct));
  return parts.length ? parts.join(" · ") : null;
}

function interfaceTable(net) {
  if (!net.interfaces.length) return null;
  return dataTable([
    { label: "接口", className: "mono", value: (iface) => iface.name },
    {
      label: "链路状态",
      value: (iface) => {
        const stateText = iface.oper || (iface.live ? "live" : null);
        if (!stateText) return null;
        return stateText === "up" || stateText === "live" ? pill("ok", stateText) : pill("warn", stateText);
      },
    },
    { label: "出口", value: (iface) => (iface.isPublic ? chip("公网出口") : null) },
    {
      label: "地址",
      className: "small mono",
      value: (iface) => (iface.addresses.length
        ? iface.addresses.map((a) => (isNum(a.prefixlen) ? `${a.local}/${a.prefixlen}` : a.local)).join(", ")
        : null),
    },
    {
      label: "接收 / 发送",
      className: "r num",
      value: (iface) => {
        const parts = [];
        if (isNum(iface.rxBps)) parts.push(`↓ ${fmtRate(iface.rxBps)}`);
        if (isNum(iface.txBps)) parts.push(`↑ ${fmtRate(iface.txBps)}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    {
      label: "PPS (收 / 发)",
      className: "r num",
      value: (iface) => {
        if (isNum(iface.rxPps) && isNum(iface.txPps)) return `${fmtNum(iface.rxPps, 0)} / ${fmtNum(iface.txPps, 0)}`;
        const parts = [];
        if (isNum(iface.rxPps)) parts.push(`收 ${fmtNum(iface.rxPps, 0)}`);
        if (isNum(iface.txPps)) parts.push(`发 ${fmtNum(iface.txPps, 0)}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    {
      label: "错包 / 丢包",
      className: "r num",
      value: (iface) => {
        const parts = [];
        if (isNum(iface.errorsDelta)) parts.push(`错 ${fmtInt(iface.errorsDelta)}`);
        if (isNum(iface.dropsDelta)) parts.push(`丢 ${fmtInt(iface.dropsDelta)}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    { label: "协商速率", className: "r num", value: (iface) => (isNum(iface.speedMbps) ? fmtMbps(iface.speedMbps) : null) },
    {
      label: "驱动 / MAC",
      value: (iface) => {
        if (!iface.driver && !iface.mac) return null;
        return h("div", null,
          iface.driver ? h("div", { class: "small" }, iface.driver) : null,
          iface.mac ? h("div", { class: "mono small muted" }, iface.mac) : null,
        );
      },
    },
  ], net.interfaces);
}

function wanTable(wan) {
  if (!wan || !wan.lines.length) return null;
  const activeNames = new Set(Object.values(wan.active || {}).filter(Boolean));
  return dataTable([
    {
      label: "线路",
      value: (line) => h("span", null,
        h("strong", { class: "mono" }, line.name),
        activeNames.has(line.name) ? h("span", { class: "ml-2" }, chip("活动")) : null,
      ),
    },
    {
      label: "接口 / 运营商",
      value: (line) => {
        if (!hasText(line.interface) && !hasText(line.provider)) return null;
        return h("div", null,
          hasText(line.interface) ? h("div", { class: "mono small" }, line.interface) : null,
          hasText(line.provider) ? h("div", { class: "small muted" }, line.provider) : null,
        );
      },
    },
    {
      label: "载波",
      value: (line) => {
        if (typeof line.carrier !== "boolean") return null;
        return line.carrier ? pill("ok", "有载波") : pill("crit", "无载波");
      },
    },
    { label: "IPv4", className: "small", value: (line) => familyCell(line.v4) },
    { label: "IPv6", className: "small", value: (line) => familyCell(line.v6) },
    { label: "IPv6 PD 前缀", className: "mono small", value: (line) => (line.pd.length ? line.pd.join(", ") : null) },
  ], wan.lines);
}

function tunnelsTable(tunnels) {
  if (!tunnels.length) return null;
  return dataTable([
    { label: "类型", value: (t) => (hasText(t.type) ? chip(t.type) : null) },
    {
      label: "名称 / 接口",
      value: (t) => {
        const name = hasText(t.name) ? t.name : (hasText(t.interface) ? t.interface : null);
        if (!name) return null;
        return h("span", null,
          h("strong", { class: "mono" }, name),
          t.interface && t.interface !== name ? h("div", { class: "small muted mono" }, t.interface) : null,
        );
      },
    },
    {
      label: "对端 / 端点",
      className: "small mono",
      value: (t) => {
        const parts = [t.peer, t.endpoint].filter(hasText);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    {
      label: "状态",
      value: (t) => {
        if (!hasText(t.state)) return null;
        const s = String(t.state);
        if (/online|connected|active/i.test(s)) return pill("ok", s);
        if (/down|offline|failed/i.test(s)) return pill("crit", s);
        return pill("", s);
      },
    },
    { label: "最近握手", className: "small", value: (t) => dateTimeOrNull(t.lastHandshake) },
    {
      label: "收发流量",
      className: "r num",
      value: (t) => {
        const parts = [];
        if (isNum(t.rxBytes)) parts.push(`↓ ${fmtBytes(t.rxBytes)}`);
        if (isNum(t.txBytes)) parts.push(`↑ ${fmtBytes(t.txBytes)}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
  ], tunnels);
}

function routeSummary(routes) {
  const defaults = [...(routes.default4 || []), ...(routes.default6 || [])];
  const rules = [...(routes.rules4 || []), ...(routes.rules6 || [])];
  const children = [];
  const defaultTable = defaults.length ? dataTable([
    {
      label: "族",
      value: (r) => chip(r.family === "ipv6" ? "IPv6" : "IPv4"),
    },
    { label: "目标", className: "mono small", value: (r) => r.dst || null },
    {
      label: "网关 / 源地址",
      className: "mono small",
      value: (r) => {
        const parts = [r.gateway, r.prefsrc].filter(isRenderable);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    { label: "设备", className: "mono small", value: (r) => r.dev || null },
    { label: "表", className: "mono small", value: (r) => (r.table != null ? String(r.table) : null) },
    {
      label: "协议 / 度量",
      className: "small",
      value: (r) => {
        const parts = [];
        if (hasText(r.protocol)) parts.push(r.protocol);
        if (isNum(r.metric)) parts.push(`metric ${r.metric}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
  ], defaults) : null;
  if (defaultTable) children.push(h("div", { class: "role-sub" }, h("h4", null, "默认路由"), defaultTable));

  const ruleTable = rules.length ? dataTable([
    { label: "优先级", className: "r num", value: (r) => (isNum(r.priority) ? String(r.priority) : null) },
    {
      label: "源 / 目标",
      className: "mono small",
      value: (r) => {
        const parts = [r.src, r.dst].filter(hasText);
        return parts.length ? parts.join(" → ") : null;
      },
    },
    { label: "动作", className: "small", value: (r) => (hasText(r.action) ? r.action : null) },
    { label: "表", className: "mono small", value: (r) => (r.table != null ? String(r.table) : null) },
    { label: "fwmark", className: "mono small", value: (r) => r.fwmark || null },
    { label: "设备", className: "mono small", value: (r) => r.dev || r.iif || r.oif || null },
  ], rules) : null;
  if (ruleTable) children.push(h("div", { class: "role-sub" }, h("h4", null, "策略路由规则"), ruleTable));
  return children.length ? h("div", { class: "stack" }, ...children) : null;
}

export function mount(container, hostCtx) {
  const { loadHistory, getCur, getInv, getModel, node } = hostCtx;
  let destroyed = false;
  let gen = 0;
  let month = null;
  let monthFetchedAt = 0;
  let monthLoading = false;

  const live = h("div", { class: "stack" });

  const totalChart = h("div", { class: "chart-host" });
  const publicChart = h("div", { class: "chart-host" });
  const ifaceChart = h("div", { class: "chart-host" });
  const rttChart = h("div", { class: "chart-host" });
  const lossChart = h("div", { class: "chart-host" });
  const totalPanel = panel("网络总吞吐（双向）", { iconName: "network", className: "chart-panel" }, totalChart);
  const publicPanel = panel("公网出口吞吐", { iconName: "globe", className: "chart-panel" }, publicChart);
  const ifacePanel = panel("分接口吞吐对比", { iconName: "network", className: "chart-panel span-2" }, ifaceChart);
  const rttPanel = panel("WAN RTT 趋势", { iconName: "activity", className: "chart-panel" }, rttChart);
  const lossPanel = panel("WAN 丢包率趋势", { iconName: "activity", className: "chart-panel" }, lossChart);
  const wanPanels = [rttPanel, lossPanel].filter(Boolean);
  const wanHistory = wanPanels.length ? h("div", { class: "charts-grid span-2" }, ...wanPanels) : null;
  const historyPanels = [totalPanel, publicPanel, ifacePanel].filter(Boolean);
  for (const p of [...historyPanels, ...wanPanels]) p.hidden = true;
  if (wanHistory) wanHistory.hidden = true;
  const historyGrid = h("div", { class: "charts-grid", hidden: true },
    ...historyPanels,
    wanHistory,
  );
  const errorEl = h("div", { class: "section-note", hidden: true });
  container.replaceChildren(live, errorEl, historyGrid);

  async function refreshMonth(force = false) {
    if (destroyed || monthLoading) return;
    if (!force && Date.now() - monthFetchedAt < 60000) return;
    if (!node) return;
    monthLoading = true;
    try {
      const result = await monthPublicTraffic(node);
      if (destroyed) return;
      month = result;
      monthFetchedAt = Date.now();
      renderLive();
    } catch (_) {
      if (destroyed) return;
      monthFetchedAt = Date.now();
    } finally {
      monthLoading = false;
    }
  }

  function renderLive() {
    const net = adaptNetwork(getCur(), getInv());

    const pd = [];
    if (net.wan) for (const line of net.wan.lines) for (const p of line.pd) if (p && !pd.includes(p)) pd.push(p);

    const addressTiles = tiles(
      tile({
        label: "公网 IPv4",
        value: net.publicIpv4 || (net.publicIpv4All.length ? net.publicIpv4All.join(", ") : null),
      }),
      tile({
        label: "公网 IPv6",
        value: net.publicIpv6 || (net.publicIpv6All.length ? net.publicIpv6All.join(", ") : null),
      }),
      tile({ label: "内网 IP", value: net.lanIps.length ? net.lanIps.join(", ") : null }),
      tile({ label: "Tailscale IP", value: net.tailscaleIps.length ? net.tailscaleIps.join(", ") : null }),
      tile({ label: "Multi-WAN IPv6 PD 前缀", value: pd.length ? pd.join(", ") : null }),
    );
    const addresses = addressTiles ? panel("地址信息", { iconName: "globe" }, addressTiles) : null;

    const monthSub = month && isNum(month.since)
      ? (isNum(month.until)
        ? `统计区间：${fmtDateTime(month.since * 1000)} → ${fmtDateTime(month.until * 1000)}`
        : `自 ${fmtDateTime(month.since * 1000)} 至今`)
      : null;
    const trafficTiles = tiles(
      tile({
        label: "当月公网累计接收",
        value: month && isNum(month.rxBytes) ? fmtBytes(month.rxBytes) : null,
        sub: monthSub,
      }),
      tile({
        label: "当月公网累计发送",
        value: month && isNum(month.txBytes) ? fmtBytes(month.txBytes) : null,
      }),
      tile({
        label: "实时总吞吐",
        value: trafficText(net.totalRxBps, net.totalTxBps),
        stale: net.stale ? "采样超时" : null,
      }),
      tile({
        label: "公网实时吞吐",
        value: trafficText(net.publicRxBps, net.publicTxBps),
        stale: net.stale ? "采样超时" : null,
      }),
    );
    const traffic = trafficTiles ? panel("流量与吞吐", { iconName: "arrow-left-right" }, trafficTiles) : null;

    const interfaces = interfaceTable(net);
    const interfacePanel = interfaces
      ? panel("网络接口", { iconName: "network", sub: `${net.interfaces.length} 个接口` }, interfaces)
      : null;
    const tunnels = tunnelsTable(net.tunnels);
    const tunnelPanel = tunnels
      ? panel("隧道连接状态", { iconName: "git-branch", sub: `${net.tunnels.length} 条隧道` }, tunnels)
      : null;
    const routes = routeSummary(net.routes);
    const routePanel = routes ? panel("默认路由与策略路由", { iconName: "git-branch" }, routes) : null;

    let wanPanel = null;
    const wan = wanTable(net.wan);
    if (wan) {
      const active = (net.wan && net.wan.active) || {};
      const activeParts = [];
      if (active.ipv4) activeParts.push(`IPv4 ${active.ipv4}`);
      if (active.ipv6) activeParts.push(`IPv6 ${active.ipv6}`);
      wanPanel = panel("WAN 链路状态（Multi-WAN）", {
        iconName: "activity",
        sub: activeParts.length ? `活动：${activeParts.join(" · ")}` : null,
      }, wan);
    }

    const panels = [addresses, traffic, interfacePanel, tunnelPanel, routePanel, wanPanel].filter(Boolean);
    live.hidden = !panels.length;
    keepScroll(() => replace(live, ...panels));
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    const metrics = [
      "net.total_rx_bps", "net.total_tx_bps",
      "net.public_rx_bps", "net.public_tx_bps",
      "net.iface_rx_bps", "net.iface_tx_bps",
      "wan.rtt_ms", "wan.loss_pct",
    ];
    try {
      const payload = await loadHistory(metrics, "avg,max,min", force);
      if (destroyed || myGen !== gen) return;
      const ts = payload.timestamps || [];
      const step = payload.step_sec || null;
      errorEl.hidden = true;
      errorEl.replaceChildren();

      const totalRx = pickSeries(payload, "net.total_rx_bps", "avg")[0];
      const totalTx = pickSeries(payload, "net.total_tx_bps", "avg")[0];
      const totalOk = totalPanel && bidirChart(totalChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        rx: totalRx ? totalRx.values : [], tx: totalTx ? totalTx.values : [],
        rxLabel: "接收", txLabel: "发送",
      });
      if (totalPanel) totalPanel.hidden = !totalOk;

      const pubSeries = [
        ...pickSeries(payload, "net.public_rx_bps", "avg").map((s) => ({ ...s, label: "公网 ↓ 接收" })),
        ...pickSeries(payload, "net.public_tx_bps", "avg").map((s) => ({ ...s, label: "公网 ↑ 发送" })),
      ];
      const publicOk = publicPanel && lineChart(publicChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: pubSeries,
      });
      if (publicPanel) publicPanel.hidden = !publicOk;

      const ifaceSeries = [
        ...pickSeries(payload, "net.iface_rx_bps", "avg").map((s) => ({ ...s, label: `${s.labels?.iface || s.label} 接收` })),
        ...pickSeries(payload, "net.iface_tx_bps", "avg").map((s) => ({ ...s, label: `${s.labels?.iface || s.label} 发送` })),
      ];
      const ifaceOk = ifacePanel && lineChart(ifaceChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: ifaceSeries,
      });
      if (ifacePanel) ifacePanel.hidden = !ifaceOk;

      const rttSeries = pickSeries(payload, "wan.rtt_ms", "avg").map((s) => ({
        ...s, label: `${s.labels?.line || s.label}${s.labels?.family ? ` ${s.labels.family}` : ""}`,
      }));
      const rttOk = rttPanel && lineChart(rttChart, {
        unit: "ms", timestamps: ts, stepSec: step,
        series: rttSeries,
      });
      if (rttPanel) rttPanel.hidden = !rttOk;
      const lossSeries = pickSeries(payload, "wan.loss_pct", "avg").map((s) => ({
        ...s, label: `${s.labels?.line || s.label}${s.labels?.family ? ` ${s.labels.family}` : ""}`,
      }));
      const lossOk = lossPanel && lineChart(lossChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: lossSeries,
      });
      if (lossPanel) lossPanel.hidden = !lossOk;
      if (wanHistory) wanHistory.hidden = wanPanels.every((p) => p.hidden);
      const visibleHistory = [totalPanel, publicPanel, ifacePanel].filter(Boolean);
      const anyWan = wanHistory && !wanHistory.hidden;
      historyGrid.hidden = visibleHistory.every((p) => p.hidden) && !anyWan;
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const p of [...historyPanels, ...wanPanels]) p.hidden = true;
      if (wanHistory) wanHistory.hidden = true;
      historyGrid.hidden = true;
      errorEl.replaceChildren(pill("crit", `历史加载失败：${err.message || "请求失败"}`, "triangle-alert"));
      errorEl.hidden = false;
    }
  }

  renderLive();
  refreshMonth();
  refreshHistory(false);

  return {
    update() { renderLive(); refreshMonth(); return refreshHistory(true); },
    updateLive() { renderLive(); },
    destroy() { destroyed = true; gen += 1; },
  };
}
