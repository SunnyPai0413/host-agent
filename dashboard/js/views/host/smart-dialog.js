// SMART disk detail dialog. Refreshes in place while open (scroll position is preserved).

import {
  adaptStorage, DISK_IFACE_LABEL, DISK_TYPE_LABEL,
} from "../../core/adapt.js";
import { h, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtHours, fmtMs, fmtNum, fmtPct, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { emptyBlock, icon, missing, pill } from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

const HDD_METRICS = [
  ["重映射扇区数 (05)", "smart.hdd.05"],
  ["当前待处理扇区数 (197)", "smart.hdd.197"],
  ["离线不可纠正扇区数 (198)", "smart.hdd.198"],
  ["重映射事件数 (196)", "smart.hdd.196"],
  ["报告的不可纠正错误 (187)", "smart.hdd.187"],
  ["接口 CRC 错误 (199)", "smart.hdd.199"],
  ["磁头加载 / 卸载次数 (193)", "smart.hdd.193"],
  ["氦气水平 (22)", "smart.hdd.22", "仅氦气盘；设备不支持时不可用"],
  ["主轴转速", "smart.hdd.rpm"],
  ["读取错误率 (01)", "smart.hdd.01"],
  ["命令超时 (188)", "smart.hdd.188"],
];

const SATA_METRICS = [
  ["累计 NAND 写入量", "smart.sata.nand_writes"],
  ["备用块余量", "smart.sata.spare"],
  ["擦写次数", "smart.sata.pe_cycles"],
  ["不可纠正错误", "smart.sata.uncorrectable"],
  ["接口 CRC 错误", "smart.sata.crc"],
  ["异常断电次数", "smart.sata.unsafe_shutdown"],
];

const NVME_METRICS = [
  ["Critical Warning 关键警告", "smart.nvme.critical_warning"],
  ["Available Spare 可用备用空间", "smart.nvme.spare"],
  ["Available Spare Threshold", "smart.nvme.spare_threshold"],
  ["介质与数据完整性错误", "smart.nvme.media_errors"],
  ["错误日志条目数", "smart.nvme.error_log"],
  ["各温度传感器读数", "smart.nvme.sensors"],
  ["警告温度累计时间", "smart.nvme.warn_time"],
  ["临界温度累计时间", "smart.nvme.crit_time"],
  ["热管理触发次数及持续时间", "smart.nvme.thermal"],
];

function smartMetric(label, value, { format, miss } = {}) {
  const hasValue = value !== null && value !== undefined && !(typeof value === "number" && !Number.isFinite(value));
  const v = h("span", { class: "v" });
  if (hasValue) v.append(format ? format(value) : value);
  else v.append(missing(miss || { kind: "not_collected", note: "未采集" }));
  return h("div", { class: `smart-metric ${hasValue ? "" : "is-missing"}` }, h("span", { class: "k" }, label), v);
}

function healthNode(disk) {
  const sm = disk.smart;
  if (!sm) return missing({ kind: "not_collected", note: "未采集" });
  if (sm.state === "sleeping") return missing({ kind: "unavailable", note: "休眠未唤醒" });
  if (sm.state === "unavailable") return missing({ kind: "unavailable", note: "读取失败" });
  if (sm.passed === true) return pill("ok", "健康", "check");
  if (sm.passed === false) return pill("crit", "异常", "triangle-alert");
  return missing({ kind: "unavailable", note: "未提供健康状态" });
}

function smartMetricsGrid(items) {
  return h("div", { class: "smart-metrics" }, items);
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
    historyEl = h("div", { class: "smart-charts" });
    const note = h("div", { class: "section-note" },
      "缺失数据保持空缺、不插值；坏扇区、介质错误与错误日志尚未采集。");
    replace(
      body,
      h("section", { class: "smart-section" }, h("h4", null, icon("info", 14), "通用设备信息"), infoEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("hard-drive", 14), "按盘类型指标"), typeEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("activity", 14), "磁盘运行性能"), perfEl),
      h("section", { class: "smart-section" }, h("h4", null, icon("activity", 14), "磁盘历史趋势及诊断"), note, historyEl),
    );
  }

  function renderInfo(disk) {
    const sm = disk.smart;
    const iface = disk.iface ? (DISK_IFACE_LABEL[disk.iface] || disk.iface) : null;
    const protocol = [DISK_TYPE_LABEL[disk.type] || disk.type, iface].filter(Boolean).join(" · ");
    const maxTempNode = windowMaxTemp !== null
      ? h("span", { class: "v" }, `${fmtTemp(windowMaxTemp)}`, h("span", { class: "na-note" }, "当前时间窗最高温（历史最高温尚未采集）"))
      : null;
    const items = [
      smartMetric("型号", disk.model || null, { miss: { kind: "not_collected", note: "未采集" } }),
      smartMetric("序列号", disk.serial || null, { miss: { kind: "not_collected", note: "未采集" } }),
      smartMetric("标称容量", disk.sizeBytes, { format: fmtBytes, miss: { kind: "not_collected", note: "未采集" } }),
      smartMetric("接口协议", protocol || null, { miss: { kind: "not_collected", note: "未采集" } }),
      smartMetric("SMART 综合健康状态", healthNode(disk), {}),
      smartMetric("当前温度", sm ? sm.tempC : null, { format: fmtTemp, miss: { kind: "not_collected", note: "未采集" } }),
    ];
    // Max temp has a dedicated gap id.
    if (windowMaxTemp !== null) {
      items.push(h("div", { class: "smart-metric" }, h("span", { class: "k" }, "历史最高温度"), maxTempNode));
    } else {
      items.push(smartMetric("历史最高温度", null, { miss: { kind: "not_collected", gap: "disk.max_temp" } }));
    }
    items.push(
      smartMetric("累计通电时间", sm ? sm.powerOnHours : null, { format: fmtHours, miss: { kind: "not_collected", note: "未采集" } }),
      smartMetric("累计通电次数", null, { miss: { kind: "not_collected", gap: "disk.power_cycles" } }),
      smartMetric("最近 SMART 采集时间", null, { miss: { kind: "not_collected", gap: "disk.smart_collected_at" } }),
    );
    replace(infoEl, ...items);
  }

  function renderTypeBlock(disk) {
    const sm = disk.smart;
    if (disk.type === "hdd") {
      replace(typeEl, ...HDD_METRICS.map(([label, gap, note]) => smartMetric(label, null, {
        miss: { kind: "not_collected", gap, note: note || true },
      })));
      return;
    }
    if (disk.type === "ssd") {
      replace(typeEl,
        smartMetric("剩余寿命百分比", sm ? sm.lifeRemainingPct : null, {
          format: fmtPct, miss: { kind: "not_collected", note: "未采集" },
        }),
        smartMetric("累计主机写入量", sm ? sm.writtenBytes : null, {
          format: fmtBytes, miss: { kind: "not_collected", note: "未采集" },
        }),
        ...SATA_METRICS.map(([label, gap]) => smartMetric(label, null, {
          miss: { kind: "not_collected", gap },
        })),
      );
      return;
    }
    if (disk.type === "nvme") {
      const usedPct = sm && isNum(sm.lifeRemainingPct) ? Math.max(0, Math.min(100, 100 - sm.lifeRemainingPct)) : null;
      replace(typeEl,
        smartMetric("Percentage Used 寿命消耗", usedPct, {
          format: fmtPct, miss: { kind: "unavailable", note: "未提供" },
        }),
        smartMetric("累计写入量", sm ? sm.writtenBytes : null, {
          format: fmtBytes, miss: { kind: "not_collected", note: "未采集" },
        }),
        ...NVME_METRICS.map(([label, gap]) => smartMetric(label, null, {
          miss: { kind: "not_collected", gap },
        })),
      );
      return;
    }
    if (disk.type === "virtual") {
      replace(typeEl, emptyBlock("虚拟磁盘不提供 SMART 指标"));
      return;
    }
    replace(typeEl,
      h("div", { class: "section-note", style: { gridColumn: "1 / -1" } }, "磁盘类型未知，仅展示已采集的 SMART 基础字段。"),
      smartMetric("剩余寿命百分比", sm ? sm.lifeRemainingPct : null, {
        format: fmtPct, miss: { kind: "not_collected", note: "未采集" },
      }),
      smartMetric("累计写入量", sm ? sm.writtenBytes : null, {
        format: fmtBytes, miss: { kind: "not_collected", note: "未采集" },
      }),
    );
  }

  function renderPerf(disk) {
    const io = disk.io;
    replace(perfEl,
      smartMetric("读取 IO 平均延迟", null, { miss: { kind: "not_collected", gap: "disk.read_await" } }),
      smartMetric("写入 IO 平均延迟", null, { miss: { kind: "not_collected", gap: "disk.write_await" } }),
      smartMetric("合并平均延迟 (await_ms)", io ? io.awaitMs : null, {
        format: fmtMs, miss: { kind: "not_collected", note: "未采集" },
      }),
      smartMetric("磁盘繁忙率 (util_pct)", io ? io.utilPct : null, {
        format: fmtPct, miss: { kind: "not_collected", note: "未采集" },
      }),
      smartMetric("IO 队列深度 (queue_depth)", io ? io.queueDepth : null, {
        format: (v) => fmtNum(v, 2), miss: { kind: "not_collected", note: "未采集" },
      }),
      smartMetric("读吞吐", io ? io.readBps : null, {
        format: (v) => `${fmtBytes(v)}/s`, miss: { kind: "not_collected", note: "未采集" },
      }),
      smartMetric("写吞吐", io ? io.writeBps : null, {
        format: (v) => `${fmtBytes(v)}/s`, miss: { kind: "not_collected", note: "未采集" },
      }),
    );
  }

  function buildHistoryBoxes(disk) {
    historyBoxes = [];
    historyBuiltFor = `${deviceName}|${disk.type}`;
    const defs = [
      { key: "temp", title: "温度 (disk.temp_c)", metric: "disk.temp_c", agg: "avg", unit: "c" },
    ];
    if (disk.type !== "hdd") {
      defs.push({ key: "life", title: "SSD 剩余寿命 (%)", metric: "disk.ssd_life_remaining_pct", agg: "min", unit: "pct" });
      defs.push({ key: "written", title: "累计写入量", metric: "disk.total_written_bytes", agg: "max", unit: "bytes" });
    }
    defs.push({ key: "await", title: "IO 平均延迟 (disk.dev_await_ms)", metric: "disk.dev_await_ms", agg: "avg", unit: "ms" });

    const nodes = [];
    for (const def of defs) {
      const chartHost = h("div", { class: "chart-host" });
      historyBoxes.push({ ...def, host: chartHost });
      nodes.push(h("div", { class: "smart-chart-box" }, h("div", { class: "small muted" }, def.title), chartHost));
    }
    for (const [label, gap] of [
      ["坏扇区变化趋势", "disk.bad_sector_trend"],
      ["介质错误变化趋势", "disk.media_error_trend"],
      ["SMART 错误日志", "disk.error_log"],
    ]) {
      nodes.push(h("div", { class: "smart-empty" }, h("strong", { class: "small" }, label),
        missing({ kind: "not_collected", gap })));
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
    const metrics = ["disk.temp_c", "disk.dev_await_ms"];
    if (disk.type !== "hdd") metrics.push("disk.ssd_life_remaining_pct", "disk.total_written_bytes");
    try {
      const payload = await loadHistory(metrics, "avg,max,min", force);
      if (destroyed || gen !== histGen || !deviceName) return;
      const pickDev = (metric, agg = "avg") => pickSeries(payload, metric, agg)
        .filter((s) => !s.labels?.dev || s.labels.dev === deviceName);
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
