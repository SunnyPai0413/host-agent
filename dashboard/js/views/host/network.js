// Host detail · Network tab: addresses, traffic, interfaces, WAN links and history.

import { adaptNetwork } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtInt, fmtMbps, fmtMs, fmtNum, fmtPct, fmtRate, isNum,
} from "../../core/format.js";
import { monthPublicTraffic, pickSeries } from "../../core/history.js";
import {
  chip, emptyBlock, missing, panel, pill, tile, tiles,
} from "../../ui/components.js";
import { bidirChart, lineChart } from "../../ui/charts.js";

function familyCell(fam) {
  if (!fam) return missing({ note: false });
  const parts = [fam.state || "unknown"];
  if (isNum(fam.rttMs)) parts.push(fmtMs(fam.rttMs));
  if (isNum(fam.lossPct)) parts.push(fmtPct(fam.lossPct));
  return parts.join(" · ");
}

function interfaceTable(net) {
  if (!net.interfaces.length) return emptyBlock("未发现网络接口数据");
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "接口"), h("th", null, "链路状态"), h("th", null, "出口"),
        h("th", null, "地址"), h("th", { class: "r" }, "接收 / 发送"), h("th", { class: "r" }, "PPS (收/发)"),
        h("th", { class: "r" }, "错包 / 丢包"), h("th", { class: "r" }, "协商速率"), h("th", null, "驱动 / MAC"),
      )),
      h("tbody", null, ...net.interfaces.map((iface) => {
        const stateText = iface.oper || (iface.live ? "live" : null);
        const statePill = stateText
          ? (stateText === "up" || stateText === "live" ? pill("ok", stateText) : pill("warn", stateText))
          : missing({ note: false });
        const hasRates = isNum(iface.rxBps) || isNum(iface.txBps);
        return h("tr", null,
          h("td", { class: "mono" }, iface.name),
          h("td", null, statePill),
          h("td", null, iface.isPublic ? chip("公网出口") : "—"),
          h("td", { class: "small mono" }, iface.addresses.length
            ? iface.addresses.map((a) => `${a.local}/${a.prefixlen}`).join(", ")
            : missing({ note: false })),
          h("td", { class: "r num" }, hasRates ? `↓ ${fmtRate(iface.rxBps)} · ↑ ${fmtRate(iface.txBps)}` : missing({ note: false })),
          h("td", { class: "r num" }, isNum(iface.rxPps) || isNum(iface.txPps) ? `${fmtNum(iface.rxPps, 0)} / ${fmtNum(iface.txPps, 0)}` : missing({ note: false })),
          h("td", { class: "r num" }, isNum(iface.errorsDelta) || isNum(iface.dropsDelta) ? `${fmtInt(iface.errorsDelta)} / ${fmtInt(iface.dropsDelta)}` : missing({ note: false })),
          h("td", { class: "r num" }, isNum(iface.speedMbps) ? fmtMbps(iface.speedMbps) : missing({ note: false })),
          h("td", null, h("div", { class: "small" }, iface.driver || "—"), h("div", { class: "mono small muted" }, iface.mac || "")),
        );
      })),
    ));
}

function wanTable(wan) {
  if (!wan.lines.length) return emptyBlock("暂无 Multi-WAN 线路数据");
  const activeNames = new Set(Object.values(wan.active || {}).filter(Boolean));
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "线路"), h("th", null, "接口 / 运营商"), h("th", null, "载波"),
        h("th", null, "IPv4"), h("th", null, "IPv6"), h("th", null, "IPv6 PD 前缀"),
      )),
      h("tbody", null, ...wan.lines.map((line) => h(
        "tr", null,
        h("td", null, h("strong", { class: "mono" }, line.name), activeNames.has(line.name) ? h("span", { class: "ml-2" }, chip("活动")) : null),
        h("td", null, h("div", { class: "mono small" }, line.interface || "—"), h("div", { class: "small muted" }, line.provider || "")),
        h("td", null, line.carrier ? pill("ok", "有载波") : pill("crit", "无载波")),
        h("td", { class: "small" }, familyCell(line.v4)),
        h("td", { class: "small" }, familyCell(line.v6)),
        h("td", { class: "mono small" }, line.pd.length ? line.pd.join(", ") : "—"),
      ))),
    ));
}

function tunnelsTable(tunnels) {
  if (!tunnels.length) return emptyBlock("未发现 WireGuard / Tailscale 或其他隧道接口");
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "类型"), h("th", null, "名称 / 接口"), h("th", null, "对端 / 端点"),
        h("th", null, "状态"), h("th", null, "最近握手"), h("th", { class: "r" }, "收发流量"),
      )),
      h("tbody", null, ...tunnels.map((t) => h(
        "tr", null,
        h("td", null, chip(t.type)),
        h("td", null, h("strong", { class: "mono" }, t.name), t.interface && t.interface !== t.name ? h("div", { class: "small muted mono" }, t.interface) : null),
        h("td", { class: "small mono" }, [t.peer, t.endpoint].filter(Boolean).join(" · ") || "—"),
        h("td", null, /online|connected|active/i.test(String(t.state)) ? pill("ok", t.state) : /down|offline|failed/i.test(String(t.state)) ? pill("crit", t.state) : pill("", t.state || "unknown")),
        h("td", { class: "small" }, t.lastHandshake ? fmtDateTime(t.lastHandshake) : "—"),
        h("td", { class: "r num" }, isNum(t.rxBytes) || isNum(t.txBytes) ? `↓ ${fmtBytes(t.rxBytes)} · ↑ ${fmtBytes(t.txBytes)}` : "—"),
      ))),
    ));
}

function routeSummary(routes) {
  const defaults = [...(routes.default4 || []), ...(routes.default6 || [])];
  const rules = [...(routes.rules4 || []), ...(routes.rules6 || [])];
  const defaultTable = defaults.length
    ? h("div", { class: "table-wrap glass-inset" },
      h("table", { class: "table" },
        h("thead", null, h("tr", null,
          h("th", null, "族"), h("th", null, "目标"), h("th", null, "网关 / 出口"),
          h("th", null, "设备"), h("th", null, "表"), h("th", null, "协议 / 度量"),
        )),
        h("tbody", null, ...defaults.map((r) => h(
          "tr", null,
          h("td", null, chip(r.dst === "default" && routes.default6?.includes(r) ? "IPv6" : (routes.default6?.includes(r) ? "IPv6" : "IPv4"))),
          h("td", { class: "mono small" }, r.dst),
          h("td", { class: "mono small" }, r.gateway || r.prefsrc || "—"),
          h("td", { class: "mono small" }, r.dev || "—"),
          h("td", { class: "mono small" }, r.table != null ? String(r.table) : "—"),
          h("td", { class: "small" }, [r.protocol, isNum(r.metric) ? `metric ${r.metric}` : null].filter(Boolean).join(" · ") || "—"),
        ))),
      ))
    : emptyBlock("未发现默认路由");
  const ruleTable = rules.length
    ? h("div", { class: "table-wrap glass-inset" },
      h("table", { class: "table" },
        h("thead", null, h("tr", null,
          h("th", { class: "r" }, "优先级"), h("th", null, "源 / 目标"), h("th", null, "动作"),
          h("th", null, "表"), h("th", null, "fwmark"), h("th", null, "设备"),
        )),
        h("tbody", null, ...rules.map((r) => h(
          "tr", null,
          h("td", { class: "r num" }, isNum(r.priority) ? String(r.priority) : "—"),
          h("td", { class: "mono small" }, [r.src, r.dst].filter(Boolean).join(" → ") || "—"),
          h("td", { class: "small" }, r.action || "—"),
          h("td", { class: "mono small" }, r.table != null ? String(r.table) : "—"),
          h("td", { class: "mono small" }, r.fwmark || "—"),
          h("td", { class: "mono small" }, r.dev || r.iif || r.oif || "—"),
        ))),
      ))
    : emptyBlock("未发现策略路由规则");
  return h("div", { class: "stack" },
    h("div", { class: "role-sub" }, h("h4", null, "默认路由"), defaultTable),
    h("div", { class: "role-sub" }, h("h4", null, "策略路由规则"), ruleTable),
  );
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
  const wanHistory = h("div", { class: "charts-grid span-2" },
    panel("WAN RTT 趋势", { iconName: "activity", className: "chart-panel" }, rttChart),
    panel("WAN 丢包率趋势", { iconName: "activity", className: "chart-panel" }, lossChart),
  );
  const historyGrid = h("div", { class: "charts-grid" },
    panel("网络总吞吐（双向）", { iconName: "network", className: "chart-panel" }, totalChart),
    panel("公网出口吞吐", { iconName: "globe", className: "chart-panel" }, publicChart),
    panel("分接口吞吐对比", { iconName: "network", className: "chart-panel span-2" }, ifaceChart),
    wanHistory,
  );
  container.replaceChildren(live, historyGrid);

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
    const model = getModel();
    const net = adaptNetwork(getCur(), getInv());
    const roles = model.roles || [];
    const hasGateway = roles.includes("gateway") || Boolean(net.wan);
    wanHistory.hidden = !hasGateway;

    const pd = [];
    if (net.wan) for (const line of net.wan.lines) for (const p of line.pd) if (p && !pd.includes(p)) pd.push(p);

    const addresses = panel("地址信息", { iconName: "globe" },
      tiles(
        tile({
          label: "公网 IPv4",
          value: net.publicIpv4 || (net.publicIpv4All.length ? net.publicIpv4All.join(", ") : null),
          miss: { kind: "unavailable", note: "未检测到公网 IPv4" },
        }),
        tile({
          label: "公网 IPv6",
          value: net.publicIpv6 || (net.publicIpv6All.length ? net.publicIpv6All.join(", ") : null),
          miss: { kind: "unavailable", note: "未检测到公网 IPv6" },
        }),
        tile({
          label: "内网 IP",
          value: net.lanIps.length ? net.lanIps.join(", ") : null,
          miss: { kind: "unavailable", note: "未检测到内网地址" },
        }),
        tile({
          label: "Tailscale IP",
          value: net.tailscaleIps.length ? net.tailscaleIps.join(", ") : null,
          miss: { kind: "unavailable", note: "未检测到 Tailscale 地址" },
        }),
        tile({
          label: "Multi-WAN IPv6 PD 前缀",
          value: pd.length ? pd.join(", ") : null,
          miss: { kind: "unavailable", note: "无 Multi-WAN PD 数据" },
        }),
      ));

    const monthTiles = tiles(
      tile({
        label: "当月公网累计接收",
        value: month && isNum(month.rxBytes) ? fmtBytes(month.rxBytes) : null,
        sub: month && month.since ? `统计区间：${fmtDateTime(month.since * 1000)} → ${fmtDateTime(month.until * 1000)}` : null,
        miss: { kind: "unavailable", note: monthLoading ? "正在统计…" : "暂无当月累计数据" },
      }),
      tile({
        label: "当月公网累计发送",
        value: month && isNum(month.txBytes) ? fmtBytes(month.txBytes) : null,
        miss: { kind: "unavailable", note: monthLoading ? "正在统计…" : "暂无当月累计数据" },
      }),
      tile({
        label: "实时总吞吐",
        value: isNum(net.totalRxBps) || isNum(net.totalTxBps) ? `↓ ${fmtRate(net.totalRxBps)} · ↑ ${fmtRate(net.totalTxBps)}` : null,
        stale: net.stale ? "采样超时" : null,
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
      tile({
        label: "公网实时吞吐",
        value: isNum(net.publicRxBps) || isNum(net.publicTxBps) ? `↓ ${fmtRate(net.publicRxBps)} · ↑ ${fmtRate(net.publicTxBps)}` : null,
        miss: { kind: "unavailable", note: "暂无公网出口样本" },
      }),
    );

    const panels = [
      addresses,
      panel("公网累计流量与吞吐", { iconName: "arrow-left-right" }, monthTiles),
      panel("网络接口", { iconName: "network", sub: `${net.interfaces.length} 个接口` }, interfaceTable(net)),
      panel("隧道连接状态", { iconName: "git-branch", sub: `${net.tunnels.length} 条隧道` }, tunnelsTable(net.tunnels)),
      panel("默认路由与策略路由", { iconName: "git-branch" }, routeSummary(net.routes)),
    ];
    if (net.wan) {
      const active = net.wan.active || {};
      panels.push(panel(
        "WAN 链路状态（Multi-WAN）",
        { iconName: "activity", sub: `活动：IPv4 ${active.ipv4 || "—"} · IPv6 ${active.ipv6 || "—"}` },
        wanTable(net.wan),
      ));
    } else if (hasGateway) {
      panels.push(panel("WAN 链路状态（Multi-WAN）", { iconName: "activity" },
        emptyBlock("未配置 Multi-WAN 状态文件或暂无数据")));
    }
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

      const totalRx = pickSeries(payload, "net.total_rx_bps", "avg")[0];
      const totalTx = pickSeries(payload, "net.total_tx_bps", "avg")[0];
      bidirChart(totalChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        rx: totalRx ? totalRx.values : [], tx: totalTx ? totalTx.values : [],
        rxLabel: "接收", txLabel: "发送",
        empty: { text: "该时间范围暂无总吞吐数据" },
      });

      const pubSeries = [
        ...pickSeries(payload, "net.public_rx_bps", "avg").map((s) => ({ ...s, label: "公网 ↓ 接收" })),
        ...pickSeries(payload, "net.public_tx_bps", "avg").map((s) => ({ ...s, label: "公网 ↑ 发送" })),
      ];
      lineChart(publicChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: pubSeries,
        empty: { text: "该时间范围暂无公网出口数据" },
      });

      const ifaceSeries = [
        ...pickSeries(payload, "net.iface_rx_bps", "avg").map((s) => ({ ...s, label: `${s.labels?.iface || s.label} 接收` })),
        ...pickSeries(payload, "net.iface_tx_bps", "avg").map((s) => ({ ...s, label: `${s.labels?.iface || s.label} 发送` })),
      ];
      lineChart(ifaceChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: ifaceSeries,
        empty: { text: "该时间范围暂无分接口吞吐数据" },
      });

      const rttSeries = pickSeries(payload, "wan.rtt_ms", "avg").map((s) => ({
        ...s, label: `${s.labels?.line || s.label}${s.labels?.family ? ` ${s.labels.family}` : ""}`,
      }));
      lineChart(rttChart, {
        unit: "ms", timestamps: ts, stepSec: step,
        series: rttSeries,
        empty: { text: "该时间范围暂无 WAN RTT 数据" },
      });
      const lossSeries = pickSeries(payload, "wan.loss_pct", "avg").map((s) => ({
        ...s, label: `${s.labels?.line || s.label}${s.labels?.family ? ` ${s.labels.family}` : ""}`,
      }));
      lineChart(lossChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: lossSeries,
        empty: { text: "该时间范围暂无 WAN 丢包数据" },
      });
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const target of [totalChart, publicChart, ifaceChart, rttChart, lossChart]) {
        replace(target, h("div", { class: "empty" }, `历史加载失败：${err.message || "请求失败"}`));
      }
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
