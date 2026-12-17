// Host detail · Storage tab: ZFS pools, mounts, physical disks and SMART entry points.

import {
  adaptStorage, DISK_TYPE_LABEL,
} from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtMs, fmtPct, fmtRate, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { levelHigh, THRESHOLDS } from "../../core/status.js";
import {
  chip, emptyBlock, missing, panel, pill, progress, tile, tiles,
} from "../../ui/components.js";
import { lineChart } from "../../ui/charts.js";

function poolHealthPill(health) {
  if (!health) return missing({ kind: "not_collected", note: "未提供" });
  const hStr = String(health).toUpperCase();
  if (hStr === "ONLINE") return pill("ok", "ONLINE");
  if (["DEGRADED", "FAULTED", "UNAVAIL", "REMOVED"].includes(hStr)) return pill("crit", hStr);
  return pill("warn", hStr);
}

function smartHealthNode(disk) {
  const sm = disk.smart;
  if (!sm) return missing({ kind: "not_collected", note: "未采集" });
  if (sm.state === "sleeping") return pill("warn", "休眠未唤醒");
  if (sm.state === "open_failed") return missing({ kind: "unavailable", note: "设备打开失败" });
  if (sm.state === "error" || sm.state === "unavailable") return missing({ kind: "unavailable", note: "采集失败" });
  if (sm.state === "unsupported") return missing({ kind: "unsupported", note: "设备不支持" });
  if (sm.state !== "active") return missing({ kind: "unavailable", note: "状态未知" });
  if (sm.passed === true) return pill("ok", "健康");
  if (sm.passed === false) return pill("crit", "异常");
  return missing({ kind: "unavailable", note: "健康未知" });
}

function vdevList(vdevs) {
  if (!vdevs || !vdevs.length) return null;
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "vdev"), h("th", null, "类型"), h("th", null, "状态"),
        h("th", { class: "r" }, "读错"), h("th", { class: "r" }, "写错"), h("th", { class: "r" }, "校验错"),
      )),
      h("tbody", null, ...vdevs.map((v) => h(
        "tr", { class: v.state && String(v.state).toUpperCase() !== "ONLINE" ? "row-crit" : "" },
        h("td", { class: "mono" }, v.name),
        h("td", null, chip(v.type || "disk")),
        h("td", null, String(v.state || "—").toUpperCase() === "ONLINE" ? pill("ok", v.state) : pill("crit", v.state || "未知")),
        h("td", { class: "r num" }, isNum(v.readErrors) ? String(v.readErrors) : "—"),
        h("td", { class: "r num" }, isNum(v.writeErrors) ? String(v.writeErrors) : "—"),
        h("td", { class: "r num" }, isNum(v.cksumErrors) ? String(v.cksumErrors) : "—"),
      ))),
    ));
}

function raidList(raid) {
  if (!raid || !raid.length) return null;
  return h("div", { class: "role-list" }, ...raid.map((a) => h("div", { class: `role-list-item ${a.degraded ? "row-crit" : ""}` },
    h("strong", { class: "mono" }, a.name),
    chip(a.level || "raid"),
    a.degraded ? pill("crit", "降级") : pill("ok", a.state || "active"),
    h("span", { class: "small muted grow" }, (a.devices || []).map((d) => `${d.name}${d.state === "failed" ? "(F)" : ""}`).join(" · ")),
    a.sync ? h("span", { class: "small num" }, a.sync) : null,
  )));
}

function mirrorList(mirrors) {
  const entries = Object.entries(mirrors || {});
  if (!entries.length) return null;
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "镜像"), h("th", null, "状态"), h("th", null, "进度"), h("th", null, "速度"),
        h("th", null, "已传输"), h("th", null, "退出码"),
      )),
      h("tbody", null, ...entries.map(([name, m]) => h(
        "tr", null,
        h("td", { class: "mono" }, name),
        h("td", null, m.running ? pill("info", "同步中") : pill(m.result === "success" ? "ok" : "warn", m.active_state || m.result || "未知")),
        h("td", { class: "num" }, isNum(m.progress_pct) ? `${m.progress_pct}%` : "—"),
        h("td", { class: "num" }, m.speed || "—"),
        h("td", { class: "num" }, isNum(m.transferred_bytes) ? fmtBytes(m.transferred_bytes) : "—"),
        h("td", { class: "num" }, isNum(m.last_exit_code) ? String(m.last_exit_code) : "—"),
      ))),
    ));
}

function poolCards(storage) {
  if (!storage.pools.length) return emptyBlock("未发现 ZFS 存储池（或主机未启用 storage 角色）");
  return h("div", { class: "storage-grid" }, ...storage.pools.map((p) => {
    const level = levelHigh(p.usedPct, THRESHOLDS.storage);
    const io = storage.poolIo ? storage.poolIo[p.name] : null;
    const head = h("div", { class: "disk-card-head" },
      h("strong", { class: "disk-name" }, p.name),
      poolHealthPill(p.health),
    );
    const kv = h("dl", { class: "kv" },
      h("dt", null, "已用 / 总容量"), h("dd", null, `${fmtBytes(p.allocBytes)} / ${fmtBytes(p.sizeBytes)}`),
      h("dt", null, "剩余空间"), h("dd", null, fmtBytes(p.freeBytes)),
      h("dt", null, "Scrub / Resilver"), h("dd", null, p.scrubbing ? pill("warn", "进行中") : (p.scan ? chip("空闲") : missing({ kind: "unavailable", note: "无状态" }))),
      h("dt", null, "最近 Scan"), h("dd", { class: "small" }, p.scan || "—"),
      h("dt", null, "池 I/O"), h("dd", { class: "num" }, io ? `↓ ${fmtRate(io.read_bps)} · ↑ ${fmtRate(io.write_bps)}` : missing({ note: false })),
    );
    return h("article", { class: "pool-card glass-inset" },
      head,
      progress(p.usedPct, level === "warn" || level === "crit" ? level : null),
      h("div", { class: "small muted" }, `已用 ${fmtPct(p.usedPct)}`),
      kv,
      p.vdevs && p.vdevs.length ? h("div", { class: "role-sub" }, h("h4", null, "vdev 拓扑"), vdevList(p.vdevs)) : null,
    );
  }));
}

function mountsTable(storage) {
  if (!storage.mounts.length) return emptyBlock("未发现非 ZFS 挂载点");
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "挂载点"), h("th", null, "来源 / 类型"),
        h("th", { class: "r" }, "已用 / 总量"), h("th", { class: "r" }, "使用率"), h("th", null, "计入全局"),
      )),
      h("tbody", null, ...storage.mounts.map((m) => h(
        "tr", null,
        h("td", { class: "mono" }, m.mountpoint),
        h("td", null, h("div", { class: "mono small" }, m.source || "—"), h("div", { class: "small muted" }, m.fstype || "—")),
        h("td", { class: "r num" }, isNum(m.usedBytes) && isNum(m.totalBytes) ? `${fmtBytes(m.usedBytes)} / ${fmtBytes(m.totalBytes)}` : missing({ note: false })),
        h("td", { class: "r num" }, isNum(m.usedPct) ? fmtPct(m.usedPct) : missing({ note: false })),
        h("td", null, m.counted ? chip("是") : chip("否")),
      ))),
    ));
}

function diskCards(storage, openSmart) {
  if (!storage.disks.length) return emptyBlock("未发现物理磁盘数据");
  return h("div", { class: "storage-grid" }, ...storage.disks.map((disk) => {
    const card = h("article", {
      class: `disk-card glass-inset ${disk.level === "warn" || disk.level === "crit" ? `lv-${disk.level}` : ""}`,
      tabindex: "0",
      role: "button",
      "aria-label": `打开 ${disk.name} SMART 详情`,
    });
    const metaItem = (k, v) => h("div", null, h("span", { class: "k" }, k), h("span", { class: "v" }, v));
    const latency = disk.io && (isNum(disk.io.readAwaitMs) || isNum(disk.io.writeAwaitMs))
      ? `R ${fmtMs(disk.io.readAwaitMs)} / W ${fmtMs(disk.io.writeAwaitMs)}`
      : (disk.io && isNum(disk.io.awaitMs) ? fmtMs(disk.io.awaitMs) : missing({ note: false }));
    const items = [
      metaItem("IO 平均延迟", latency),
      metaItem("当前温度", disk.smart && isNum(disk.smart.tempC) ? fmtTemp(disk.smart.tempC) : missing({ note: false })),
    ];
    if (disk.type !== "hdd") {
      items.push(metaItem("SSD 剩余寿命", disk.smart && isNum(disk.smart.lifeRemainingPct) ? fmtPct(disk.smart.lifeRemainingPct) : missing({ note: false })));
    }
    items.push(metaItem("SMART 健康", smartHealthNode(disk)));
    card.append(
      h("div", { class: "disk-card-head" },
        h("strong", { class: "disk-name" }, disk.name),
        chip(DISK_TYPE_LABEL[disk.type] || disk.type),
      ),
      h("div", { class: "small muted" }, [disk.model || "型号未知", isNum(disk.sizeBytes) ? fmtBytes(disk.sizeBytes) : null].filter(Boolean).join(" · ")),
      h("div", { class: "disk-meta" }, ...items),
      h("div", { class: "section-note" }, "点击查看 SMART 详情", h("span", { class: "spacer" }), h("span", { class: "mono small" }, disk.name)),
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
  const historyGrid = h("div", { class: "charts-grid" },
    panel("存储容量变化趋势", { iconName: "database", className: "chart-panel" }, capacityChart),
    panel("多盘读写速率对比", { iconName: "hard-drive", className: "chart-panel" }, ioChart),
    panel("磁盘读 / 写平均延迟趋势", { iconName: "clock", className: "chart-panel span-2" }, latencyChart),
  );
  container.replaceChildren(live, historyGrid);

  function renderLive() {
    const storage = adaptStorage(getCur(), getInv());
    const arc = storage.arc;
    const summary = panel("存储池与文件系统", { iconName: "database" },
      tiles(
        tile({
          label: "ZFS ARC 命中率",
          value: arc && isNum(arc.hitPct) ? fmtPct(arc.hitPct) : null,
          miss: { kind: "unavailable", note: "无 ZFS ARC 数据" },
        }),
        tile({
          label: "ZFS ARC 大小 / 上限",
          value: arc && isNum(arc.bytes)
            ? `${fmtBytes(arc.bytes)}${isNum(arc.maxBytes) ? ` / ${fmtBytes(arc.maxBytes)}` : ""}`
            : null,
          miss: { kind: "unavailable", note: "无 ZFS ARC 数据" },
        }),
      ),
      poolCards(storage),
      h("div", { class: "role-sub" },
        h("h4", null, "非 ZFS 挂载点"),
        mountsTable(storage),
      ),
      h("div", { class: "role-sub" },
        h("h4", null, "RAID / 镜像阵列（md）"),
        raidList(storage.raid) || emptyBlock("未发现 md RAID / 镜像阵列"),
      ),
      h("div", { class: "role-sub" },
        h("h4", null, "镜像站同步"),
        mirrorList(storage.mirrors) || emptyBlock("未配置或未发现镜像同步任务"),
      ),
    );
    const diskPanel = panel("物理磁盘", { iconName: "hard-drive", sub: `${storage.disks.length} 块` },
      diskCards(storage, openSmartDialog));
    keepScroll(() => replace(live, summary, diskPanel));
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
      const capSeries = [
        ...pickSeries(payload, "zfs.pool_used_pct", "avg").map((s) => ({ ...s, label: `ZFS ${s.labels?.pool || s.label}` })),
        ...pickSeries(payload, "fs.used_pct", "avg").map((s) => ({ ...s, label: `挂载点 ${s.labels?.mount || s.label}` })),
      ];
      lineChart(capacityChart, {
        unit: "pct", timestamps: ts, stepSec: step,
        series: capSeries,
        empty: { text: "该时间范围暂无存储容量数据" },
      });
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
      lineChart(ioChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        series: ioSeries,
        empty: { text: "该时间范围暂无磁盘 I/O 数据" },
      });
      const latSeries = [
        ...pickSeries(payload, "disk.dev_read_await_ms", "avg").map((s) => ({ ...s, label: `${diskName(s)} 读延迟` })),
        ...pickSeries(payload, "disk.dev_write_await_ms", "avg").map((s) => ({ ...s, label: `${diskName(s)} 写延迟` })),
      ];
      lineChart(latencyChart, {
        unit: "ms", timestamps: ts, stepSec: step,
        series: latSeries,
        empty: { text: "该时间范围暂无磁盘读写延迟数据" },
      });
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const target of [capacityChart, ioChart, latencyChart]) {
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
