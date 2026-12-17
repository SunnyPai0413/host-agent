// Host detail · Compute tab: CPU, load/PSI, memory, temperatures, GPU and history.

import { adaptCompute } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtInt, fmtNum, fmtPct, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { levelHigh, THRESHOLDS } from "../../core/status.js";
import {
  emptyBlock, missing, panel, tile, tiles,
} from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

function levelOf(v, thr) {
  const l = levelHigh(v, thr);
  return l === "warn" || l === "crit" ? l : null;
}

function sensorTable(sensors) {
  if (!sensors.length) return emptyBlock("未发现 hwmon 温度传感器");
  const table = h(
    "table", { class: "table" },
    h("thead", null, h("tr", null, h("th", null, "芯片"), h("th", null, "传感器"), h("th", { class: "r" }, "温度"))),
    h("tbody", null, ...sensors.map((s) => h(
      "tr", null,
      h("td", { class: "mono small" }, s.chip || "—"),
      h("td", null, s.label || "—"),
      h("td", { class: "r num" }, isNum(s.tempC) ? fmtTemp(s.tempC) : missing({ note: false })),
    ))),
  );
  return h("div", { class: "table-wrap glass-inset" }, table);
}

function gpuCards(c) {
  const cards = [];
  for (const gpu of c.gpus) {
    const m = gpu.metrics;
    const head = h("div", { class: "disk-card-head" },
      h("strong", { class: "disk-name" }, gpu.label || "GPU"),
      gpu.pci ? h("span", { class: "chip" }, gpu.pci) : null,
      gpu.driver ? h("span", { class: "chip" }, gpu.driver) : null,
    );
    const body = h("div", { class: "stack" });
    if (m) {
      body.append(tiles(
        tile({ label: "使用率", value: isNum(m.utilPct) ? fmtPct(m.utilPct) : null, miss: { kind: "unavailable", note: "无采样" } }),
        tile({ label: "显存使用率", value: isNum(m.vramPct) ? fmtPct(m.vramPct) : null, sub: isNum(m.vramUsed) && isNum(m.vramTotal) ? `${fmtBytes(m.vramUsed)} / ${fmtBytes(m.vramTotal)}` : null, miss: { kind: "unavailable", note: "无采样" } }),
        tile({ label: "温度", value: isNum(m.tempC) ? fmtTemp(m.tempC) : null, miss: { kind: "unavailable", note: "无采样" } }),
        tile({ label: "功耗", value: isNum(m.powerW) ? `${m.powerW.toFixed(1)} W` : null, miss: { kind: "unavailable", note: "无采样" } }),
      ));
    } else {
      body.append(tiles(
        tile({ label: "显存容量", value: isNum(gpu.vramTotalInv) ? fmtBytes(gpu.vramTotalInv) : null, miss: { kind: "not_collected", note: "未采集" } }),
        tile({ label: "实时指标", value: null, miss: { kind: "not_collected", gap: c.gpuGap, note: c.gpus.length > 1 ? "多卡无法一一对应实时指标" : "非 desktop 角色不采集 GPU 实时指标" } }),
      ));
    }
    cards.push(h("div", { class: "pool-card glass-inset" }, head, body));
  }
  if (c.unidentifiedGpu) {
    cards.push(h("div", { class: "smart-empty" },
      "检测到多块 GPU，但实时指标仅对应首个有数据的设备：",
      missing({ kind: "not_collected", gap: c.gpuGap })));
  }
  return h("div", { class: "storage-grid" }, cards);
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
  const historyGrid = h("div", { class: "charts-grid" }, cpuPanel, memPanel, gpuPanel, tempPanel);

  container.replaceChildren(live, historyGrid);

  function renderLive() {
    const model = getModel();
    const cur = getCur();
    const inv = getInv();
    const c = adaptCompute(cur, inv, model.roles);
    const gpuVisible = c.gpuVisible;
    gpuPanel.hidden = !gpuVisible;

    const cpuTiles = tiles(
      tile({
        label: "CPU 总使用率",
        value: isNum(c.cpu.pct) ? fmtPct(c.cpu.pct) : null,
        level: levelOf(c.cpu.pct, THRESHOLDS.cpu),
        stale: c.cpu.stale ? "采样超时" : null,
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
      tile({ label: "SoftIRQ", value: isNum(c.cpu.softirq) ? fmtPct(c.cpu.softirq) : null, miss: { kind: "unavailable", note: "暂无采样" } }),
      tile({ label: "Steal", value: isNum(c.cpu.steal) ? fmtPct(c.cpu.steal) : null, miss: { kind: "unavailable", note: "暂无采样" } }),
      tile({ label: "逻辑核心", value: isNum(c.cpu.cores) ? fmtInt(c.cpu.cores) : null, miss: { kind: "not_collected", note: "未采集" } }),
      tile({
        label: "Load (1 / 5 / 15)",
        value: [c.pressure.load1, c.pressure.load5, c.pressure.load15].some(isNum)
          ? `${fmtNum(c.pressure.load1, 2)} / ${fmtNum(c.pressure.load5, 2)} / ${fmtNum(c.pressure.load15, 2)}`
          : null,
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
      tile({
        label: "PSI (CPU / Mem / IO)",
        value: [c.pressure.cpu, c.pressure.mem, c.pressure.io].some(isNum)
          ? `${fmtPct(c.pressure.cpu)} / ${fmtPct(c.pressure.mem)} / ${fmtPct(c.pressure.io)}`
          : null,
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
    );

    const memTiles = tiles(
      tile({
        label: "内存已用 / 总量",
        value: isNum(c.memory.usedBytes) && isNum(c.memory.totalBytes)
          ? `${fmtBytes(c.memory.usedBytes)} / ${fmtBytes(c.memory.totalBytes)}`
          : null,
        level: levelOf(c.memory.pct, THRESHOLDS.mem),
        stale: c.memory.stale ? "采样超时" : null,
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
      tile({
        label: "内存使用率",
        value: isNum(c.memory.pct) ? fmtPct(c.memory.pct) : null,
        level: levelOf(c.memory.pct, THRESHOLDS.mem),
        miss: { kind: "unavailable", note: "暂无采样" },
      }),
      tile({
        label: "Swap 已用 / 总量",
        value: isNum(c.memory.swapTotal) ? `${fmtBytes(c.memory.swapUsed)} / ${fmtBytes(c.memory.swapTotal)}` : null,
        miss: { kind: "unavailable", note: "无 Swap 数据" },
      }),
    );

    const tempTiles = tiles(
      tile({
        label: "CPU 温度",
        value: isNum(c.cpuTempC) ? fmtTemp(c.cpuTempC) : null,
        level: levelOf(c.cpuTempC, THRESHOLDS.temp),
        stale: c.tempStale ? "采样超时" : null,
        miss: { kind: "not_collected", note: "未发现 CPU 温度传感器" },
      }),
      tile({
        label: "最高传感器温度",
        value: isNum(c.maxTempC) ? fmtTemp(c.maxTempC) : null,
        level: levelOf(c.maxTempC, THRESHOLDS.temp),
        miss: { kind: "not_collected", note: "未发现温度传感器" },
      }),
    );

    const panels = [
      panel("CPU 与负载", { iconName: "cpu" }, cpuTiles),
      panel("内存", { iconName: "memory-stick" }, memTiles),
      panel("温度与 hwmon 传感器", { iconName: "thermometer" }, tempTiles, sensorTable(c.sensors)),
    ];
    if (gpuVisible) {
      panels.push(panel("GPU", { iconName: "zap" },
        c.gpuGap && c.gpus.length > 1 && c.unidentifiedGpu
          ? h("div", { class: "section-note" }, missing({ kind: "not_collected", gap: c.gpuGap }))
          : null,
        gpuCards(c)));
    }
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
      lineChart(cpuChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: [
          ...pickSeries(payload, "cpu.total_pct", "avg").map((s) => ({ ...s, label: "总使用率" })),
          ...pickSeries(payload, "cpu.softirq_pct", "avg").map((s) => ({ ...s, label: "SoftIRQ" })),
          ...pickSeries(payload, "cpu.steal_pct", "avg").map((s) => ({ ...s, label: "Steal" })),
        ],
        empty: { text: "该时间范围暂无 CPU 历史数据" },
      });
      lineChart(memChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: pickSeries(payload, "mem.used_pct", "avg"),
        empty: { text: "该时间范围暂无内存历史数据" },
      });
      lineChart(gpuUtilChart, {
        unit: "pct", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "gpu.util_pct", "avg"),
        empty: { text: "该时间范围暂无 GPU 利用率数据" },
      });
      lineChart(gpuVramChart, {
        unit: "bytes", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "gpu.vram_used_bytes", "avg"),
        empty: { text: "该时间范围暂无 GPU 显存数据" },
      });
      lineChart(tempChart, {
        unit: "c", timestamps: ts, stepSec: step,
        series: [
          ...pickSeries(payload, "temp.cpu_c", "avg").map((s) => ({ ...s, label: "CPU" })),
          ...pickSeries(payload, "temp.gpu_c", "avg").map((s) => ({ ...s, label: "GPU" })),
        ],
        empty: { text: "该时间范围暂无温度历史数据" },
      });
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const target of [cpuChart, memChart, gpuUtilChart, gpuVramChart, tempChart]) {
        replace(target, h("div", { class: "empty" }, `历史加载失败：${err.message || "请求失败"}`));
      }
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
