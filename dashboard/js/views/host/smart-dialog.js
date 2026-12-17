// SMART disk detail dialog. Refreshes in place while open (scroll position is preserved).

import {
  adaptStorage, DISK_IFACE_LABEL, DISK_TYPE_LABEL,
} from "../../core/adapt.js";
import { h, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtHours, fmtInt, fmtMs, fmtNum, fmtPct, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { emptyBlock, icon, missing, pill } from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

const HDD_METRICS = [
  ["读取错误率 (01)", "01"],
  ["重映射扇区数 (05)", "05"],
  ["氦气水平 (22)", "22", "仅氦气盘 / 设备未报告"],
  ["报告的不可纠正错误 (187)", "187"],
  ["命令超时 (188)", "188"],
  ["磁头加载 / 卸载次数 (193)", "193"],
  ["重映射事件数 (196)", "196"],
  ["当前待处理扇区数 (197)", "197"],
  ["离线不可纠正扇区数 (198)", "198"],
  ["接口 CRC 错误 (199)", "199"],
];

function smartMetric(label, value, { format, miss, sub } = {}) {
  const hasValue = value !== null && value !== undefined && !(typeof value === "number" && !Number.isFinite(value));
  const v = h("span", { class: "v" });
  if (hasValue) v.append(format ? format(value) : value);
  else v.append(missing(miss || { kind: "unavailable", note: "设备未报告" }));
  const el = h("div", { class: `smart-metric ${hasValue ? "" : "is-missing"}` }, h("span", { class: "k" }, label), v);
  if (sub) el.append(h("span", { class: "na-note" }, sub));
  return el;
}

function healthNode(disk) {
  const sm = disk.smart;
  if (!sm) return missing({ kind: "not_collected", note: "未采集" });
  if (sm.state === "sleeping") return missing({ kind: "unavailable", note: "休眠未唤醒" });
  if (sm.state === "open_failed") return missing({ kind: "unavailable", note: "设备打开失败" });
  if (sm.state === "error" || sm.state === "unavailable") return missing({ kind: "unavailable", note: "采集失败" });
  if (sm.state === "unsupported") return missing({ kind: "unsupported", note: "设备不支持" });
  if (sm.state !== "active") return missing({ kind: "unavailable", note: "状态未知" });
  if (sm.passed === true) return pill("ok", "健康", "check");
  if (sm.passed === false) return pill("crit", "异常", "triangle-alert");
  return missing({ kind: "unavailable", note: "健康未知" });
}

function valueOrMissing(value, miss = { kind: "unavailable", note: "设备未报告" }) {
  return value === null || value === undefined ? missing(miss) : value;
}

export function createSmartDialog({ hostname, prefs, getCur, getInv, loadHistory }) {
  const dialog = h("dialog", { class: "modal smart-dialog" });
  const title = h("h3", null, "SMART 磁盘详情");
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
  let infoEl = null;
  let typeEl = null;
  let perfEl = null;
  let errorEl = null;
  let historyEl = null;

  closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (ev) => { if (ev.target === dialog) dialog.close(); });
  dialog.addEventListener("close", () => { deviceName = null; });

  function currentDisk() {
    const storage = adaptStorage(getCur(), getInv());
    const disk = storage.disks.find((d) => d.name === deviceName);
    return { storage, disk };
  }

  function buildSkeleton() {
    infoEl = h("div", { class: "smart-metrics" });
    typeEl = h("div", { class: "smart-metrics" });
    perfEl = h("div", { class: "smart-metrics" });
    errorEl = h("div", { class: "stack" });
    historyEl = h("div", { class: "smart-charts" });
    const note = h("div", { class: "section-note" },
      "缺失数据保持空缺、不插值；未观测时段与设备不支持的指标显示为空状态。");
    replace(
      body,
      h("section", { class: "smart-section" }, h("h4", null, icon("info", 14), "通用设备信息"), infoEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("hard-drive", 14), "按盘类型指标"), typeEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("activity", 14), "磁盘运行性能"), perfEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("triangle-alert", 14), "SMART 错误日志"), errorEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("activity", 14), "磁盘历史趋势及诊断"), note, historyEl),
    );
  }

  function renderInfo(disk) {
    const sm = disk.smart;
    const iface = disk.iface ? (DISK_IFACE_LABEL[disk.iface] || disk.iface) : (sm && sm.protocol);
    const protocol = [DISK_TYPE_LABEL[disk.type] || disk.type, iface].filter(Boolean).join(" · ");
    let maxTempValue = sm ? sm.maxTempC : null;
    let maxTempSub = null;
    if (!isNum(maxTempValue) && windowMaxTemp !== null) {
      maxTempValue = windowMaxTemp;
      maxTempSub = "当前时间窗最高温（设备未报告历史最高温）";
    }
    const collected = sm && isNum(sm.collectedAt) ? fmtDateTime(sm.collectedAt * 1000) : null;
    const attempted = sm && isNum(sm.lastAttemptAt) ? fmtDateTime(sm.lastAttemptAt * 1000) : null;
    const items = [
      smartMetric("型号", (disk.model || (sm && sm.model)) || null, { miss: { kind: "unavailable", note: "未报告" } }),
      smartMetric("序列号", (disk.serial || (sm && sm.serial)) || null, { miss: { kind: "unavailable", note: "未报告" } }),
      smartMetric("标称容量", disk.sizeBytes, { format: fmtBytes, miss: { kind: "unavailable", note: "未报告" } }),
      smartMetric("接口协议", protocol || null, { miss: { kind: "unavailable", note: "未报告" } }),
      smartMetric("SMART 综合健康状态", healthNode(disk), {}),
      smartMetric("当前温度", sm ? sm.tempC : null, { format: fmtTemp }),
      smartMetric("历史最高温度", maxTempValue, { format: fmtTemp, sub: maxTempSub }),
      smartMetric("累计通电时间", sm ? sm.powerOnHours : null, { format: fmtHours }),
      smartMetric("累计通电次数", sm ? sm.powerCycles : null, { format: (v) => fmtInt(v) }),
      smartMetric("最近 SMART 采集时间", collected, { miss: { kind: "unavailable", note: "尚无有效采集" } }),
    ];
    if (attempted) {
      items.push(h("div", { class: "smart-metric" },
        h("span", { class: "k" }, "最近尝试时间"),
        h("span", { class: "v small" }, attempted),
        sm && sm.state && sm.state !== "active" ? h("span", { class: "na-note" }, `当前状态：${sm.state}`) : null,
      ));
    }
    replace(infoEl, ...items);
  }

  function renderTypeBlock(disk) {
    const sm = disk.smart;
    if (disk.type === "hdd") {
      const hdd = (sm && sm.hdd) || {};
      const nodes = HDD_METRICS.map(([label, key, note]) => smartMetric(label, hdd[key], {
        format: (v) => fmtInt(v),
        miss: { kind: key === "22" ? "unsupported" : "unavailable", note: note || "设备未报告" },
      }));
      nodes.push(smartMetric("主轴转速", hdd.rpm ?? (sm && sm.rotationRate), {
        format: (v) => `${fmtInt(v)} rpm`, miss: { kind: "unavailable", note: "设备未报告" },
      }));
      const attrs = sm && sm.ataAttributes && Object.keys(sm.ataAttributes).length
        ? ataTable(sm.ataAttributes) : null;
      replace(typeEl, ...nodes);
      if (attrs) {
        typeEl.append(h("div", { class: "role-sub", style: { gridColumn: "1 / -1" } }, h("h4", null, "ATA 原始属性及标准化值"), attrs));
      }
      return;
    }
    if (disk.type === "ssd") {
      const sata = (sm && sm.sata) || null;
      const notes = [];
      if (sata && sata.vendor_supported === false) {
        notes.push(h("div", { class: "section-note", style: { gridColumn: "1 / -1" } },
          "未识别的 SATA SSD 型号/厂商，未使用通用属性 ID 强行推断寿命或写入量；仅展示设备可确认的原始属性。"));
      }
      const nodes = [
        smartMetric("剩余寿命百分比", sata ? sata.life_remaining_pct : null, { format: fmtPct }),
        smartMetric("累计主机写入量", sata ? sata.host_writes_bytes : null, { format: fmtBytes }),
        smartMetric("累计 NAND 写入量", sata ? sata.nand_writes_bytes : null, { format: fmtBytes }),
        smartMetric("备用块余量", sata ? sata.available_spare : null, { format: (v) => fmtInt(v) }),
        smartMetric("擦写次数", sata ? sata.pe_cycles : null, { format: (v) => fmtInt(v) }),
        smartMetric("不可纠正错误", sata ? sata.uncorrectable_errors : null, { format: (v) => fmtInt(v) }),
        smartMetric("接口 CRC 错误", sata ? sata.crc_errors : null, { format: (v) => fmtInt(v) }),
        smartMetric("异常断电次数", sata ? sata.unsafe_shutdowns : null, { format: (v) => fmtInt(v) }),
      ];
      replace(typeEl, ...notes, ...nodes);
      if (sata && sata.vendor_profile) {
        typeEl.append(h("div", { class: "section-note", style: { gridColumn: "1 / -1" } }, `SATA 厂商语义配置：${sata.vendor_profile}`));
      }
      const attrs = sm && sm.ataAttributes && Object.keys(sm.ataAttributes).length
        ? ataTable(sm.ataAttributes) : null;
      if (attrs) typeEl.append(h("div", { class: "role-sub", style: { gridColumn: "1 / -1" } }, h("h4", null, "ATA 原始属性及标准化值"), attrs));
      return;
    }
    if (disk.type === "nvme") {
      const nv = (sm && sm.nvme) || {};
      const sensors = Array.isArray(nv.temperature_sensors) && nv.temperature_sensors.length
        ? nv.temperature_sensors.map((v) => fmtTemp(v)).join(" / ") : null;
      replace(typeEl,
        smartMetric("Percentage Used 寿命消耗", nv.percentage_used, { format: (v) => fmtPct(v) }),
        smartMetric("累计写入量", sm ? sm.writtenBytes : null, { format: fmtBytes }),
        smartMetric("Critical Warning 关键警告", nv.critical_warning, { format: (v) => fmtInt(v) }),
        smartMetric("Available Spare 可用备用空间", nv.available_spare, { format: (v) => fmtInt(v) }),
        smartMetric("Available Spare Threshold", nv.available_spare_threshold, { format: (v) => fmtInt(v) }),
        smartMetric("介质与数据完整性错误", nv.media_errors, { format: (v) => fmtInt(v) }),
        smartMetric("错误日志条目数", nv.num_err_log_entries, { format: (v) => fmtInt(v) }),
        smartMetric("各温度传感器读数", sensors),
        smartMetric("警告温度累计时间", nv.warning_temp_time, { format: (v) => `${fmtInt(v)} 分钟` }),
        smartMetric("临界温度累计时间", nv.critical_comp_time, { format: (v) => `${fmtInt(v)} 分钟` }),
        smartMetric("热管理触发次数 (Sensor 1 / 2)", isNum(nv.thm_temp1_trans_count) || isNum(nv.thm_temp2_trans_count)
          ? `${fmtInt(nv.thm_temp1_trans_count)} / ${fmtInt(nv.thm_temp2_trans_count)}` : null),
        smartMetric("热管理持续时间 (Sensor 1 / 2)", isNum(nv.thm_temp1_total_time) || isNum(nv.thm_temp2_total_time)
          ? `${fmtInt(nv.thm_temp1_total_time)} / ${fmtInt(nv.thm_temp2_total_time)} 分钟` : null),
      );
      return;
    }
    if (disk.type === "virtual") {
      replace(typeEl, emptyBlock("虚拟磁盘不提供 SMART 指标"));
      return;
    }
    replace(typeEl,
      h("div", { class: "section-note", style: { gridColumn: "1 / -1" } }, "磁盘类型未知，仅展示已采集的 SMART 基础字段。"),
      smartMetric("剩余寿命百分比", sm ? sm.lifeRemainingPct : null, { format: fmtPct }),
      smartMetric("累计写入量", sm ? sm.writtenBytes : null, { format: fmtBytes }),
    );
  }

  function ataTable(attrs) {
    const rows = Object.entries(attrs)
      .sort(([a], [b]) => String(a).localeCompare(String(b)))
      .map(([, a]) => h("tr", null,
        h("td", { class: "mono" }, String(a.id ?? "").padStart(2, "0")),
        h("td", null, a.name || "—"),
        h("td", { class: "r num" }, isNum(a.value) ? String(a.value) : "—"),
        h("td", { class: "r num" }, isNum(a.worst) ? String(a.worst) : "—"),
        h("td", { class: "r num" }, isNum(a.thresh) ? String(a.thresh) : "—"),
        h("td", { class: "r num" }, isNum(a.raw) ? fmtInt(a.raw) : "—"),
        h("td", { class: "mono small" }, a.raw_string || "—"),
      ));
    return h("div", { class: "table-wrap glass-inset" },
      h("table", { class: "table" },
        h("thead", null, h("tr", null,
          h("th", null, "ID"), h("th", null, "属性"), h("th", { class: "r" }, "值"),
          h("th", { class: "r" }, "最差"), h("th", { class: "r" }, "阈值"),
          h("th", { class: "r" }, "Raw"), h("th", null, "Raw 字符串"),
        )),
        h("tbody", null, ...rows),
      ));
  }

  function renderPerf(disk) {
    const io = disk.io;
    replace(perfEl,
      smartMetric("读取 IO 平均延迟", io ? io.readAwaitMs : null, { format: fmtMs }),
      smartMetric("写入 IO 平均延迟", io ? io.writeAwaitMs : null, { format: fmtMs }),
      smartMetric("合并平均延迟 (await_ms)", io ? io.awaitMs : null, { format: fmtMs }),
      smartMetric("磁盘繁忙率 (util_pct)", io ? io.utilPct : null, { format: fmtPct }),
      smartMetric("IO 队列深度 (queue_depth)", io ? io.queueDepth : null, { format: (v) => fmtNum(v, 2) }),
      smartMetric("读吞吐", io ? io.readBps : null, { format: (v) => `${fmtBytes(v)}/s` }),
      smartMetric("写吞吐", io ? io.writeBps : null, { format: (v) => `${fmtBytes(v)}/s` }),
      smartMetric("读 / 写 IOPS", io && (isNum(io.readIops) || isNum(io.writeIops))
        ? `${fmtNum(io.readIops, 1)} / ${fmtNum(io.writeIops, 1)}` : null),
    );
  }

  function renderErrorLog(disk) {
    const sm = disk.smart;
    const log = sm && sm.errorLog;
    if (!log || !log.supported) {
      replace(errorEl, emptyBlock("设备未提供 SMART 错误日志"));
      return;
    }
    const entries = Array.isArray(log.entries) ? log.entries : [];
    if (!entries.length) {
      replace(errorEl, emptyBlock(`设备支持 SMART 错误日志，当前记录数：${fmtInt(log.count || 0)}`));
      return;
    }
    const rows = entries.map((e) => h("tr", null,
      h("td", { class: "num" }, e.error_number != null ? String(e.error_number) : "—"),
      h("td", { class: "num" }, e.lifetime_hours != null ? `${e.lifetime_hours} h` : "—"),
      h("td", { class: "mono small" }, e.status != null ? String(e.status) : "—"),
      h("td", null, e.message || "—"),
    ));
    replace(errorEl,
      h("div", { class: "small muted" }, `错误日志条目数：${fmtInt(log.count || entries.length)}`),
      h("div", { class: "table-wrap glass-inset" },
        h("table", { class: "table" },
          h("thead", null, h("tr", null, h("th", null, "错误编号"), h("th", null, "运行小时"), h("th", null, "状态"), h("th", null, "消息"))),
          h("tbody", null, ...rows),
        )),
    );
  }

  function buildHistoryBoxes(disk) {
    historyBoxes = [];
    historyBuiltFor = `${deviceName}|${disk.type}`;
    const defs = [
      { key: "temp", title: "温度 (disk.temp_c)", metric: "disk.temp_c", agg: "avg", unit: "c" },
      { key: "await", title: "合并 IO 延迟 (disk.dev_await_ms)", metric: "disk.dev_await_ms", agg: "avg", unit: "ms" },
      { key: "raw", title: "读取 IO 延迟", metric: "disk.dev_read_await_ms", agg: "avg", unit: "ms" },
      { key: "waw", title: "写入 IO 延迟", metric: "disk.dev_write_await_ms", agg: "avg", unit: "ms" },
    ];
    if (disk.type !== "hdd") {
      defs.push({ key: "life", title: "SSD 剩余寿命 (%)", metric: "disk.ssd_life_remaining_pct", agg: "min", unit: "pct" });
      defs.push({ key: "written", title: "累计写入量", metric: "disk.total_written_bytes", agg: "max", unit: "bytes" });
    }
    if (disk.type === "hdd") {
      defs.push({ key: "realloc", title: "重映射扇区 (05)", metric: "disk.hdd_reallocated_sectors", agg: "max", unit: "count" });
      defs.push({ key: "pending", title: "待处理扇区 (197)", metric: "disk.hdd_pending_sectors", agg: "max", unit: "count" });
      defs.push({ key: "uncorr", title: "不可纠正扇区 (198)", metric: "disk.hdd_uncorrectable_sectors", agg: "max", unit: "count" });
    }
    if (disk.type === "nvme") {
      defs.push({ key: "media", title: "NVMe 介质错误", metric: "disk.nvme_media_errors", agg: "max", unit: "count" });
    }
    const nodes = [];
    for (const def of defs) {
      const chartHost = h("div", { class: "chart-host" });
      historyBoxes.push({ ...def, host: chartHost });
      nodes.push(h("div", { class: "smart-chart-box" }, h("div", { class: "small muted" }, def.title), chartHost));
    }
    replace(historyEl, ...nodes);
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
    if (!infoEl || !infoEl.isConnected) buildSkeleton();
    renderInfo(disk);
    renderTypeBlock(disk);
    renderPerf(disk);
    renderErrorLog(disk);
    body.scrollTop = scroll;
  }

  async function refreshHistory(force = false) {
    if (!deviceName) return;
    const gen = ++histGen;
    const { disk } = currentDisk();
    if (!disk) return;
    if (!historyEl || !historyEl.isConnected) {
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
        renderInfo(disk);
        body.scrollTop = scroll;
      }
      for (const box of historyBoxes) {
        const series = pickDev(box.metric, box.agg).map((s) => ({ ...s, label: deviceName }));
        lineChart(box.host, {
          unit: box.unit,
          height: 150,
          timestamps: payload.timestamps || [],
          stepSec: payload.step_sec || null,
          series,
          forceLegend: series.length > 1,
          empty: { text: "该时间范围暂无观测数据", kind: "unavailable" },
        });
      }
    } catch (err) {
      if (destroyed || gen !== histGen) return;
      for (const box of historyBoxes) {
        replace(box.host, emptyBlock(`历史加载失败：${err.message || "请求失败"}`));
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
      title.textContent = `SMART 磁盘详情 · ${hostname} / ${name}`;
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
