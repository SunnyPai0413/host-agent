// 全局概览视图：10s 并发汇总 + 物理/虚拟口径切换 + 主机清单（点击进入单主机详情）。

import { aggregateClusterSummaries, formatBytes, formatRate, formatUptime } from "../aggregator.js";

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

export function renderOverview(root, { nodes, summaryMap, scope, showDcg = false, onScopeChange, onSelectHost }) {
  root.replaceChildren();

  const results = nodes.map((node) => summaryMap.get(node.hostname) || { node, ok: false, summary: null, error: "等待中" });
  const agg = aggregateClusterSummaries(results, scope);

  // 口径选择器（明确区分物理/独立去重资源与本地 VM）
  const toolbar = makeEl("div", "sub-toolbar");
  const scopeLabel = makeEl("span", "muted-note", "跨主机汇总口径：");
  const select = makeEl("select", "select-input");
  const scopes = [
    ["dedup", "物理与独立节点（排除重复本地 VM）"],
    ["all", "全部在线节点（含本地 VM）"],
    ["bare-metal", "仅物理裸机 (bare-metal)"],
    ["cloud-vps", "仅云端 VPS (cloud-vps)"],
    ["local-vm", "仅本地 VM (local-vm)"],
    ["iot", "仅 IoT 节点"],
    ["workstation", "仅工作站 (workstation)"],
  ];
  for (const [val, label] of scopes) {
    const opt = document.createElement("option");
    opt.value = val;
    opt.textContent = label;
    if (val === scope) opt.selected = true;
    select.append(opt);
  }
  select.addEventListener("change", () => onScopeChange(select.value));

  const scopeHint = makeEl(
    "span",
    "muted-note",
    agg.excludedVmCount > 0
      ? `已纳入 ${agg.includedResourceNodes} 台，排除 ${agg.excludedVmCount} 台本地 VM 防资源重复计数`
      : `当前统计 ${agg.includedResourceNodes} 台在线节点`
  );
  toolbar.append(scopeLabel, select, scopeHint);
  root.append(toolbar);

  // 全局指标卡片（严格对应规划第 10 节）
  const grid = makeEl("section", "summary-grid");
  const cards = [
    {
      label: "在线主机",
      value: `${agg.onlineCount} / ${agg.totalNodes}`,
      cls: agg.offlineHosts.length > 0 ? "stat-warn" : "stat-ok",
      sub: agg.offlineHosts.length > 0 ? `离线: ${agg.offlineHosts.join(", ")}` : "全部在线",
    },
    {
      label: "集群 CPU（核心加权）",
      value: agg.cpuPct !== null ? `${agg.cpuPct.toFixed(1)}%` : "-",
      cls: "",
      sub: `总逻辑核: ${agg.cpuCores || "-"}${agg.missingCpu ? ` · 缺失 ${agg.missingCpu}` : ""}`,
    },
    {
      label: "集群内存利用率",
      value: agg.memPct !== null ? `${agg.memPct.toFixed(1)}%` : "-",
      cls: "",
      sub: `${formatBytes(agg.memUsedBytes)} / ${formatBytes(agg.memTotalBytes)}`,
    },
    {
      label: "去重有效存储",
      value: agg.storagePct !== null ? `${agg.storagePct.toFixed(1)}%` : "-",
      cls: "",
      sub: `${formatBytes(agg.storageUsedBytes)} / ${formatBytes(agg.storageEffectiveBytes)}`,
    },
    {
      label: "指定公网出口流量",
      value: agg.publicRxBps !== null ? `↓ ${formatRate(agg.publicRxBps)}` : "-",
      cls: "",
      sub: agg.publicTxBps !== null ? `↑ ${formatRate(agg.publicTxBps)} (${agg.publicEgressNodes} 出口节点)` : "暂无公网出口样本",
    },
    {
      label: "最高硬件温度",
      value: agg.maxTempC !== null ? `${agg.maxTempC.toFixed(1)} °C` : "-",
      cls: agg.maxTempC !== null && agg.maxTempC >= 80 ? "stat-warn" : "",
      sub: agg.maxTempHost || "无可用温度传感器",
    },
    {
      label: "最低 SSD 剩余寿命",
      value: agg.minSsdLifePct !== null ? `${agg.minSsdLifePct.toFixed(0)}%` : "-",
      cls: agg.minSsdLifePct !== null && agg.minSsdLifePct <= 20 ? "stat-warn" : "",
      sub: agg.minSsdHost || "待 SMART/NVMe 采样",
    },
    {
      label: "服务健康（正常 / 异常）",
      value: `${agg.servicesOk} / ${agg.servicesFailed}`,
      cls: agg.servicesFailed > 0 ? "stat-danger" : "stat-ok",
      sub: showDcg ? `DCG 待审批 ${agg.dcgPending} · 有效 ${agg.dcgActive}` : "跨在线节点汇总",
    },
  ];

  for (const c of cards) {
    const card = makeEl("div", "stat-card");
    card.append(
      makeEl("span", "stat-label", c.label),
      makeEl("strong", `stat-value ${c.cls}`, c.value),
      makeEl("span", "stat-sub", c.sub)
    );
    grid.append(card);
  }
  root.append(grid);

  // 主机状态明细表
  const panel = makeEl("section", "panel");
  const ph = makeEl("div", "panel-header");
  ph.append(makeEl("h2", "", "受管主机实时概览（点击进入单机详情与历史趋势）"), makeEl("span", "badge", nodes.length));
  panel.append(ph);

  const tableWrap = makeEl("div", "table-wrap");
  const table = makeEl("table", "data-table");
  const thead = document.createElement("thead");
  const hrow = document.createElement("tr");
  for (const h of ["主机", "角色 / 分类", "状态", "CPU", "内存", "存储", "公网 / 总吞吐", "温度", "服务 / 部署", "操作"]) {
    hrow.append(makeEl("th", "", h));
  }
  thead.append(hrow);
  table.append(thead);

  const tbody = document.createElement("tbody");
  for (const r of results) {
    const tr = document.createElement("tr");
    const s = r.summary;

    const hostTd = document.createElement("td");
    const linkBtn = makeEl("button", "link-btn host-name", r.node.hostname);
    linkBtn.type = "button";
    linkBtn.addEventListener("click", () => onSelectHost(r.node.hostname));
    hostTd.append(linkBtn);
    tr.append(hostTd);

    const roleTd = document.createElement("td");
    if (s) {
      roleTd.append(
        makeEl("span", "tag", (s.profiles || []).filter((p) => p !== "common").join("+") || "common"),
        document.createTextNode(" "),
        makeEl("span", "muted-note", s.host_class || "")
      );
    } else {
      roleTd.textContent = "-";
    }
    tr.append(roleTd);

    const stTd = document.createElement("td");
    if (r.ok && s) {
      stTd.append(makeEl("span", "status-pill status-ok", `在线 · ${r.latencyMs}ms · up ${formatUptime(s.uptime_sec)}`));
    } else {
      stTd.append(makeEl("span", "status-pill status-err", r.error || "离线"));
    }
    tr.append(stTd);

    tr.append(makeEl("td", "mono", s && s.cpu_pct !== null ? `${s.cpu_pct.toFixed(1)}% (${s.cpu_cores || "-"}c)` : "-"));
    tr.append(makeEl("td", "mono", s && s.mem_used_pct !== null ? `${s.mem_used_pct.toFixed(1)}% (${formatBytes(s.mem_used_bytes)})` : "-"));
    tr.append(
      makeEl(
        "td",
        "mono",
        s && s.storage_effective_bytes
          ? `${((s.storage_used_bytes / s.storage_effective_bytes) * 100).toFixed(1)}% (${formatBytes(s.storage_effective_bytes)})`
          : "-"
      )
    );

    const netTxt = s
      ? (s.public_rx_bps !== null
        ? `WAN ↓${formatRate(s.public_rx_bps)} ↑${formatRate(s.public_tx_bps)}`
        : (s.total_rx_bps !== null ? `↓${formatRate(s.total_rx_bps)} ↑${formatRate(s.total_tx_bps)}` : "-"))
      : "-";
    tr.append(makeEl("td", "mono", netTxt));
    tr.append(makeEl("td", "mono", s && s.max_temp_c !== null ? `${s.max_temp_c.toFixed(1)}°C` : "-"));

    const svcTxt = s
      ? `${s.services_ok ?? "-"}/${s.services_failed ?? "-"}${s.deployment_status ? ` · ${s.deployment_status}` : ""}`
      : "-";
    tr.append(makeEl("td", "mono", svcTxt));

    const actTd = document.createElement("td");
    const detailBtn = makeEl("button", "btn", "详情");
    detailBtn.type = "button";
    detailBtn.addEventListener("click", () => onSelectHost(r.node.hostname));
    actTd.append(detailBtn);
    tr.append(actTd);

    tbody.append(tr);
  }
  table.append(tbody);
  tableWrap.append(table);
  panel.append(tableWrap);
  root.append(panel);
}
