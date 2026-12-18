// Host detail · Overview tab: all host-level history charts.

import { h } from "../../core/dom.js";
import { isNum } from "../../core/format.js";
import {
  bucketCells, bidirChart, lineChart, timelineChart,
} from "../../ui/charts.js";
import { hasAnyValue, pickSeries, rangeOf, stepOf } from "../../core/history.js";
import { getObservations } from "../../core/observations.js";
import { panel, pill } from "../../ui/components.js";

function chartPanel(title, iconName, sub) {
  const host = h("div", { class: "chart-host" });
  const panelEl = panel(title, { iconName, sub, className: "chart-panel" }, host);
  return { panelEl, host };
}

function seriesLabel(s) {
  return s.labels?.pool || s.labels?.mount || s.label;
}

export function mount(container, hostCtx) {
  const { prefs, loadHistory } = hostCtx;
  let destroyed = false;
  let gen = 0;

  const memory = chartPanel("内存使用率趋势", "memory-stick");
  const storage = chartPanel("存储容量变化趋势", "database");
  const disk = chartPanel("磁盘读写速率趋势", "hard-drive");
  const netHost = h("div", { class: "chart-host" });
  const pubHost = h("div", { class: "chart-host" });
  const netStack = h("div", { class: "chart-stack" }, netHost, pubHost);
  const netPanelEl = panel("网络吞吐趋势", { iconName: "network", className: "chart-panel" }, netStack);
  const temp = chartPanel("设备温度趋势", "thermometer");

  const coverageHost = h("div", { class: "chart-host" });
  const coverageNote = h("div", { class: "section-note" },
    "主机在线状态来自当前浏览器实际连接观测（localStorage），未观测时段保持未知；采集间断不等同于主机离线。");
  const coveragePanel = panel("主机在线 / 采集覆盖时间线", { iconName: "activity", className: "chart-panel span-2" }, coverageHost, coverageNote);

  const serviceHost = h("div", { class: "chart-host" });
  const servicePanel = panel("服务异常时间线", { iconName: "activity", className: "chart-panel span-2" }, serviceHost);

  const chartPanels = [memory.panelEl, storage.panelEl, disk.panelEl, netPanelEl, temp.panelEl, coveragePanel, servicePanel];
  for (const p of chartPanels) p.hidden = true;
  const grid = h(
    "div", { class: "charts-grid", hidden: true },
    ...chartPanels,
  );
  const errorEl = h("div", { class: "section-note", hidden: true });
  container.replaceChildren(errorEl, grid);

  function updateTimelines(payload) {
    const range = rangeOf(prefs.range);
    const nowSec = Math.floor(Date.now() / 1000);
    const t0 = nowSec - range.sec;
    const t1 = nowSec;
    const ts = payload.timestamps || [];
    const step = stepOf(payload);

    const rows = [];
    const obs = getObservations(hostCtx.hostname).filter((o) => o.ts >= t0 && o.ts <= t1);
    if (obs.length) {
      const obsTs = obs.map((o) => o.ts);
      const obsStates = obs.map((o) => (o.ok ? "ok" : "bad"));
      const deltas = [];
      for (let i = 1; i < obsTs.length; i += 1) if (obsTs[i] > obsTs[i - 1]) deltas.push(obsTs[i] - obsTs[i - 1]);
      deltas.sort((a, b) => a - b);
      const obsStep = deltas.length ? deltas[Math.floor(deltas.length / 2)] : 60;
      rows.push({ label: "Dashboard 在线观测", cells: bucketCells(obsTs, obsStates, obsStep, t0, t1) });
    }
    for (const [metric, label] of [
      ["cpu.total_pct", "CPU 采集"],
      ["mem.used_pct", "内存采集"],
      ["net.total_rx_bps", "网络采集"],
    ]) {
      const s = pickSeries(payload, metric, "avg")[0];
      if (!s) continue;
      const states = s.values.map((v) => (isNum(v) ? "ok" : "gap"));
      rows.push({ label, cells: bucketCells(ts, states, step, t0, t1) });
    }
    coveragePanel.hidden = !timelineChart(coverageHost, {
      rows,
      t0,
      t1,
    });

    const up = pickSeries(payload, "service.up_sec", "sum");
    const down = pickSeries(payload, "service.down_sec", "sum");
    const restarts = pickSeries(payload, "service.restarts", "sum");
    const units = new Set();
    for (const list of [up, down, restarts]) for (const s of list) if (s.labels?.unit) units.add(s.labels.unit);
    const byUnit = new Map();
    for (const unit of units) {
      const find = (list) => list.find((s) => s.labels?.unit === unit);
      byUnit.set(unit, { up: find(up), down: find(down), restarts: find(restarts) });
    }
    const svcRows = [...byUnit.entries()].sort(([a], [b]) => a.localeCompare(b)).map(([unit, lists]) => {
      const states = ts.map((_, i) => {
        const downV = lists.down?.values?.[i];
        const upV = lists.up?.values?.[i];
        const restartV = lists.restarts?.values?.[i];
        if (isNum(downV) && downV > 0) return "bad";
        if (isNum(restartV) && restartV > 0) return "warn";
        if (isNum(upV) && upV > 0) return "ok";
        return "gap";
      });
      return { label: unit, cells: bucketCells(ts, states, step, t0, t1) };
    });
    servicePanel.hidden = !timelineChart(serviceHost, {
      rows: svcRows,
      t0,
      t1,
    });
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    const metrics = [
      "mem.used_pct",
      "zfs.pool_used_pct", "fs.used_pct",
      "disk.total_read_bps", "disk.total_write_bps",
      "net.total_rx_bps", "net.total_tx_bps", "net.public_rx_bps", "net.public_tx_bps",
      "temp.cpu_c", "temp.gpu_c", "disk.temp_c",
      "cpu.total_pct",
      "service.up_sec", "service.down_sec", "service.restarts",
    ];
    try {
      const payload = await loadHistory(metrics, "avg,max,min,sum", force);
      if (destroyed || myGen !== gen) return;
      const ts = payload.timestamps || [];
      const step = payload.step_sec || null;

      errorEl.hidden = true;
      errorEl.replaceChildren();
      memory.panelEl.hidden = !lineChart(memory.host, {
        unit: "pct",
        timestamps: ts,
        stepSec: step,
        series: pickSeries(payload, "mem.used_pct", "avg"),
      });

      const storageSeries = [
        ...pickSeries(payload, "zfs.pool_used_pct", "avg").map((s) => ({ ...s, label: `ZFS ${seriesLabel(s)}` })),
        ...pickSeries(payload, "fs.used_pct", "avg").map((s) => ({ ...s, label: `挂载点 ${seriesLabel(s)}` })),
      ];
      storage.panelEl.hidden = !lineChart(storage.host, {
        unit: "pct",
        timestamps: ts,
        stepSec: step,
        series: storageSeries,
      });

      const read = pickSeries(payload, "disk.total_read_bps", "avg")[0];
      const write = pickSeries(payload, "disk.total_write_bps", "avg")[0];
      disk.panelEl.hidden = !bidirChart(disk.host, {
        unit: "bytes/s",
        timestamps: ts,
        stepSec: step,
        rx: read ? read.values : [],
        tx: write ? write.values : [],
        rxLabel: "读取",
        txLabel: "写入",
      });

      const totalRx = pickSeries(payload, "net.total_rx_bps", "avg")[0];
      const totalTx = pickSeries(payload, "net.total_tx_bps", "avg")[0];
      const netOk = bidirChart(netHost, {
        unit: "bytes/s",
        timestamps: ts,
        stepSec: step,
        rx: totalRx ? totalRx.values : [],
        tx: totalTx ? totalTx.values : [],
        rxLabel: "接收",
        txLabel: "发送",
      });
      const pubSeries = [
        ...pickSeries(payload, "net.public_rx_bps", "avg").map((s) => ({ ...s, label: "公网 ↓ 接收" })),
        ...pickSeries(payload, "net.public_tx_bps", "avg").map((s) => ({ ...s, label: "公网 ↑ 发送" })),
      ];
      const pubOk = pubSeries.length > 0 && hasAnyValue(pubSeries)
        && lineChart(pubHost, {
          unit: "bytes/s",
          timestamps: ts,
          stepSec: step,
          series: pubSeries,
          height: 160,
        });
      pubHost.hidden = !pubOk;
      netPanelEl.hidden = !netOk && !pubOk;

      const tempSeries = [
        ...pickSeries(payload, "temp.cpu_c", "avg").map((s) => ({ ...s, label: "CPU" })),
        ...pickSeries(payload, "temp.gpu_c", "avg").map((s) => ({ ...s, label: "GPU" })),
        ...pickSeries(payload, "disk.temp_c", "avg").map((s) => ({ ...s, label: `磁盘 ${s.labels?.disk || s.labels?.dev || s.label}` })),
      ];
      temp.panelEl.hidden = !lineChart(temp.host, {
        unit: "c",
        timestamps: ts,
        stepSec: step,
        series: tempSeries,
      });

      updateTimelines(payload);
      grid.hidden = chartPanels.every((p) => p.hidden);
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const p of chartPanels) p.hidden = true;
      grid.hidden = true;
      errorEl.replaceChildren(pill("crit", `历史加载失败：${err.message || "请求失败"}`, "triangle-alert"));
      errorEl.hidden = false;
    }
  }

  refreshHistory(false);

  return {
    update() { return refreshHistory(true); },
    updateLive() { /* history-only tab */ },
    destroy() { destroyed = true; gen += 1; },
  };
}
