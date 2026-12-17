// Host detail · Role-specific metrics tab (only roles present in the host profiles).

import { adaptRoles } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtInt, fmtNum, fmtPct, fmtRate, fmtTemp, isNum,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import {
  chip, emptyBlock, missing, panel, pill, tile, tiles, ROLE_ICON, ROLE_LABEL,
} from "../../ui/components.js";
import { bidirChart, lineChart } from "../../ui/charts.js";

function familyText(fam) {
  if (!fam) return "—";
  const parts = [fam.state || "unknown"];
  if (isNum(fam.rtt_ms)) parts.push(`${fmtNum(fam.rtt_ms, 1)} ms`);
  if (isNum(fam.loss_pct)) parts.push(`${fmtNum(fam.loss_pct, 1)}%`);
  return parts.join(" · ");
}

function multiwanTable(mw) {
  const lines = Object.entries(mw.lines || {});
  if (!lines.length) return emptyBlock("暂无 Multi-WAN 线路数据");
  const active = new Set(Object.values(mw.active || {}).filter(Boolean));
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "线路"), h("th", null, "接口 / 运营商"), h("th", null, "载波"),
        h("th", null, "IPv4"), h("th", null, "IPv6"), h("th", null, "PD 前缀"),
      )),
      h("tbody", null, ...lines.map(([name, line]) => h(
        "tr", null,
        h("td", null, h("strong", { class: "mono" }, name), active.has(name) ? h("span", { class: "ml-2" }, chip("活动")) : null),
        h("td", null, h("div", { class: "mono small" }, line.interface || "—"), h("div", { class: "small muted" }, line.provider || "")),
        h("td", null, line.carrier ? pill("ok", "有载波") : pill("crit", "无载波")),
        h("td", { class: "small" }, familyText(line.ipv4)),
        h("td", { class: "small" }, familyText(line.ipv6)),
        h("td", { class: "mono small" }, (line.pd || []).length ? line.pd.join(", ") : "—"),
      ))),
    ));
}

function mirrorsTable(mirrors) {
  const entries = Object.entries(mirrors || {});
  if (!entries.length) return emptyBlock("暂无镜像同步记录");
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null,
        h("th", null, "镜像"), h("th", null, "状态"), h("th", null, "进度"), h("th", null, "速度"),
        h("th", null, "已传输"), h("th", null, "最近退出码"),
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

function gatewaySection(data) {
  const children = [];
  children.push(tiles(
    tile({
      label: "Conntrack 连接数 / 上限",
      value: isNum(data.conntrack_count) ? `${fmtInt(data.conntrack_count)}${isNum(data.conntrack_max) ? ` / ${fmtInt(data.conntrack_max)}` : ""}` : null,
      miss: { kind: "unavailable", note: "暂无数据" },
    }),
    tile({ label: "DHCP 租约数量", value: isNum(data.dhcp_leases) ? fmtInt(data.dhcp_leases) : null, miss: { kind: "unavailable", note: "未配置或暂无数据" } }),
    tile({ label: "路由状态", value: null, miss: { kind: "not_collected", gap: "gateway.routes" } }),
    tile({ label: "隧道状态", value: null, miss: { kind: "not_collected", gap: "gateway.tunnels" } }),
  ));
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "WAN 链路状态（Multi-WAN）"),
    data.multiwan ? multiwanTable(data.multiwan) : emptyBlock("未配置 Multi-WAN 状态或暂无数据"),
  ));
  if (data.dns) {
    const dns = data.dns;
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "MosDNS"),
      dns.available
        ? tiles(
          tile({ label: "查询增量", value: isNum(dns.queries_delta) ? fmtInt(dns.queries_delta) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
          tile({ label: "错误增量", value: isNum(dns.errors_delta) ? fmtInt(dns.errors_delta) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
          tile({ label: "平均延迟", value: isNum(dns.latency_ms) ? `${fmtNum(dns.latency_ms, 2)} ms` : null, miss: { kind: "unavailable", note: "暂无数据" } }),
          tile({ label: "缓存命中率", value: isNum(dns.cache_hit_pct) ? fmtPct(dns.cache_hit_pct) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        )
        : missing({ kind: "unavailable", note: "MosDNS 指标端点不可用" }),
    ));
  }
  if (data.sfp && Object.keys(data.sfp).length) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "SFP DDM 光模块"),
      h("div", { class: "table-wrap glass-inset" },
        h("table", { class: "table" },
          h("thead", null, h("tr", null,
            h("th", null, "接口"), h("th", { class: "r" }, "温度"),
            h("th", { class: "r" }, "接收光功率"), h("th", { class: "r" }, "发送光功率"), h("th", { class: "r" }, "偏置电流"),
          )),
          h("tbody", null, ...Object.entries(data.sfp).map(([name, d]) => h(
            "tr", null,
            h("td", { class: "mono" }, name),
            h("td", { class: "r num" }, isNum(d.temp_c) ? fmtTemp(d.temp_c) : "—"),
            h("td", { class: "r num" }, isNum(d.rx_power_dbm) ? `${fmtNum(d.rx_power_dbm, 1)} dBm` : "—"),
            h("td", { class: "r num" }, isNum(d.tx_power_dbm) ? `${fmtNum(d.tx_power_dbm, 1)} dBm` : "—"),
            h("td", { class: "r num" }, isNum(d.bias_ma) ? `${fmtNum(d.bias_ma, 1)} mA` : "—"),
          ))),
        )),
    ));
  }
  if (data.mirrors && Object.keys(data.mirrors).length) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "镜像站同步状态"), mirrorsTable(data.mirrors)));
  }
  return children;
}

function storageSection(data, cur) {
  const children = [];
  const pools = data.pools || [];
  if (pools.length) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "存储池健康与 Scrub"),
      h("div", { class: "table-wrap glass-inset" },
        h("table", { class: "table" },
          h("thead", null, h("tr", null,
            h("th", null, "池"), h("th", null, "健康"), h("th", { class: "r" }, "使用率"),
            h("th", null, "Scrub"), h("th", null, "Scan"),
          )),
          h("tbody", null, ...pools.map((p) => h(
            "tr", null,
            h("td", { class: "mono" }, p.name),
            h("td", null, String(p.health || "—").toUpperCase() === "ONLINE" ? pill("ok", p.health) : pill("crit", p.health || "未知")),
            h("td", { class: "r num" }, isNum(p.used_pct) ? fmtPct(p.used_pct) : "—"),
            h("td", null, p.scrub_in_progress ? pill("warn", "进行中") : pill("", "空闲")),
            h("td", { class: "small" }, p.scan || "—"),
          ))),
        )),
    ));
  } else {
    children.push(emptyBlock("未发现 ZFS 存储池或尚未采集"));
  }
  const arc = data.arc;
  children.push(tiles(
    tile({
      label: "ARC 命中率",
      value: arc && (isNum(arc.interval_hit_pct) || isNum(arc.hit_pct)) ? fmtPct(isNum(arc.interval_hit_pct) ? arc.interval_hit_pct : arc.hit_pct) : null,
      miss: { kind: "unavailable", note: "无 ZFS ARC 数据" },
    }),
    tile({
      label: "ARC 大小 / 上限",
      value: arc && isNum(arc.arc_bytes) ? `${fmtBytes(arc.arc_bytes)}${isNum(arc.arc_max_bytes) ? ` / ${fmtBytes(arc.arc_max_bytes)}` : ""}` : null,
      miss: { kind: "unavailable", note: "无 ZFS ARC 数据" },
    }),
  ));
  const mirrors = cur.gateway?.mirrors;
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "镜像站同步状态"),
    mirrors && Object.keys(mirrors).length
      ? mirrorsTable(mirrors)
      : missing({ kind: "not_collected", note: "镜像同步状态尚未独立采集（需 Gateway 角色采集 gateway.mirrors）" }),
  ));
  return children;
}

function computeSection(data, cur, inv, roles) {
  const children = [];
  children.push(tiles(
    tile({ label: "Nix 构建任务数", value: isNum(data.build_jobs) ? fmtInt(data.build_jobs) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
    tile({ label: "构建内存占用", value: isNum(data.build_mem_bytes) ? fmtBytes(data.build_mem_bytes) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
    tile({ label: "构建 CPU 占用", value: isNum(data.build_cpu_pct) ? fmtPct(data.build_cpu_pct) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
    tile({ label: "Nix Store 体积", value: isNum(data.nix_store_bytes) ? fmtBytes(data.nix_store_bytes) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
  ));
  const gpus = Array.isArray(inv?.gpus) ? inv.gpus : [];
  const desktop = cur?.desktop || {};
  const hasGpuMetrics = [desktop.gpu_util_pct, desktop.gpu_vram_used_bytes, desktop.gpu_temp_c, desktop.gpu_power_w].some(isNum);
  if (gpus.length || hasGpuMetrics) {
    const gpuChildren = [];
    if (gpus.length) {
      gpuChildren.push(h("div", { class: "role-list" }, ...gpus.map((g) => h("div", { class: "role-list-item" },
        h("strong", { class: "mono" }, g.card || "GPU"),
        h("span", { class: "muted small" }, [g.vendor_id, g.device_id].filter(Boolean).join(":") || "—"),
        h("span", { class: "spacer" }),
        h("span", { class: "small" }, g.driver || "—"),
      ))));
    }
    if (hasGpuMetrics) {
      gpuChildren.push(tiles(
        tile({ label: "GPU 使用率", value: isNum(desktop.gpu_util_pct) ? fmtPct(desktop.gpu_util_pct) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "GPU 显存", value: isNum(desktop.gpu_vram_used_bytes) ? fmtBytes(desktop.gpu_vram_used_bytes) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "GPU 温度", value: isNum(desktop.gpu_temp_c) ? fmtTemp(desktop.gpu_temp_c) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "GPU 功耗", value: isNum(desktop.gpu_power_w) ? `${fmtNum(desktop.gpu_power_w, 1)} W` : null, miss: { kind: "unavailable", note: "暂无数据" } }),
      ));
    } else {
      gpuChildren.push(missing({ kind: "not_collected", gap: roles.includes("desktop") ? "gpu.multi" : "gpu.non_desktop" }));
    }
    children.push(h("div", { class: "role-sub" }, h("h4", null, "GPU 算力摘要"), ...gpuChildren));
  }
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "虚拟机运行状态"),
    missing({ kind: "not_collected", gap: "compute.vms" }),
  ));
  return children;
}

function proxySection(data) {
  const children = [];
  const tilesList = [];
  if (isNum(data.tcp_proxy_connections)) {
    tilesList.push(tile({ label: "TCP 代理连接数", value: fmtInt(data.tcp_proxy_connections) }));
  }
  if (isNum(data.proxy_connections_total)) {
    tilesList.push(tile({ label: "代理连接总数", value: fmtInt(data.proxy_connections_total) }));
  }
  if (tilesList.length) children.push(tiles(...tilesList));

  if (data.hysteria2_available === true) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "Hysteria2"),
      tiles(
        tile({ label: "在线客户端", value: isNum(data.hysteria2_online_clients) ? fmtInt(data.hysteria2_online_clients) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "接收速率", value: isNum(data.hysteria2_rx_bps) ? fmtRate(data.hysteria2_rx_bps) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "发送速率", value: isNum(data.hysteria2_tx_bps) ? fmtRate(data.hysteria2_tx_bps) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
      ),
    ));
  } else if (data.hysteria2_available === false) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "Hysteria2"), missing({ kind: "unavailable", note: "Hysteria2 统计端点不可用" })));
  }

  if (data.caddy) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "Caddy"),
      data.caddy.available
        ? tiles(
          tile({ label: "请求增量", value: isNum(data.caddy.requests_delta) ? fmtInt(data.caddy.requests_delta) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
          tile({ label: "错误增量", value: isNum(data.caddy.errors_delta) ? fmtInt(data.caddy.errors_delta) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        )
        : missing({ kind: "unavailable", note: "Caddy 指标端点不可用" }),
    ));
  }
  if (data.docker) {
    const docker = data.docker;
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "Docker"),
      docker.available
        ? h("div", { class: "stack" },
          tiles(
            tile({ label: "运行中容器", value: isNum(docker.running) ? fmtInt(docker.running) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
            tile({ label: "容器总数", value: isNum(docker.total) ? fmtInt(docker.total) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
          ),
          Array.isArray(docker.containers) && docker.containers.length
            ? h("div", { class: "role-list" }, ...docker.containers.map((c) => h("div", { class: "role-list-item" },
              h("strong", { class: "mono" }, c.name || "—"),
              h("span", { class: "small muted grow" }, c.image || ""),
              h("span", { class: "spacer" }),
              c.state === "running" ? pill("ok", "running") : pill("", c.state || "—"),
            )))
            : null,
        )
        : missing({ kind: "unavailable", note: "Docker 接口不可用" }),
    ));
  }
  if (isNum(data.postgres_connections) || isNum(data.postgres_db_bytes)) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "PostgreSQL"),
      tiles(
        tile({ label: "数据库连接数", value: isNum(data.postgres_connections) ? fmtInt(data.postgres_connections) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "数据库总大小", value: isNum(data.postgres_db_bytes) ? fmtBytes(data.postgres_db_bytes) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
      ),
    ));
  }
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "上游节点延迟"),
    missing({ kind: "not_collected", gap: "proxy.upstream_latency" }),
  ));
  return children;
}

function desktopSection(data) {
  const children = [];
  if (data.battery) {
    const b = data.battery;
    children.push(h("div", { class: "role-sub" },
      h("h4", null, `电池${b.name ? ` · ${b.name}` : ""}`),
      tiles(
        tile({ label: "剩余电量", value: isNum(b.pct) ? fmtPct(b.pct) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "电池状态", value: b.status || null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "充放电功率", value: isNum(b.power_w) ? `${fmtNum(b.power_w, 2)} W` : null, miss: { kind: "unavailable", note: "暂无数据" } }),
        tile({ label: "健康度", value: isNum(b.health_pct) ? fmtPct(b.health_pct) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
      ),
    ));
  }
  const fanEntries = Object.entries(data.fans_rpm || {});
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "风扇与 CPU 频率"),
    tiles(
      tile({ label: "CPU 平均频率", value: isNum(data.cpu_freq_mhz) ? `${fmtNum(data.cpu_freq_mhz, 0)} MHz` : null, miss: { kind: "unavailable", note: "暂无数据" } }),
    ),
    fanEntries.length
      ? h("div", { class: "role-list" }, ...fanEntries.map(([label, rpm]) => h("div", { class: "role-list-item" },
        h("span", { class: "mono grow" }, label),
        h("span", { class: "num" }, isNum(rpm) ? `${fmtInt(rpm)} rpm` : "—"),
      )))
      : missing({ kind: "unavailable", note: "未发现风扇转速传感器" }),
  ));
  return children;
}

function iotSection(data) {
  const children = [];
  const cupsBlock = [];
  if (data.cups_available === true) {
    const printers = Object.entries(data.printers || {});
    cupsBlock.push(printers.length
      ? h("div", { class: "role-list" }, ...printers.map(([name, status]) => h("div", { class: "role-list-item" },
        h("strong", { class: "mono" }, name),
        h("span", { class: "spacer" }),
        h("span", { class: "small" }, status),
      )))
      : emptyBlock("未发现 CUPS 打印机"));
  } else if (data.cups_available === false) {
    cupsBlock.push(missing({ kind: "unavailable", note: "CUPS 不可用" }));
  } else {
    cupsBlock.push(emptyBlock("未采集 CUPS 打印机状态"));
  }
  children.push(h("div", { class: "role-sub" }, h("h4", null, "CUPS 打印机状态"), ...cupsBlock));

  const devices = Object.entries(data.devices || {});
  children.push(h("div", { class: "role-sub" },
    h("h4", null, "外接 USB 与设备路径"),
    tiles(
      tile({ label: "外接 USB 设备数量", value: isNum(data.usb_count) ? fmtInt(data.usb_count) : null, miss: { kind: "unavailable", note: "暂无数据" } }),
    ),
    devices.length
      ? h("div", { class: "role-list" }, ...devices.map(([path, exists]) => h("div", { class: "role-list-item" },
        h("span", { class: "mono grow" }, path),
        exists ? pill("ok", "存在") : pill("crit", "缺失"),
      )))
      : missing({ kind: "unavailable", note: "未配置 device_paths" }),
  ));
  return children;
}

const RENDERERS = {
  gateway: gatewaySection,
  storage: storageSection,
  compute: computeSection,
  proxy: proxySection,
  desktop: desktopSection,
  iot: iotSection,
};

export function mount(container, hostCtx) {
  const { loadHistory, getCur, getInv, getModel } = hostCtx;
  let destroyed = false;
  let gen = 0;

  const live = h("div", { class: "stack" });
  const hystChart = h("div", { class: "chart-host" });
  const proxyHistoryPanel = panel("Hysteria2 转发流量趋势", { iconName: "arrow-left-right", className: "chart-panel" }, hystChart);
  const batteryPctChart = h("div", { class: "chart-host" });
  const batteryPowerChart = h("div", { class: "chart-host" });
  const batteryHistoryPanel = panel("电池历史趋势", { iconName: "battery", className: "chart-panel" },
    h("div", { class: "chart-stack" }, batteryPctChart, batteryPowerChart));
  const historyGrid = h("div", { class: "charts-grid" }, proxyHistoryPanel, batteryHistoryPanel);
  container.replaceChildren(live, historyGrid);

  function renderLive() {
    const model = getModel();
    const roles = model.roles || [];
    const cur = getCur();
    const inv = getInv();
    const adapted = adaptRoles(cur, roles);
    const byRole = new Map(adapted.map((r) => [r.role, r.data]));
    const panels = [];
    for (const role of roles) {
      const data = byRole.get(role) || cur[role] || {};
      const renderer = RENDERERS[role];
      if (!renderer) continue;
      const children = renderer(data, cur, inv, roles);
      panels.push(panel(
        `角色专属 · ${ROLE_LABEL[role] || role}`,
        { iconName: ROLE_ICON[role] || "server" },
        ...(Array.isArray(children) ? children : [children]),
      ));
    }
    if (!panels.length) {
      panels.push(panel("角色专属指标", { iconName: "layers" }, emptyBlock("该主机仅配置 common 角色，无角色专属采集项")));
    }
    const hasProxy = roles.includes("proxy");
    const hasDesktop = roles.includes("desktop");
    proxyHistoryPanel.hidden = !hasProxy;
    batteryHistoryPanel.hidden = !hasDesktop || !(cur.desktop && cur.desktop.battery);
    historyGrid.hidden = proxyHistoryPanel.hidden && batteryHistoryPanel.hidden;
    keepScroll(() => replace(live, ...panels));
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    try {
      const payload = await loadHistory(
        ["hysteria2.rx_bps", "hysteria2.tx_bps", "battery.pct", "battery.power_w"],
        "avg,max,min",
        force,
      );
      if (destroyed || myGen !== gen) return;
      const ts = payload.timestamps || [];
      const step = payload.step_sec || null;
      const rx = pickSeries(payload, "hysteria2.rx_bps", "avg")[0];
      const tx = pickSeries(payload, "hysteria2.tx_bps", "avg")[0];
      bidirChart(hystChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        rx: rx ? rx.values : [], tx: tx ? tx.values : [],
        rxLabel: "Hysteria2 接收", txLabel: "Hysteria2 发送",
        empty: { text: "该时间范围暂无 Hysteria2 转发流量数据" },
      });
      lineChart(batteryPctChart, {
        unit: "pct", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "battery.pct", "avg"),
        empty: { text: "该时间范围暂无电池电量数据" },
      });
      lineChart(batteryPowerChart, {
        unit: "w", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "battery.power_w", "avg"),
        empty: { text: "该时间范围暂无电池功率数据" },
      });
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      for (const target of [hystChart, batteryPctChart, batteryPowerChart]) {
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
