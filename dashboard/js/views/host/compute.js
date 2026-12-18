// Host detail · Compute tab: CPU, load/PSI, memory, temperatures, GPU and history.

import { adaptCompute } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtInt, fmtNum, fmtPct, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { levelHigh, THRESHOLDS } from "../../core/status.js";
import {
  dataTable, panel, pill, tile, tiles,
} from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

function levelOf(v, thr) {
  const l = levelHigh(v, thr);
  return l === "warn" || l === "crit" ? l : null;
}

function sensorTable(sensors) {
  if (!sensors.length) return null;
  return dataTable([
    { label: "芯片", className: "mono small", value: (s) => s.chip || null },
    { label: "传感器", value: (s) => s.label || null },
    { label: "温度", className: "r num", value: (s) => (isNum(s.tempC) ? fmtTemp(s.tempC) : null) },
  ], sensors);
}

function joinedLabeled(entries) {
  const parts = entries.filter(([, v]) => isNum(v)).map(([label, v]) => `${label} ${fmtNum(v, 2)}`);
  return parts.length ? parts.join(" · ") : null;
}

function joinedPct(entries) {
  const parts = entries.filter(([, v]) => isNum(v)).map(([label, v]) => `${label} ${fmtPct(v)}`);
  return parts.length ? parts.join(" · ") : null;
}

function gpuCards(c) {
  const cards = c.gpus.map((gpu) => {
    const m = gpu.metrics || {};
    const headItems = [h("strong", { class: "disk-name" }, gpu.name || gpu.label || "GPU")];
    if (gpu.pci) headItems.push(h("span", { class: "chip" }, gpu.pci));
    if (gpu.driver) headItems.push(h("span", { class: "chip" }, gpu.driver));
    const head = h("div", { class: "disk-card-head" }, ...headItems);

    const metrics = [];
    if (isNum(m.utilPct)) {
      metrics.push(tile({ label: "使用率", value: fmtPct(m.utilPct) }));
    }
    if (isNum(m.vramPct)) {
      const sub = isNum(m.vramUsed) && isNum(m.vramTotal)
        ? `${fmtBytes(m.vramUsed)} / ${fmtBytes(m.vramTotal)}`
        : null;
      metrics.push(tile({ label: "显存使用率", value: fmtPct(m.vramPct), sub }));
    } else if (isNum(m.vramUsed) && isNum(m.vramTotal)) {
      metrics.push(tile({ label: "显存已用 / 总量", value: `${fmtBytes(m.vramUsed)} / ${fmtBytes(m.vramTotal)}` }));
    } else if (isNum(m.vramTotal)) {
      metrics.push(tile({ label: "显存容量", value: fmtBytes(m.vramTotal) }));
    } else if (isNum(gpu.vramTotalInv)) {
      metrics.push(tile({ label: "显存容量", value: fmtBytes(gpu.vramTotalInv) }));
    }
    if (isNum(m.tempC)) metrics.push(tile({ label: "温度", value: fmtTemp(m.tempC) }));
    if (isNum(m.powerW)) metrics.push(tile({ label: "功耗", value: `${m.powerW.toFixed(1)} W` }));
    if (isNum(m.freqMhz)) metrics.push(tile({ label: "频率", value: `${m.freqMhz.toFixed(0)} MHz` }));
    const body = tiles(...metrics);
    return h("div", { class: "pool-card glass-inset" }, head, body);
  });
  return cards.length ? h("div", { class: "storage-grid" }, ...cards) : null;
}

export function mount(container, hostCtx) {
  const { loadHistory, getCur, getInv, getModel } = hostCtx;
  let destroyed = false;
  let gen = 0;

  const live = h("div", { class: "stack" });
  const cpuChart = h("div", { class: "chart-host" });
  const memChart = h("div", { class: "chart-host" });
  const gpuUtilChart = h("div", { class: "chart-host" });
  const gpuVramChart = h("div", { class: "chart-host" });
  const tempChart = h("div", { class: "chart-host" });

  const cpuPanel = panel("CPU 历史趋势", { iconName: "cpu", className: "chart-panel" }, cpuChart);
  const memPanel = panel("内存历史趋势", { iconName: "memory-stick", className: "chart-panel" }, memChart);
  const gpuPanel = panel("GPU 历史趋势", { iconName: "zap", className: "chart-panel" },
    h("div", { class: "chart-stack" }, gpuUtilChart, gpuVramChart));
  const tempPanel = panel("温度历史趋势", { iconName: "thermometer", className: "chart-panel" }, tempChart);
  const chartPanels = [cpuPanel, memPanel, gpuPanel, tempPanel].filter(Boolean);
  for (const p of chartPanels) p.hidden = true;
  const historyGrid = chartPanels.length ? h("div", { class: "charts-grid", hidden: true }, ...chartPanels) : null;
  const errorEl = h("div", { class: "section-note", hidden: true });

  container.replaceChildren(live, errorEl, historyGrid || h("div"));

  function renderLive() {
    const model = getModel();
    const cur = getCur();
    const inv = getInv();
    const c = adaptCompute(cur, inv, model.roles, Date.now(), model);

    const cpuTiles = tiles(
      tile({
        label: "CPU 总使用率",
        value: isNum(c.cpu.pct) ? fmtPct(c.cpu.pct) : null,
        level: levelOf(c.cpu.pct, THRESHOLDS.cpu),
        stale: c.cpu.stale ? "采样超时" : null,
      }),
      tile({ label: "SoftIRQ", value: isNum(c.cpu.softirq) ? fmtPct(c.cpu.softirq) : null }),
      tile({ label: "Steal", value: isNum(c.cpu.steal) ? fmtPct(c.cpu.steal) : null }),
      tile({ label: "逻辑核心", value: isNum(c.cpu.cores) ? fmtInt(c.cpu.cores) : null }),
      tile({
        label: "系统负载 (1m / 5m / 15m)",
        value: joinedLabeled([
          ["1m", c.pressure.load1], ["5m", c.pressure.load5], ["15m", c.pressure.load15],
        ]),
      }),
      tile({
        label: "PSI (CPU / 内存 / IO)",
        value: joinedPct([
          ["CPU", c.pressure.cpu], ["内存", c.pressure.mem], ["IO", c.pressure.io],
        ]),
      }),
    );

    const memUsed = c.memory.usedBytes;
    const memTotal = c.memory.totalBytes;
    const memTiles = tiles(
      tile({
        label: "内存已用 / 总量",
        value: isNum(memUsed) && isNum(memTotal)
          ? `${fmtBytes(memUsed)} / ${fmtBytes(memTotal)}`
          : (isNum(memUsed) ? fmtBytes(memUsed) : (isNum(memTotal) ? fmtBytes(memTotal) : null)),
        level: levelOf(c.memory.pct, THRESHOLDS.mem),
        stale: c.memory.stale ? "采样超时" : null,
      }),
      tile({
        label: "内存使用率",
        value: isNum(c.memory.pct) ? fmtPct(c.memory.pct) : null,
        level: levelOf(c.memory.pct, THRESHOLDS.mem),
      }),
      tile({
        label: "Swap 已用 / 总量",
        value: isNum(c.memory.swapTotal) && c.memory.swapTotal > 0
          ? (isNum(c.memory.swapUsed)
            ? `${fmtBytes(c.memory.swapUsed)} / ${fmtBytes(c.memory.swapTotal)}`
            : fmtBytes(c.memory.swapTotal))
          : null,
      }),
    );

    const tempTiles = tiles(
      tile({
        label: "CPU 温度",
        value: isNum(c.cpuTempC) ? fmtTemp(c.cpuTempC) : null,
        level: levelOf(c.cpuTempC, THRESHOLDS.temp),
        stale: c.tempStale ? "采样超时" : null,
      }),
      tile({
        label: "最高传感器温度",
        value: isNum(c.maxTempC) ? fmtTemp(c.maxTempC) : null,
        level: levelOf(c.maxTempC, THRESHOLDS.temp),
        stale: c.tempStale ? "采样超时" : null,
      }),
    );
    const sensorBlock = c.sensors.length
      ? h("div", { class: "role-sub" }, h("h4", null, "hwmon 传感器"), sensorTable(c.sensors))
      : null;
    const tempPanel = panel("温度与 hwmon 传感器", { iconName: "thermometer" },
      tempTiles,
      sensorBlock && sensorBlock.firstChild ? sensorBlock : null,
    );

    const panels = [
      panel("CPU 与负载", { iconName: "cpu" }, cpuTiles),
      panel("内存", { iconName: "memory-stick" }, memTiles),
      tempPanel,
      c.gpuVisible ? panel("GPU", { iconName: "zap", sub: `${c.gpus.length} 块` }, gpuCards(c)) : null,
    ].filter(Boolean);
    live.hidden = !panels.length;
    keepScroll(() => replace(live, ...panels));
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    const metrics = [
      "cpu.total_pct", "cpu.softirq_pct", "cpu.steal_pct",
      "mem.used_pct",
      "gpu.util_pct", "gpu.vram_used_bytes",
      "temp.cpu_c", "temp.gpu_c",
    ];
    try {
      const payload = await loadHistory(metrics, "avg,max,min", force);
      if (destroyed || myGen !== gen) return;
      const ts = payload.timestamps || [];
      const step = payload.step_sec || null;
      errorEl.hidden = true;
      errorEl.replaceChildren();
      const cpuOk = lineChart(cpuChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: [
          ...pickSeries(payload, "cpu.total_pct", "avg").map((s) => ({ ...s, label: "总使用率" })),
          ...pickSeries(payload, "cpu.softirq_pct", "avg").map((s) => ({ ...s, label: "SoftIRQ" })),
          ...pickSeries(payload, "cpu.steal_pct", "avg").map((s) => ({ ...s, label: "Steal" })),
        ],
      });
      const memOk = lineChart(memChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: pickSeries(payload, "mem.used_pct", "avg"),
      });
      const gpuLabel = (s) => s.labels?.gpu || s.label;
      const gpuUtilOk = lineChart(gpuUtilChart, {
        unit: "pct", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "gpu.util_pct", "avg").map((s) => ({ ...s, label: gpuLabel(s) })),
      });
      const gpuVramOk = lineChart(gpuVramChart, {
        unit: "bytes", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "gpu.vram_used_bytes", "avg").map((s) => ({ ...s, label: gpuLabel(s) })),
      });
      const tempOk = lineChart(tempChart, {
        unit: "c", timestamps: ts, stepSec: step,
        series: [
          ...pickSeries(payload, "temp.cpu_c", "avg").map((s) => ({ ...s, label: "CPU" })),
          ...pickSeries(payload, "temp.gpu_c", "avg").map((s) => ({ ...s, label: "GPU" })),
        ],
      });
      if (cpuPanel) cpuPanel.hidden = !cpuOk;
      if (memPanel) memPanel.hidden = !memOk;
      if (gpuPanel) {
        gpuUtilChart.hidden = !gpuUtilOk;
        gpuVramChart.hidden = !gpuVramOk;
        gpuPanel.hidden = !gpuUtilOk && !gpuVramOk;
      }
      if (tempPanel) tempPanel.hidden = !tempOk;
      if (historyGrid) historyGrid.hidden = chartPanels.every((p) => p.hidden);
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const p of chartPanels) p.hidden = true;
      if (historyGrid) historyGrid.hidden = true;
      errorEl.replaceChildren(pill("crit", `历史加载失败：${err.message || "请求失败"}`, "triangle-alert"));
      errorEl.hidden = false;
    }
  }

  renderLive();
  refreshHistory(false);

  return {
    update() { renderLive(); return refreshHistory(true); },
    updateLive() { renderLive(); },
    destroy() { destroyed = true; gen += 1; },
  };
}
