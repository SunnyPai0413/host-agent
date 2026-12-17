// 单主机详情视图：实时增量状态、多精度列式历史趋势、按需硬件资产快照与服务/事件流。

import { formatBytes, formatRate } from "../aggregator.js";
import {
  fetchHostCurrent,
  fetchHostEvents,
  fetchHostInventory,
  fetchHostMetrics,
  fetchHostServices,
} from "../api.js";
import { renderColumnarChart } from "../charts.js";

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined && text !== null) el.textContent = String(text);
  return el;
}

const RANGES = [
  { key: "30m", label: "最近 30 分钟 (内存高频)", sec: 1800, res: "raw" },
  { key: "24h", label: "最近 24 小时 (分钟级)", sec: 86400, res: "1m" },
  { key: "7d", label: "最近 7 天 (小时级)", sec: 7 * 86400, res: "1h" },
  { key: "30d", label: "最近 30 天 (小时级)", sec: 30 * 86400, res: "1h" },
  { key: "1y", label: "最近 1 年 (天级)", sec: 365 * 86400, res: "1d" },
];

const CHART_PRESETS = [
  { id: "cpu", title: "CPU 利用率 (%)", metrics: ["cpu.total_pct", "cpu.softirq_pct", "cpu.steal_pct"], agg: "avg" },
  { id: "mem", title: "内存使用率 (%)", metrics: ["mem.used_pct"], agg: "avg" },
  { id: "net", title: "网络吞吐 (B/s)", metrics: ["net.total_rx_bps", "net.total_tx_bps", "net.public_rx_bps", "net.public_tx_bps"], agg: "avg" },
  { id: "disk", title: "磁盘吞吐 (B/s)", metrics: ["disk.total_read_bps", "disk.total_write_bps"], agg: "avg" },
  { id: "temp", title: "温度 (°C)", metrics: ["temp.cpu_c", "temp.gpu_c", "disk.temp_c"], agg: "avg" },
  { id: "wan", title: "WAN RTT (ms) / 丢包 (%)", metrics: ["wan.rtt_ms", "wan.loss_pct"], agg: "avg" },
];

export class HostDetailController {
  constructor(root, { onBack, showToast }) {
    this.root = root;
    this.onBack = onBack;
    this.showToast = showToast;
    this.node = null;
    this.subTab = "realtime"; // realtime | history | inventory | services
    this.rangeKey = "30m";
    this.includeResources = false;
    this.inventoryCache = new Map(); // hostname -> { hash, data }
    this.lastSummaryHash = null;
    this.timerId = null;
  }

  setHost(node, summaryHash = null) {
    this.node = node;
    this.lastSummaryHash = summaryHash;
    this.stopPolling();
    this.renderShell();
    this.loadActiveSubTab();
    this.startPolling();
  }

  stopPolling() {
    if (this.timerId) {
      clearInterval(this.timerId);
      this.timerId = null;
    }
  }

  startPolling() {
    this.stopPolling();
    if (!this.node || document.hidden) return;
    if (this.subTab === "realtime") {
      this.timerId = setInterval(() => {
        if (!document.hidden && this.subTab === "realtime") {
          this.loadRealtime();
        }
      }, 3000);
    }
  }

  onVisibilityChange(hidden) {
    if (hidden) {
      this.stopPolling();
    } else if (this.node) {
      this.loadActiveSubTab();
      this.startPolling();
    }
  }

  renderShell() {
    this.root.replaceChildren();
    if (!this.node) {
      this.root.append(makeEl("div", "empty-state", "请在全局概览中选择一台主机查看详情。"));
      return;
    }

    const bar = makeEl("div", "sub-toolbar");
    const backBtn = makeEl("button", "btn", "返回全局概览");
    backBtn.type = "button";
    backBtn.addEventListener("click", () => {
      this.stopPolling();
      this.onBack();
    });
    const title = makeEl("strong", "host-name", `${this.node.hostname}`);
    const domain = makeEl("span", "muted-note", this.node.domain);
    bar.append(backBtn, title, domain);
    this.root.append(bar);

    const tabs = makeEl("div", "sub-tabs");
    const defs = [
      ["realtime", "实时状态"],
      ["history", "历史趋势"],
      ["inventory", "硬件资产"],
      ["services", "服务与事件"],
    ];
    for (const [key, label] of defs) {
      const btn = makeEl("button", `tab-btn ${this.subTab === key ? "active" : ""}`, label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        this.subTab = key;
        this.renderShell();
        this.loadActiveSubTab();
        this.startPolling();
      });
      tabs.append(btn);
    }
    this.root.append(tabs);

    this.bodyEl = makeEl("div", "detail-body");
    this.root.append(this.bodyEl);
  }

  loadActiveSubTab() {
    if (!this.node || !this.bodyEl) return;
    if (this.subTab === "realtime") return this.loadRealtime();
    if (this.subTab === "history") return this.loadHistory();
    if (this.subTab === "inventory") return this.loadInventory();
    if (this.subTab === "services") return this.loadServicesAndEvents();
  }

  async loadRealtime() {
    if (!this.node) return;
    try {
      const { data, latencyMs } = await fetchHostCurrent(this.node);
      if (this.subTab !== "realtime") return;
      const cur = data.current || {};
      this.bodyEl.replaceChildren();

      const metaBar = makeEl(
        "div",
        "muted-note",
        `角色: ${(data.profiles || []).join(", ")} · 分类: ${data.host_class} · 响应: ${latencyMs}ms · 时间: ${new Date(data.ts).toLocaleTimeString("zh-CN", { hour12: false })}`
      );
      this.bodyEl.append(metaBar);

      const grid = makeEl("div", "detail-grid");
      const addSection = (title, kvPairs) => {
        const card = makeEl("div", "panel");
        card.append(makeEl("h3", "sub-title", title));
        const dl = makeEl("dl", "meta-list");
        for (const [k, v] of kvPairs) {
          dl.append(makeEl("dt", "", k), makeEl("dd", "", v === null || v === undefined ? "不可用" : String(v)));
        }
        card.append(dl);
        grid.append(card);
      };

      const cpu = cur.cpu || {};
      const mem = cur.memory || {};
      const pressure = cur.pressure || {};
      const net = cur.network || {};
      const disk = cur.disk || {};
      const temp = cur.temperatures || {};

      addSection("CPU 与负载", [
        ["总利用率", cpu.total_pct !== undefined && cpu.total_pct !== null ? `${cpu.total_pct}%` : null],
        ["逻辑核心", cpu.cores],
        ["SoftIRQ / Steal", `${cpu.softirq_pct ?? "-"}% / ${cpu.steal_pct ?? "-"}%`],
        ["Load (1/5/15)", pressure.load1 !== undefined ? `${pressure.load1} / ${pressure.load5} / ${pressure.load15}` : null],
        ["PSI (CPU/Mem/IO)", `${pressure.psi_cpu_some_pct ?? "-"}% / ${pressure.psi_mem_some_pct ?? "-"}% / ${pressure.psi_io_some_pct ?? "-"}%`],
      ]);

      addSection("内存与温度", [
        ["已用 / 总内存", mem.total_bytes ? `${formatBytes(mem.used_bytes)} / ${formatBytes(mem.total_bytes)} (${mem.used_pct}%)` : null],
        ["Swap 已用", mem.swap_total_bytes !== undefined ? `${formatBytes(mem.swap_used_bytes)} / ${formatBytes(mem.swap_total_bytes)}` : null],
        ["CPU 温度", temp.cpu_c !== undefined && temp.cpu_c !== null ? `${temp.cpu_c} °C` : null],
        ["最高传感器温度", temp.max_c !== undefined && temp.max_c !== null ? `${temp.max_c} °C` : null],
      ]);

      addSection("网络与磁盘吞吐", [
        ["总网络吞吐", net.total_rx_bps !== undefined ? `↓ ${formatRate(net.total_rx_bps)} · ↑ ${formatRate(net.total_tx_bps)}` : null],
        ["公网出口吞吐", net.public_rx_bps !== undefined && net.public_rx_bps !== null ? `↓ ${formatRate(net.public_rx_bps)} · ↑ ${formatRate(net.public_tx_bps)}` : null],
        ["总磁盘读写", disk.total_read_bps !== undefined ? `R ${formatRate(disk.total_read_bps)} · W ${formatRate(disk.total_write_bps)}` : null],
      ]);

      // 角色专项卡片（按实际采集内容动态展示）
      for (const roleKey of ["gateway", "storage", "compute", "proxy", "desktop", "iot"]) {
        if (cur[roleKey]) {
          const card = makeEl("div", "panel");
          card.append(makeEl("h3", "sub-title", `角色专项：${roleKey.toUpperCase()}`));
          card.append(makeEl("pre", "code-block", JSON.stringify(cur[roleKey], null, 2)));
          grid.append(card);
        }
      }
      this.bodyEl.append(grid);

      // 物理磁盘详细指标（含修正后的 await / util / queue_depth）
      if (disk.devices && Object.keys(disk.devices).length > 0) {
        const panel = makeEl("section", "panel");
        panel.append(makeEl("h3", "sub-title", "物理磁盘实时 I/O（修正口径：await / util% / 队列深度）"));
        const tbl = makeEl("table", "data-table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of ["设备", "读吞吐", "写吞吐", "读/写 IOPS", "平均延迟 (await)", "繁忙度 (util%)", "平均队列深度"]) {
          hr.append(makeEl("th", "", h));
        }
        thead.append(hr);
        tbl.append(thead);
        const tb = document.createElement("tbody");
        for (const [dev, d] of Object.entries(disk.devices)) {
          const tr = document.createElement("tr");
          tr.append(
            makeEl("td", "mono", dev),
            makeEl("td", "mono", formatRate(d.read_bps)),
            makeEl("td", "mono", formatRate(d.write_bps)),
            makeEl("td", "mono", `${d.read_iops} / ${d.write_iops}`),
            makeEl("td", "mono", d.await_ms !== null ? `${d.await_ms} ms` : "-"),
            makeEl("td", "mono", `${d.util_pct}%`),
            makeEl("td", "mono", String(d.queue_depth))
          );
          tb.append(tr);
        }
        tbl.append(tb);
        panel.append(tbl);
        this.bodyEl.append(panel);
      }
    } catch (err) {
      this.bodyEl.replaceChildren(makeEl("div", "empty-state", `拉取实时状态失败：${err.message}`));
    }
  }

  async loadHistory() {
    if (!this.node) return;
    this.bodyEl.replaceChildren();
    const bar = makeEl("div", "sub-toolbar");
    for (const r of RANGES) {
      const btn = makeEl("button", `btn ${this.rangeKey === r.key ? "btn-primary" : ""}`, r.label);
      btn.type = "button";
      btn.addEventListener("click", () => {
        this.rangeKey = r.key;
        this.loadHistory();
      });
      bar.append(btn);
    }
    this.bodyEl.append(bar);

    const range = RANGES.find((r) => r.key === this.rangeKey) || RANGES[0];
    const now = Math.floor(Date.now() / 1000);
    const start = now - range.sec;

    const chartsGrid = makeEl("div", "charts-grid");
    this.bodyEl.append(chartsGrid);

    const jobs = CHART_PRESETS.map(async (preset) => {
      const box = makeEl("div", "panel chart-box");
      box.append(makeEl("div", "empty-state", `加载 ${preset.title}...`));
      chartsGrid.append(box);
      try {
        const data = await fetchHostMetrics(this.node, {
          metrics: preset.metrics,
          start,
          end: now,
          resolution: range.res,
          aggs: "min,max,avg,sum",
        });
        if (this.subTab !== "history") return;
        renderColumnarChart(box, data, { title: preset.title, preferredAgg: preset.agg });
      } catch (err) {
        box.replaceChildren(makeEl("div", "empty-state", `${preset.title} 加载失败：${err.message}`));
      }
    });
    await Promise.allSettled(jobs);
  }

  async loadInventory() {
    if (!this.node) return;
    this.bodyEl.replaceChildren(makeEl("div", "empty-state", "正在加载硬件资产快照..."));
    try {
      const cached = this.inventoryCache.get(this.node.hostname);
      let data;
      if (cached && this.lastSummaryHash && cached.hash === this.lastSummaryHash) {
        data = cached.data;
      } else {
        data = await fetchHostInventory(this.node, { history: true });
        const latestHash = data.latest ? data.latest.content_hash : null;
        this.inventoryCache.set(this.node.hostname, { hash: latestHash, data });
      }
      if (this.subTab !== "inventory") return;
      this.bodyEl.replaceChildren();

      if (!data.latest) {
        this.bodyEl.append(makeEl("div", "empty-state", "尚未生成硬件资产快照（请等待首次采集完成）。"));
        return;
      }

      const hdr = makeEl(
        "div",
        "muted-note",
        `快照时间：${new Date(data.latest.captured_at * 1000).toLocaleString("zh-CN", { hour12: false })} · SHA256: ${data.latest.content_hash.slice(0, 16)}...`
      );
      this.bodyEl.append(hdr);

      const inv = data.latest.inventory || {};
      const grid = makeEl("div", "detail-grid");
      for (const [sec, content] of Object.entries(inv)) {
        if (sec === "hostname" || sec === "host_class" || sec === "profiles") continue;
        const card = makeEl("div", "panel");
        card.append(makeEl("h3", "sub-title", `资产分类：${sec}`));
        card.append(makeEl("pre", "code-block", JSON.stringify(content, null, 2)));
        grid.append(card);
      }
      this.bodyEl.append(grid);

      if (data.history && data.history.length > 0) {
        const hPanel = makeEl("section", "panel");
        hPanel.append(makeEl("h3", "sub-title", "资产变更快照历史"));
        const ul = makeEl("ul", "event-list");
        for (const item of data.history) {
          const li = makeEl(
            "li",
            "",
            `${new Date(item.captured_at * 1000).toLocaleString("zh-CN", { hour12: false })} · ${item.content_hash.slice(0, 12)} · ${(item.changes || []).join(", ")}`
          );
          ul.append(li);
        }
        hPanel.append(ul);
        this.bodyEl.append(hPanel);
      }
    } catch (err) {
      this.bodyEl.replaceChildren(makeEl("div", "empty-state", `读取硬件资产失败：${err.message}`));
    }
  }

  async loadServicesAndEvents() {
    if (!this.node) return;
    this.bodyEl.replaceChildren(makeEl("div", "empty-state", "正在按需加载服务状态与事件流..."));
    try {
      const [svcData, evData] = await Promise.all([
        fetchHostServices(this.node, { includeResources: this.includeResources }),
        fetchHostEvents(this.node, { limit: 100 }),
      ]);
      if (this.subTab !== "services") return;
      this.bodyEl.replaceChildren();

      const ctrl = makeEl("div", "sub-toolbar");
      const label = makeEl("label", "auto-refresh");
      const cb = document.createElement("input");
      cb.type = "checkbox";
      cb.checked = this.includeResources;
      cb.addEventListener("change", () => {
        this.includeResources = cb.checked;
        this.loadServicesAndEvents();
      });
      label.append(cb, makeEl("span", "", "按需加载 systemd cgroup CPU/内存/IO 占用"));
      ctrl.append(label);
      this.bodyEl.append(ctrl);

      // systemd 单元表
      const svcPanel = makeEl("section", "panel");
      svcPanel.append(makeEl("h3", "sub-title", "systemd 服务状态"));
      const units = (svcData.systemd && svcData.systemd.units) || [];
      if (units.length === 0) {
        svcPanel.append(makeEl("div", "empty-state", "暂无已采集的服务单元"));
      } else {
        const tbl = makeEl("table", "data-table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of ["Unit", "Active / Sub", "Result", "重启次数", "退出码", "内存占用"]) {
          hr.append(makeEl("th", "", h));
        }
        thead.append(hr);
        tbl.append(thead);
        const tb = document.createElement("tbody");
        for (const u of units) {
          const tr = document.createElement("tr");
          tr.append(
            makeEl("td", "mono", u.unit),
            makeEl("td", "", `${u.active_state} (${u.sub_state})`),
            makeEl("td", "mono", u.result || "-"),
            makeEl("td", "mono", String(u.restarts ?? 0)),
            makeEl("td", "mono", String(u.exit_code ?? 0)),
            makeEl("td", "mono", u.resources ? formatBytes(u.resources.memory_bytes) : "按需加载")
          );
          tb.append(tr);
        }
        tbl.append(tb);
        svcPanel.append(tbl);
      }
      this.bodyEl.append(svcPanel);

      // 事件流
      const evPanel = makeEl("section", "panel");
      evPanel.append(makeEl("h3", "sub-title", `主机事件流（最近 ${evData.count || 0} 条）`));
      const events = evData.events || [];
      if (events.length === 0) {
        evPanel.append(makeEl("div", "empty-state", "暂无变更或异常事件"));
      } else {
        const tbl = makeEl("table", "data-table");
        const thead = document.createElement("thead");
        const hr = document.createElement("tr");
        for (const h of ["时间", "级别", "分类", "来源", "消息"]) {
          hr.append(makeEl("th", "", h));
        }
        thead.append(hr);
        tbl.append(thead);
        const tb = document.createElement("tbody");
        for (const ev of events) {
          const tr = document.createElement("tr");
          const sevCls = ev.severity === "error" ? "status-err" : (ev.severity === "warn" ? "status-warn" : "status-ok");
          const sevTd = document.createElement("td");
          sevTd.append(makeEl("span", `status-pill ${sevCls}`, ev.severity));
          tr.append(
            makeEl("td", "mono", new Date(ev.ts * 1000).toLocaleString("zh-CN", { hour12: false })),
            sevTd,
            makeEl("td", "mono", ev.category),
            makeEl("td", "mono", ev.source),
            makeEl("td", "", ev.message)
          );
          tb.append(tr);
        }
        tbl.append(tb);
        evPanel.append(tbl);
      }
      this.bodyEl.append(evPanel);
    } catch (err) {
      this.bodyEl.replaceChildren(makeEl("div", "empty-state", `读取服务与事件失败：${err.message}`));
    }
  }
}
