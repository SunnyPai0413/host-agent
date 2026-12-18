// SMART disk detail dialog. Refreshes in place while open (scroll position is preserved).

import {
  adaptStorage, DISK_IFACE_LABEL, DISK_TYPE_LABEL, smartStatusInfo,
} from "../../core/adapt.js";
import { h, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtHours, fmtInt, fmtMs, fmtNum, fmtPct, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { isRenderable } from "../../core/visibility.js";
import { dataTable, emptyBlock, icon, pill } from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

const HDD_METRICS = [
  ["读取错误率", "01"],
  ["重映射扇区数", "05"],
  ["氦气水平", "22"],
  ["报告的不可纠正错误", "187"],
  ["命令超时", "188"],
  ["磁头加载 / 卸载次数", "193"],
  ["重映射事件数", "196"],
  ["当前待处理扇区数", "197"],
  ["离线不可纠正扇区数", "198"],
  ["接口 CRC 错误", "199"],
];

function smartMetric(label, value, { format, sub } = {}) {
  let content = null;
  if (value !== null && value !== undefined && !(typeof value === "string" && value.trim() === "")
    && !(typeof value === "number" && !Number.isFinite(value))) {
    content = format && typeof value !== "string" ? format(value) : value;
  }
  if (!isRenderable(content)) return null;
  const el = h("div", { class: "smart-metric" },
    h("span", { class: "k" }, label),
    h("span", { class: "v" }, content),
  );
  if (isRenderable(sub)) el.append(h("span", { class: "na-note" }, sub));
  return el;
}

function metricBlock(items) {
  const valid = items.filter(Boolean);
  if (!valid.length) return null;
  return h("div", { class: "smart-metrics" }, ...valid);
}

function healthNode(disk) {
  const info = smartStatusInfo(disk);
  if (!info) return null;
  const iconName = info.level === "ok" ? "check" : info.level === "warn" ? "triangle-alert" : "triangle-alert";
  return pill(info.pillLevel, info.label, iconName);
}

function compactMetric(label, value, format) {
  return smartMetric(label, value, { format });
}

export function createSmartDialog({ hostname, prefs, getCur, getInv, loadHistory }) {
  const dialog = h("dialog", { class: "modal smart-dialog" });
  const title = h("h3", null, "磁盘详情");
  const closeBtn = h("button", { type: "button", class: "btn btn-icon btn-sm", title: "关闭", "aria-label": "关闭" }, icon("x"));
  const head = h("div", { class: "modal-head" }, title, h("div", { class: "spacer" }, closeBtn));
  const body = h("div", { class: "modal-body smart-body" });
  dialog.append(head, body);
  const mount = document.getElementById("dialog-root") || document.body;
  mount.append(dialog);

  let deviceName = null;
  let destroyed = false;
  let histGen = 0;
  let windowMaxTemp = null;
  let historyBoxes = [];
  let historyBuiltFor = null;
  let sections = null;
  let historyEl = null;
  let emptyEl = null;
  let liveHasContent = false;

  closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (ev) => { if (ev.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => { deviceName = null; });

  function currentDisk() {
    const storage = adaptStorage(getCur(), getInv());
    const disk = storage.disks.find((d) => d.name === deviceName);
    return { storage, disk };
  }

  function makeSection(titleText, iconName, bodyClass = "smart-metrics") {
    const sectionBody = h("div", { class: bodyClass });
    const section = h("section", { class: "smart-section" },
      h("h4", null, icon(iconName, 14), titleText),
      sectionBody,
    );
    return { section, body: sectionBody };
  }

  function buildSkeleton() {
    sections = {
      info: makeSection("通用设备信息", "info"),
      type: makeSection("按盘类型指标", "hard-drive"),
      perf: makeSection("磁盘运行性能", "activity"),
      error: makeSection("SMART 错误日志", "triangle-alert", "stack"),
      history: makeSection("磁盘历史趋势", "activity", "smart-charts"),
    };
    sections.history.section.hidden = true;
    historyEl = sections.history.body;
    historyBoxes = [];
    historyBuiltFor = null;
    emptyEl = h("div", { hidden: true }, emptyBlock("暂无可用磁盘详情"));
    replace(
      body,
      sections.info.section,
      sections.type.section,
      sections.perf.section,
      sections.error.section,
      sections.history.section,
      emptyEl,
    );
  }

  function renderInfo(disk) {
    const sm = disk.smart;
    const iface = disk.iface ? (DISK_IFACE_LABEL[disk.iface] || (sm && sm.protocol)) : (sm && sm.protocol);
    const typeLabel = disk.type && disk.type !== "unknown" ? (DISK_TYPE_LABEL[disk.type] || disk.type) : null;
    const protocol = [typeLabel, iface].filter(isRenderable).join(" · ") || null;

    let maxTempValue = sm ? sm.maxTempC : null;
    let maxTempSub = null;
    if (!isNum(maxTempValue) && windowMaxTemp !== null) {
      maxTempValue = windowMaxTemp;
      maxTempSub = "当前时间窗最高温";
    }
    const collected = sm && isNum(sm.collectedAt) ? fmtDateTime(sm.collectedAt * 1000) : null;
    const status = smartStatusInfo(disk);
    const attemptedStates = new Set(["sleeping", "open_failed", "error", "unavailable"]);
    const attempted = sm && isNum(sm.lastAttemptAt) && attemptedStates.has(sm.state)
      ? fmtDateTime(sm.lastAttemptAt * 1000)
      : null;
    const items = [
      smartMetric("型号", (disk.model || (sm && sm.model)) || null),
      smartMetric("序列号", (disk.serial || (sm && sm.serial)) || null),
      smartMetric("标称容量", disk.sizeBytes, { format: fmtBytes }),
      smartMetric("接口协议", protocol),
      smartMetric("SMART 综合健康状态", healthNode(disk)),
      smartMetric("当前温度", sm ? sm.tempC : null, { format: fmtTemp }),
      smartMetric("历史最高温度", maxTempValue, { format: fmtTemp, sub: maxTempSub }),
      smartMetric("累计通电时间", sm ? sm.powerOnHours : null, { format: fmtHours }),
      smartMetric("累计通电次数", sm ? sm.powerCycles : null, { format: (v) => fmtInt(v) }),
      smartMetric("最近 SMART 采集时间", collected),
      smartMetric("最近尝试时间", attempted, { sub: status ? status.label : null }),
    ];
    const block = metricBlock(items);
    if (!block) return false;
    replace(sections.info.body, block);
    return true;
  }

  function renderTypeBlock(disk) {
    const sm = disk.smart;
    const items = [];
    if (disk.type === "hdd") {
      const hdd = (sm && sm.hdd) || {};
      for (const [label, key] of HDD_METRICS) {
        if (isNum(hdd[key])) items.push(smartMetric(label, hdd[key], { format: (v) => fmtInt(v) }));
      }
      const rpm = hdd.rpm ?? (sm && sm.rotationRate);
      if (isNum(rpm)) items.push(smartMetric("主轴转速", rpm, { format: (v) => `${fmtInt(v)} rpm` }));
    } else if (disk.type === "ssd") {
      const sata = (sm && sm.sata) || null;
      const life = sata && isNum(sata.life_remaining_pct) ? sata.life_remaining_pct : (sm ? sm.lifeRemainingPct : null);
      const fields = [
        ["剩余寿命百分比", life, fmtPct],
        ["累计主机写入量", sata ? sata.host_writes_bytes : null, fmtBytes],
        ["累计 NAND 写入量", sata ? sata.nand_writes_bytes : null, fmtBytes],
        ["备用块余量", sata ? sata.available_spare : null, (v) => fmtInt(v)],
        ["擦写次数", sata ? sata.pe_cycles : null, (v) => fmtInt(v)],
        ["不可纠正错误", sata ? sata.uncorrectable_errors : null, (v) => fmtInt(v)],
        ["接口 CRC 错误", sata ? sata.crc_errors : null, (v) => fmtInt(v)],
        ["异常断电次数", sata ? sata.unsafe_shutdowns : null, (v) => fmtInt(v)],
      ];
      for (const [label, value, format] of fields) {
        if (isNum(value)) items.push(smartMetric(label, value, { format }));
      }
    } else if (disk.type === "nvme") {
      const nv = (sm && sm.nvme) || {};
      const sensors = Array.isArray(nv.temperature_sensors)
        ? nv.temperature_sensors.filter(isNum).map((v) => fmtTemp(v)).join(" / ")
        : null;
      const fields = [
        ["Percentage Used 寿命消耗", nv.percentage_used, fmtPct],
        ["累计写入量", sm ? sm.writtenBytes : null, fmtBytes],
        ["Critical Warning 关键警告", nv.critical_warning, (v) => fmtInt(v)],
        ["Available Spare 可用备用空间", nv.available_spare, (v) => fmtInt(v)],
        ["Available Spare Threshold", nv.available_spare_threshold, (v) => fmtInt(v)],
        ["介质与数据完整性错误", nv.media_errors, (v) => fmtInt(v)],
        ["错误日志条目数", nv.num_err_log_entries, (v) => fmtInt(v)],
        ["各温度传感器读数", sensors],
        ["警告温度累计时间", nv.warning_temp_time, (v) => `${fmtInt(v)} 分钟`],
        ["临界温度累计时间", nv.critical_comp_time, (v) => `${fmtInt(v)} 分钟`],
      ];
      for (const [label, value, format] of fields) {
        if (typeof value === "string" ? value.trim() : isNum(value)) {
          items.push(smartMetric(label, value, { format }));
        }
      }
      if (isNum(nv.thm_temp1_trans_count) || isNum(nv.thm_temp2_trans_count)) {
        const parts = [];
        if (isNum(nv.thm_temp1_trans_count)) parts.push(`1: ${fmtInt(nv.thm_temp1_trans_count)}`);
        if (isNum(nv.thm_temp2_trans_count)) parts.push(`2: ${fmtInt(nv.thm_temp2_trans_count)}`);
        items.push(smartMetric("热管理触发次数", parts.join(" · ")));
      }
      if (isNum(nv.thm_temp1_total_time) || isNum(nv.thm_temp2_total_time)) {
        const parts = [];
        if (isNum(nv.thm_temp1_total_time)) parts.push(`1: ${fmtInt(nv.thm_temp1_total_time)} 分钟`);
        if (isNum(nv.thm_temp2_total_time)) parts.push(`2: ${fmtInt(nv.thm_temp2_total_time)} 分钟`);
        items.push(smartMetric("热管理持续时间", parts.join(" · ")));
      }
    } else if (disk.type !== "virtual") {
      if (sm && isNum(sm.lifeRemainingPct)) items.push(smartMetric("剩余寿命百分比", sm.lifeRemainingPct, { format: fmtPct }));
      if (sm && isNum(sm.writtenBytes)) items.push(smartMetric("累计写入量", sm.writtenBytes, { format: fmtBytes }));
    }
    const block = metricBlock(items);
    if (!block) return false;
    replace(sections.type.body, block);
    return true;
  }

  function renderPerf(disk) {
    const io = disk.io;
    if (!io) return false;
    const items = [
      compactMetric("读取 IO 平均延迟", io.readAwaitMs, fmtMs),
      compactMetric("写入 IO 平均延迟", io.writeAwaitMs, fmtMs),
      compactMetric("合并平均延迟", io.awaitMs, fmtMs),
      compactMetric("磁盘繁忙率", io.utilPct, fmtPct),
      compactMetric("IO 队列深度", io.queueDepth, (v) => fmtNum(v, 2)),
      compactMetric("读吞吐", io.readBps, (v) => `${fmtBytes(v)}/s`),
      compactMetric("写吞吐", io.writeBps, (v) => `${fmtBytes(v)}/s`),
    ];
    if (isNum(io.readIops) || isNum(io.writeIops)) {
      const parts = [];
      if (isNum(io.readIops)) parts.push(`读 ${fmtNum(io.readIops, 1)}`);
      if (isNum(io.writeIops)) parts.push(`写 ${fmtNum(io.writeIops, 1)}`);
      items.push(smartMetric("IOPS", parts.join(" · ")));
    }
    const block = metricBlock(items);
    if (!block) return false;
    replace(sections.perf.body, block);
    return true;
  }

  function renderErrorLog(disk) {
    const sm = disk.smart;
    const log = sm && sm.errorLog;
    if (!log || !log.supported) return false;
    const entries = Array.isArray(log.entries) ? log.entries : [];
    const children = [];
    const countNode = isNum(log.count) ? smartMetric("错误日志条目数", log.count, { format: (v) => fmtInt(v) }) : null;
    if (countNode) children.push(countNode);
    if (entries.length) {
      const table = dataTable([
        { label: "错误编号", className: "num", value: (e) => (e.error_number != null ? String(e.error_number) : null) },
        { label: "运行小时", className: "num", value: (e) => (isNum(e.lifetime_hours) ? `${fmtInt(e.lifetime_hours)} h` : null) },
        { label: "状态", className: "mono small", value: (e) => (e.status != null ? String(e.status) : null) },
        { label: "消息", value: (e) => e.message || null },
      ], entries);
      if (table) children.push(table);
    }
    if (!children.length) return false;
    replace(sections.error.body, ...children);
    return true;
  }

  function buildHistoryBoxes(disk) {
    historyBoxes = [];
    historyBuiltFor = `${deviceName}|${disk.type}`;
    const defs = [
      { key: "temp", title: "温度", metric: "disk.temp_c", agg: "avg", unit: "c" },
      { key: "await", title: "合并 IO 延迟", metric: "disk.dev_await_ms", agg: "avg", unit: "ms" },
      { key: "raw", title: "读取 IO 延迟", metric: "disk.dev_read_await_ms", agg: "avg", unit: "ms" },
      { key: "waw", title: "写入 IO 延迟", metric: "disk.dev_write_await_ms", agg: "avg", unit: "ms" },
    ];
    if (disk.type !== "hdd") {
      defs.push({ key: "life", title: "SSD 剩余寿命", metric: "disk.ssd_life_remaining_pct", agg: "min", unit: "pct" });
      defs.push({ key: "written", title: "累计写入量", metric: "disk.total_written_bytes", agg: "max", unit: "bytes" });
    }
    if (disk.type === "hdd") {
      defs.push({ key: "realloc", title: "重映射扇区", metric: "disk.hdd_reallocated_sectors", agg: "max", unit: "count" });
      defs.push({ key: "pending", title: "待处理扇区", metric: "disk.hdd_pending_sectors", agg: "max", unit: "count" });
      defs.push({ key: "uncorr", title: "不可纠正扇区", metric: "disk.hdd_uncorrectable_sectors", agg: "max", unit: "count" });
    }
    if (disk.type === "nvme") {
      defs.push({ key: "media", title: "NVMe 介质错误", metric: "disk.nvme_media_errors", agg: "max", unit: "count" });
    }
    for (const def of defs) {
      const host = h("div", { class: "chart-host" });
      const boxEl = h("div", { class: "smart-chart-box", hidden: true },
        h("div", { class: "small muted" }, def.title), host);
      historyBoxes.push({ ...def, host, boxEl });
    }
    replace(historyEl, ...historyBoxes.map((b) => b.boxEl));
  }

  function renderLive() {
    if (!deviceName) return;
    const { disk } = currentDisk();
    const scroll = body.scrollTop;
    if (!disk) {
      replace(body, emptyBlock(`未找到磁盘 ${deviceName} 的实时数据`));
      body.scrollTop = scroll;
      return;
    }
    if (!sections || !sections.info.section.isConnected || !sections.info.body.isConnected) buildSkeleton();
    const visibility = {
      info: renderInfo(disk),
      type: renderTypeBlock(disk),
      perf: renderPerf(disk),
      error: renderErrorLog(disk),
    };
    for (const key of Object.keys(visibility)) sections[key].section.hidden = !visibility[key];
    liveHasContent = Object.values(visibility).some(Boolean);
    if (emptyEl) emptyEl.hidden = liveHasContent || !sections.history.section.hidden;
    body.scrollTop = scroll;
  }

  async function refreshHistory(force = false) {
    if (!deviceName) return;
    const gen = ++histGen;
    const { disk } = currentDisk();
    if (!disk) return;
    if (!sections || !sections.history.section.isConnected) {
      buildSkeleton();
      renderLive();
    }
    const builtKey = `${deviceName}|${disk.type}`;
    if (historyBuiltFor !== builtKey || !historyBoxes.length || historyBoxes.some((b) => !b.host.isConnected)) {
      buildHistoryBoxes(disk);
    }
    const metrics = [...new Set(historyBoxes.map((b) => b.metric))];
    try {
      const payload = await loadHistory(metrics, "avg,max,min", force);
      if (destroyed || gen !== histGen || !deviceName) return;
      const stableId = disk.stableId;
      const pickDev = (metric, agg = "avg") => pickSeries(payload, metric, agg)
        .filter((s) => {
          const lbl = s.labels || {};
          if (lbl.disk && stableId) return lbl.disk === stableId;
          if (lbl.dev) return lbl.dev === deviceName;
          return true;
        });
      const maxOfSeries = (series) => {
        let max = null;
        for (const s of series) for (const v of s.values) if (isNum(v) && (max === null || v > max)) max = v;
        return max;
      };
      let maxTemp = maxOfSeries(pickDev("disk.temp_c", "max"));
      if (maxTemp === null) maxTemp = maxOfSeries(pickDev("disk.temp_c", "avg"));
      if (maxTemp !== null && maxTemp !== windowMaxTemp) {
        windowMaxTemp = maxTemp;
        const scroll = body.scrollTop;
        renderLive();
        body.scrollTop = scroll;
      }
      let anyVisible = false;
      for (const box of historyBoxes) {
        const series = pickDev(box.metric, box.agg).map((s) => ({ ...s, label: deviceName }));
        const ok = lineChart(box.host, {
          unit: box.unit,
          height: 150,
          timestamps: payload.timestamps || [],
          stepSec: payload.step_sec || null,
          series,
          forceLegend: series.length > 1,
        });
        box.boxEl.hidden = !ok;
        anyVisible = anyVisible || ok;
      }
      sections.history.section.hidden = !anyVisible;
      if (emptyEl) emptyEl.hidden = liveHasContent || anyVisible;
    } catch (err) {
      if (destroyed || gen !== histGen) return;
      historyBuiltFor = null;
      for (const box of historyBoxes) box.boxEl.hidden = true;
      if (sections) {
        sections.history.section.hidden = false;
        const failure = h("div", { class: "section-note" }, pill("crit", `历史加载失败：${err.message || "请求失败"}`, "triangle-alert"));
        replace(sections.history.body, failure);
        if (emptyEl) emptyEl.hidden = true;
      }
    }
  }

  return {
    open(name) {
      if (!name) return;
      if (dialog.open && deviceName === name) {
        renderLive();
        refreshHistory(true);
        return;
      }
      deviceName = name;
      windowMaxTemp = null;
      historyBuiltFor = null;
      title.textContent = `磁盘详情 · ${hostname} / ${name}`;
      buildSkeleton();
      renderLive();
      if (!dialog.open) dialog.showModal();
      refreshHistory(false);
    },
    close() { dialog.close(); },
    isOpen() { return dialog.open && Boolean(deviceName); },
    updateLive() {
      if (!dialog.open || !deviceName) return;
      renderLive();
    },
    update() {
      if (!dialog.open || !deviceName) return;
      renderLive();
      return refreshHistory(true);
    },
    destroy() {
      destroyed = true;
      histGen += 1;
      if (dialog.open) dialog.close();
      dialog.remove();
    },
  };
}
