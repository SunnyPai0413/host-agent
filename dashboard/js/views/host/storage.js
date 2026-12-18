// Host detail · Storage tab: ZFS pools, mounts, physical disks and SMART entry points.

import {
  adaptStorage, diskTypeLabel, smartStatusInfo,
} from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtMs, fmtPct, fmtRate, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { levelHigh, THRESHOLDS } from "../../core/status.js";
import { hasText, isRenderable } from "../../core/visibility.js";
import {
  chip, dataTable, panel, pill, progress, tile, tiles,
} from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

function poolHealthPill(health) {
  if (!hasText(health)) return null;
  const hStr = String(health).toUpperCase();
  if (hStr === "ONLINE") return pill("ok", "ONLINE");
  if (["DEGRADED", "FAULTED", "UNAVAIL", "REMOVED"].includes(hStr)) return pill("crit", hStr);
  return pill("warn", hStr);
}

function smartHealthNode(disk) {
  const info = smartStatusInfo(disk);
  if (!info) return null;
  return pill(info.pillLevel, info.label);
}

function vdevList(vdevs) {
  const table = dataTable([
    { label: "vdev", className: "mono", value: (v) => v.name || null },
    { label: "类型", value: (v) => (hasText(v.type) ? chip(v.type) : null) },
    {
      label: "状态",
      value: (v) => {
        if (!hasText(v.state)) return null;
        return String(v.state).toUpperCase() === "ONLINE" ? pill("ok", v.state) : pill("crit", v.state);
      },
    },
    { label: "读错", className: "r num", value: (v) => (isNum(v.readErrors) ? String(v.readErrors) : null) },
    { label: "写错", className: "r num", value: (v) => (isNum(v.writeErrors) ? String(v.writeErrors) : null) },
    { label: "校验错", className: "r num", value: (v) => (isNum(v.cksumErrors) ? String(v.cksumErrors) : null) },
  ], vdevs, { rowClass: (v) => (v.state && String(v.state).toUpperCase() !== "ONLINE" ? "row-crit" : null) });
  return table ? h("div", { class: "role-sub" }, h("h4", null, "vdev 拓扑"), table) : null;
}

function raidList(raid) {
  if (!raid || !raid.length) return null;
  const items = raid.map((a) => {
    const children = [h("strong", { class: "mono" }, a.name)];
    if (hasText(a.level)) children.push(chip(a.level));
    if (a.degraded) children.push(pill("crit", "降级"));
    else if (hasText(a.state)) children.push(pill("ok", a.state));
    if (a.devices && a.devices.length) {
      children.push(h("span", { class: "small muted grow" },
        a.devices.map((d) => `${d.name}${d.state === "failed" ? "(F)" : ""}`).join(" · ")));
    }
    if (a.sync) children.push(h("span", { class: "small num" }, a.sync));
    return h("div", { class: `role-list-item ${a.degraded ? "row-crit" : ""}` }, ...children);
  });
  return h("div", { class: "role-list" }, ...items);
}

function mirrorList(mirrors) {
  const entries = Object.entries(mirrors || {}).filter(([, m]) => m && (
    typeof m.running === "boolean" || m.active_state || m.result
    || isNum(m.progress_pct) || m.speed || isNum(m.transferred_bytes) || isNum(m.last_exit_code)
  ));
  if (!entries.length) return null;
  const table = dataTable([
    { label: "镜像", className: "mono", value: ([name]) => name },
    {
      label: "状态",
      value: ([, m]) => {
        if (m.running) return pill("info", "同步中");
        const status = hasText(m.active_state) ? m.active_state : (hasText(m.result) ? m.result : null);
        if (status) return pill(m.result === "success" ? "ok" : "warn", status);
        return null;
      },
    },
    { label: "进度", className: "num", value: ([, m]) => (isNum(m.progress_pct) ? `${m.progress_pct}%` : null) },
    { label: "速度", className: "num", value: ([, m]) => m.speed || null },
    { label: "已传输", className: "num", value: ([, m]) => (isNum(m.transferred_bytes) ? fmtBytes(m.transferred_bytes) : null) },
    { label: "退出码", className: "num", value: ([, m]) => (isNum(m.last_exit_code) ? String(m.last_exit_code) : null) },
  ], entries);
  return table;
}

function poolIoText(io) {
  if (!io) return null;
  const parts = [];
  if (isNum(io.read_bps)) parts.push(`↓ ${fmtRate(io.read_bps)}`);
  if (isNum(io.write_bps)) parts.push(`↑ ${fmtRate(io.write_bps)}`);
  return parts.length ? parts.join(" · ") : null;
}

function poolCards(storage) {
  if (!storage.pools.length) return null;
  return h("div", { class: "storage-grid" }, ...storage.pools.map((p) => {
    const level = levelHigh(p.usedPct, THRESHOLDS.storage);
    const io = storage.poolIo ? storage.poolIo[p.name] : null;
    const head = h("div", { class: "disk-card-head" },
      h("strong", { class: "disk-name" }, p.name),
      poolHealthPill(p.health),
    );
    const kvPairs = [];
    if (isNum(p.allocBytes) && isNum(p.sizeBytes)) kvPairs.push(["已用 / 总容量", `${fmtBytes(p.allocBytes)} / ${fmtBytes(p.sizeBytes)}`]);
    else if (isNum(p.allocBytes)) kvPairs.push(["已用容量", fmtBytes(p.allocBytes)]);
    else if (isNum(p.sizeBytes)) kvPairs.push(["总容量", fmtBytes(p.sizeBytes)]);
    if (isNum(p.freeBytes)) kvPairs.push(["剩余空间", fmtBytes(p.freeBytes)]);
    if (p.scrubbing) kvPairs.push(["Scrub / Resilver", pill("warn", "进行中")]);
    if (p.scan) kvPairs.push(["最近 Scan", h("span", { class: "small" }, p.scan)]);
    const ioText = poolIoText(io);
    if (ioText) kvPairs.push(["池 I/O", h("span", { class: "num" }, ioText)]);
    const dl = h("dl", { class: "kv" });
    for (const [k, v] of kvPairs) {
      if (!isRenderable(v)) continue;
      dl.append(h("dt", null, k), h("dd", null, v));
    }
    const meta = kvPairs.length ? dl : null;

    const children = [head];
    if (isNum(p.usedPct)) {
      children.push(progress(p.usedPct, level === "warn" || level === "crit" ? level : null));
      children.push(h("div", { class: "small muted" }, `已用 ${fmtPct(p.usedPct)}`));
    }
    if (meta) children.push(meta);
    const vdevs = vdevList(p.vdevs);
    if (vdevs) children.push(vdevs);
    return h("article", { class: "pool-card glass-inset" }, ...children);
  }));
}

function mountsTable(storage) {
  if (!storage.mounts.length) return null;
  return dataTable([
    { label: "挂载点", className: "mono", value: (m) => m.mountpoint },
    {
      label: "来源 / 类型",
      value: (m) => {
        if (!m.source && !m.fstype) return null;
        return h("div", null,
          m.source ? h("div", { class: "mono small" }, m.source) : null,
          m.fstype ? h("div", { class: "small muted" }, m.fstype) : null,
        );
      },
    },
    {
      label: "已用 / 总量",
      className: "r num",
      value: (m) => {
        if (isNum(m.usedBytes) && isNum(m.totalBytes)) return `${fmtBytes(m.usedBytes)} / ${fmtBytes(m.totalBytes)}`;
        if (isNum(m.usedBytes)) return fmtBytes(m.usedBytes);
        if (isNum(m.totalBytes)) return fmtBytes(m.totalBytes);
        return null;
      },
    },
    { label: "使用率", className: "r num", value: (m) => (isNum(m.usedPct) ? fmtPct(m.usedPct) : null) },
    {
      label: "计入全局",
      value: (m) => (typeof m.counted === "boolean" ? chip(m.counted ? "是" : "否") : null),
    },
  ], storage.mounts);
}

function diskLatencyText(disk) {
  const io = disk.io;
  if (!io) return null;
  const parts = [];
  if (isNum(io.readAwaitMs)) parts.push(`R ${fmtMs(io.readAwaitMs)}`);
  if (isNum(io.writeAwaitMs)) parts.push(`W ${fmtMs(io.writeAwaitMs)}`);
  if (parts.length) return parts.join(" / ");
  if (isNum(io.awaitMs)) return fmtMs(io.awaitMs);
  return null;
}

function diskCards(storage, openSmart) {
  if (!storage.disks.length) return null;
  return h("div", { class: "storage-grid" }, ...storage.disks.map((disk) => {
    const metaItem = (k, v) => {
      if (!isRenderable(v)) return null;
      return h("div", null, h("span", { class: "k" }, k), h("span", { class: "v" }, v));
    };
    const items = [
      metaItem("IO 平均延迟", diskLatencyText(disk)),
      metaItem("当前温度", disk.smart && isNum(disk.smart.tempC) ? fmtTemp(disk.smart.tempC) : null),
      metaItem("SSD 剩余寿命", disk.type !== "hdd" && disk.smart && isNum(disk.smart.lifeRemainingPct) ? fmtPct(disk.smart.lifeRemainingPct) : null),
      metaItem("SMART 健康", smartHealthNode(disk)),
    ].filter(Boolean);
    const subtitle = [disk.model || null, isNum(disk.sizeBytes) ? fmtBytes(disk.sizeBytes) : null].filter(isRenderable).join(" · ");
    const card = h("article", {
      class: `disk-card glass-inset ${disk.level === "warn" || disk.level === "crit" ? `lv-${disk.level}` : ""}`,
      tabindex: "0",
      role: "button",
      "aria-label": `打开 ${disk.name} 磁盘详情`,
    },
      h("div", { class: "disk-card-head" },
        h("strong", { class: "disk-name" }, disk.name),
        chip(diskTypeLabel(disk.type)),
      ),
      subtitle ? h("div", { class: "small muted" }, subtitle) : null,
      items.length ? h("div", { class: "disk-meta" }, ...items) : null,
      h("div", { class: "section-note" }, "查看磁盘详情", h("span", { class: "spacer" }), h("span", { class: "mono small" }, disk.name)),
    );
    const open = () => openSmart(disk.name);
    card.addEventListener("click", open);
    card.addEventListener("keydown", (ev) => {
      if (ev.key === "Enter" || ev.key === " ") { ev.preventDefault(); open(); }
    });
    return card;
  }));
}

export function mount(container, hostCtx) {
  const { loadHistory, getCur, getInv, openSmartDialog } = hostCtx;
  let destroyed = false;
  let gen = 0;

  const live = h("div", { class: "stack" });
  const capacityChart = h("div", { class: "chart-host" });
  const ioChart = h("div", { class: "chart-host" });
  const latencyChart = h("div", { class: "chart-host" });
  const capacityPanel = panel("存储容量变化趋势", { iconName: "database", className: "chart-panel" }, capacityChart);
  const ioPanel = panel("多盘读写速率对比", { iconName: "hard-drive", className: "chart-panel" }, ioChart);
  const latencyPanel = panel("磁盘读 / 写平均延迟趋势", { iconName: "clock", className: "chart-panel span-2" }, latencyChart);
  const chartPanels = [capacityPanel, ioPanel, latencyPanel].filter(Boolean);
  for (const p of chartPanels) p.hidden = true;
  const historyGrid = h("div", { class: "charts-grid", hidden: true }, ...chartPanels);
  const errorEl = h("div", { class: "section-note", hidden: true });
  container.replaceChildren(live, errorEl, historyGrid);

  function renderLive() {
    const storage = adaptStorage(getCur(), getInv());
    const arc = storage.arc;
    const arcTiles = tiles(
      tile({
        label: "ZFS ARC 命中率",
        value: arc && isNum(arc.hitPct) ? fmtPct(arc.hitPct) : null,
      }),
      tile({
        label: "ZFS ARC 大小 / 上限",
        value: arc && isNum(arc.bytes)
          ? `${fmtBytes(arc.bytes)}${isNum(arc.maxBytes) ? ` / ${fmtBytes(arc.maxBytes)}` : ""}`
          : (arc && isNum(arc.maxBytes) ? fmtBytes(arc.maxBytes) : null),
      }),
    );
    const pools = poolCards(storage);
    const mounts = mountsTable(storage);
    const raid = raidList(storage.raid);
    const mirrors = mirrorList(storage.mirrors);
    const summaryChildren = [];
    if (arcTiles) summaryChildren.push(arcTiles);
    if (pools) summaryChildren.push(pools);
    if (mounts) summaryChildren.push(h("div", { class: "role-sub" }, h("h4", null, "文件系统挂载点"), mounts));
    if (raid) summaryChildren.push(h("div", { class: "role-sub" }, h("h4", null, "RAID 阵列（md）"), raid));
    if (mirrors) summaryChildren.push(h("div", { class: "role-sub" }, h("h4", null, "镜像站同步"), mirrors));
    const summary = summaryChildren.length
      ? panel("存储池与文件系统", { iconName: "database" }, ...summaryChildren)
      : null;
    const disks = diskCards(storage, openSmartDialog);
    const diskPanel = disks ? panel("物理磁盘", { iconName: "hard-drive", sub: `${storage.disks.length} 块` }, disks) : null;
    const panels = [summary, diskPanel].filter(Boolean);
    live.hidden = !panels.length;
    keepScroll(() => replace(live, ...panels));
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    try {
      const payload = await loadHistory(
        [
          "zfs.pool_used_pct", "fs.used_pct",
          "disk.dev_read_bps", "disk.dev_write_bps",
          "disk.dev_read_await_ms", "disk.dev_write_await_ms",
        ],
        "avg,max,min",
        force,
      );
      if (destroyed || myGen !== gen) return;
      const ts = payload.timestamps || [];
      const step = payload.step_sec || null;
      errorEl.hidden = true;
      errorEl.replaceChildren();
      const capSeries = [
        ...pickSeries(payload, "zfs.pool_used_pct", "avg").map((s) => ({ ...s, label: `ZFS ${s.labels?.pool || s.label}` })),
        ...pickSeries(payload, "fs.used_pct", "avg").map((s) => ({ ...s, label: `挂载点 ${s.labels?.mount || s.label}` })),
      ];
      const capOk = capacityPanel && lineChart(capacityChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: capSeries,
      });
      if (capacityPanel) capacityPanel.hidden = !capOk;
      const storageNow = adaptStorage(getCur(), getInv());
      const nameById = new Map(storageNow.disks.map((d) => [d.stableId, d.name]).filter(([id]) => id));
      const diskName = (s) => {
        const id = s.labels?.disk || s.labels?.dev || s.label;
        return nameById.get(id) || id;
      };
      const ioSeries = [
        ...pickSeries(payload, "disk.dev_read_bps", "avg").map((s) => ({ ...s, label: `${diskName(s)} 读` })),
        ...pickSeries(payload, "disk.dev_write_bps", "avg").map((s) => ({ ...s, label: `${diskName(s)} 写` })),
      ];
      const ioOk = ioPanel && lineChart(ioChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: ioSeries,
      });
      if (ioPanel) ioPanel.hidden = !ioOk;
      const latSeries = [
        ...pickSeries(payload, "disk.dev_read_await_ms", "avg").map((s) => ({ ...s, label: `${diskName(s)} 读延迟` })),
        ...pickSeries(payload, "disk.dev_write_await_ms", "avg").map((s) => ({ ...s, label: `${diskName(s)} 写延迟` })),
      ];
      const latOk = latencyPanel && lineChart(latencyChart, {
        unit: "ms", timestamps: ts, stepSec: step,
        series: latSeries,
      });
      if (latencyPanel) latencyPanel.hidden = !latOk;
      historyGrid.hidden = chartPanels.every((p) => p.hidden);
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const p of chartPanels) p.hidden = true;
      historyGrid.hidden = true;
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
