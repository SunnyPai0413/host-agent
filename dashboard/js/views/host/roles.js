// Host detail · Role-specific metrics tab (only roles present in the host profiles).

import { adaptCompute, adaptRoles } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtInt, fmtNum, fmtPct, fmtRate, fmtTemp, isNum, toMs,
} from "../../core/format.js";
import { pickSeries } from "../../core/history.js";
import { hasText, isRenderable } from "../../core/visibility.js";
import {
  chip, dataTable, panel, pill, tile, tiles, ROLE_ICON, ROLE_LABEL,
} from "../../ui/components.js";
import { bidirChart, lineChart } from "../../ui/charts.js";

function dateTimeOrNull(value) {
  return toMs(value) === null ? null : fmtDateTime(value);
}

function familyText(fam) {
  if (!fam) return null;
  const parts = [];
  if (hasText(fam.state)) parts.push(fam.state);
  if (isNum(fam.rtt_ms)) parts.push(fmtNum(fam.rtt_ms, 1) + " ms");
  if (isNum(fam.loss_pct)) parts.push(fmtNum(fam.loss_pct, 1) + "%");
  return parts.length ? parts.join(" · ") : null;
}

function multiwanTable(mw) {
  const lines = Object.entries((mw && mw.lines) || {});
  if (!lines.length) return null;
  const active = new Set(Object.values((mw && mw.active) || {}).filter(Boolean));
  return dataTable([
    {
      label: "线路",
      value: ([name]) => h("span", null,
        h("strong", { class: "mono" }, name),
        active.has(name) ? h("span", { class: "ml-2" }, chip("活动")) : null,
      ),
    },
    {
      label: "接口 / 运营商",
      value: ([, line]) => {
        if (!hasText(line.interface) && !hasText(line.provider)) return null;
        return h("div", null,
          hasText(line.interface) ? h("div", { class: "mono small" }, line.interface) : null,
          hasText(line.provider) ? h("div", { class: "small muted" }, line.provider) : null,
        );
      },
    },
    {
      label: "载波",
      value: ([, line]) => {
        if (typeof line.carrier !== "boolean") return null;
        return line.carrier ? pill("ok", "有载波") : pill("crit", "无载波");
      },
    },
    { label: "IPv4", className: "small", value: ([, line]) => familyText(line.ipv4) },
    { label: "IPv6", className: "small", value: ([, line]) => familyText(line.ipv6) },
    {
      label: "PD 前缀",
      className: "mono small",
      value: ([, line]) => {
        const pd = (line.pd || []).filter(hasText);
        return pd.length ? pd.join(", ") : null;
      },
    },
  ], lines);
}

function mirrorsTable(mirrors) {
  const entries = Object.entries(mirrors || {}).filter(([, m]) => m && (
    typeof m.running === "boolean" || m.active_state || m.result
    || isNum(m.progress_pct) || m.speed || isNum(m.transferred_bytes) || isNum(m.last_exit_code)
  ));
  if (!entries.length) return null;
  return dataTable([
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
    { label: "最近退出码", className: "num", value: ([, m]) => (isNum(m.last_exit_code) ? String(m.last_exit_code) : null) },
  ], entries);
}

function routeTables(routes) {
  const defaults = [...(routes.default4 || []), ...(routes.default6 || [])];
  const rules = [...(routes.rules4 || []), ...(routes.rules6 || [])];
  const children = [];
  if (defaults.length) {
    const table = dataTable([
      { label: "族", value: (r) => chip(String(r.dst || "").toLowerCase() === "::/0" ? "IPv6" : (r.family === "ipv6" ? "IPv6" : "IPv4")) },
      { label: "目标", className: "mono small", value: (r) => (hasText(r.dst) ? r.dst : "default") },
      {
        label: "网关 / 源地址",
        className: "mono small",
        value: (r) => {
          const parts = [r.gateway, r.prefsrc].filter(isRenderable);
          return parts.length ? parts.join(" · ") : null;
        },
      },
      { label: "设备", className: "mono small", value: (r) => r.dev || null },
      { label: "表", className: "mono small", value: (r) => (r.table != null ? String(r.table) : null) },
      {
        label: "协议 / 度量",
        className: "small",
        value: (r) => {
          const parts = [];
          if (hasText(r.protocol)) parts.push(r.protocol);
          if (isNum(r.metric)) parts.push(`metric ${r.metric}`);
          return parts.length ? parts.join(" · ") : null;
        },
      },
    ], defaults);
    if (table) children.push(table);
  }
  if (rules.length) {
    const table = dataTable([
      { label: "优先级", className: "r num", value: (r) => (isNum(r.priority) ? String(r.priority) : null) },
      {
        label: "源 / 目标",
        className: "mono small",
        value: (r) => {
          const parts = [r.src, r.dst].filter(isRenderable);
          return parts.length ? parts.join(" → ") : null;
        },
      },
      { label: "动作", className: "small", value: (r) => (hasText(r.action) ? r.action : null) },
      { label: "表", className: "mono small", value: (r) => (r.table != null ? String(r.table) : null) },
      { label: "fwmark", className: "mono small", value: (r) => r.fwmark || null },
      { label: "设备", className: "mono small", value: (r) => r.dev || r.iif || r.oif || null },
    ], rules);
    if (table) children.push(table);
  }
  return children.length ? h("div", { class: "stack" }, ...children) : null;
}

function tunnelsList(tunnels) {
  if (!tunnels.length) return null;
  return dataTable([
    { label: "类型", value: (t) => (hasText(t.type) ? chip(t.type) : null) },
    {
      label: "名称 / 接口",
      value: (t) => {
        const name = hasText(t.name) ? t.name : (hasText(t.interface) ? t.interface : null);
        if (!name) return null;
        return h("span", null,
          h("strong", { class: "mono" }, name),
          t.interface && t.interface !== name ? h("div", { class: "small muted mono" }, t.interface) : null,
        );
      },
    },
    {
      label: "对端 / 端点",
      className: "mono small",
      value: (t) => {
        const parts = [t.peer, t.endpoint].filter(hasText);
        return parts.length ? parts.join(" · ") : null;
      },
    },
    {
      label: "状态",
      value: (t) => {
        if (!hasText(t.state)) return null;
        const s = String(t.state);
        if (/online|connected|active/i.test(s)) return pill("ok", s);
        if (/down|offline|failed/i.test(s)) return pill("crit", s);
        return pill("", s);
      },
    },
    {
      label: "最近握手",
      className: "small",
      value: (t) => dateTimeOrNull(t.last_handshake ?? t.lastHandshake),
    },
    {
      label: "收发流量",
      className: "r num",
      value: (t) => {
        const rx = t.rx_bytes ?? t.rxBytes;
        const tx = t.tx_bytes ?? t.txBytes;
        const parts = [];
        if (isNum(rx)) parts.push(`↓ ${fmtBytes(rx)}`);
        if (isNum(tx)) parts.push(`↑ ${fmtBytes(tx)}`);
        return parts.length ? parts.join(" · ") : null;
      },
    },
  ], tunnels);
}

function gatewaySection(data, cur) {
  const children = [];
  const routes = (cur && cur.network && cur.network.routes) || data.routes || {};
  const tunnels = (cur && cur.network && cur.network.tunnels && cur.network.tunnels.length
    ? cur.network.tunnels
    : data.tunnels) || [];
  const defaults = [...(routes.default4 || []), ...(routes.default6 || [])];
  const rules = [...(routes.rules4 || []), ...(routes.rules6 || [])];

  const gatewayTiles = tiles(
    tile({
      label: "Conntrack 连接数 / 上限",
      value: isNum(data.conntrack_count)
        ? `${fmtInt(data.conntrack_count)}${isNum(data.conntrack_max) ? ` / ${fmtInt(data.conntrack_max)}` : ""}`
        : null,
    }),
    tile({ label: "DHCP 租约数量", value: isNum(data.dhcp_leases) ? fmtInt(data.dhcp_leases) : null }),
    tile({ label: "默认路由", value: defaults.length ? `${defaults.length} 条` : null }),
    tile({ label: "策略路由规则", value: rules.length ? `${rules.length} 条` : null }),
    tile({ label: "隧道", value: tunnels.length ? `${tunnels.length} 条` : null }),
  );
  if (gatewayTiles) children.push(gatewayTiles);

  const wan = multiwanTable(data.multiwan);
  if (wan) children.push(h("div", { class: "role-sub" }, h("h4", null, "WAN 链路状态（Multi-WAN）"), wan));

  const routeBlock = routeTables(routes);
  if (routeBlock) children.push(h("div", { class: "role-sub" }, h("h4", null, "默认路由与策略路由"), routeBlock));

  const tunnelBlock = tunnelsList(tunnels);
  if (tunnelBlock) children.push(h("div", { class: "role-sub" }, h("h4", null, "隧道状态"), tunnelBlock));

  if (data.dns && typeof data.dns === "object") {
    const dns = data.dns;
    if (dns.available === true) {
      const dnsTiles = tiles(
        tile({ label: "查询增量", value: isNum(dns.queries_delta) ? fmtInt(dns.queries_delta) : null }),
        tile({ label: "错误增量", value: isNum(dns.errors_delta) ? fmtInt(dns.errors_delta) : null }),
        tile({ label: "平均延迟", value: isNum(dns.latency_ms) ? `${fmtNum(dns.latency_ms, 2)} ms` : null }),
        tile({ label: "缓存命中率", value: isNum(dns.cache_hit_pct) ? fmtPct(dns.cache_hit_pct) : null }),
      );
      if (dnsTiles) children.push(h("div", { class: "role-sub" }, h("h4", null, "MosDNS"), dnsTiles));
    } else if (dns.available === false) {
      children.push(h("div", { class: "role-sub" }, h("h4", null, "MosDNS"),
        h("div", { class: "section-note" }, pill("warn", "MosDNS 指标端点不可用"))));
    }
  }

  if (data.sfp && Object.keys(data.sfp).length) {
    const rows = Object.entries(data.sfp).filter(([, d]) => d && (
      isNum(d.temp_c) || isNum(d.rx_power_dbm) || isNum(d.tx_power_dbm) || isNum(d.bias_ma)
    ));
    if (rows.length) {
      const table = dataTable([
        { label: "接口", className: "mono", value: ([name]) => name },
        { label: "温度", className: "r num", value: ([, d]) => (isNum(d.temp_c) ? fmtTemp(d.temp_c) : null) },
        { label: "接收光功率", className: "r num", value: ([, d]) => (isNum(d.rx_power_dbm) ? `${fmtNum(d.rx_power_dbm, 1)} dBm` : null) },
        { label: "发送光功率", className: "r num", value: ([, d]) => (isNum(d.tx_power_dbm) ? `${fmtNum(d.tx_power_dbm, 1)} dBm` : null) },
        { label: "偏置电流", className: "r num", value: ([, d]) => (isNum(d.bias_ma) ? `${fmtNum(d.bias_ma, 1)} mA` : null) },
      ], rows);
      if (table) children.push(h("div", { class: "role-sub" }, h("h4", null, "SFP DDM 光模块"), table));
    }
  }

  const mirrors = data.mirrors || (cur.storage && cur.storage.mirrors) || (cur.gateway && cur.gateway.mirrors);
  const mirrorTable = mirrorsTable(mirrors);
  if (mirrorTable) children.push(h("div", { class: "role-sub" }, h("h4", null, "镜像站同步状态"), mirrorTable));

  return children;
}

function storageSection(data, cur) {
  const children = [];
  const pools = Array.isArray(data.pools) ? data.pools : [];
  if (pools.length) {
    const table = dataTable([
      { label: "池", className: "mono", value: (p) => p.name || null },
      {
        label: "健康",
        value: (p) => {
          if (!hasText(p.health)) return null;
          return String(p.health).toUpperCase() === "ONLINE" ? pill("ok", p.health) : pill("crit", p.health);
        },
      },
      { label: "使用率", className: "r num", value: (p) => (isNum(p.used_pct) ? fmtPct(p.used_pct) : null) },
      {
        label: "Scrub / Scan",
        value: (p) => {
          if (p.scrub_in_progress) return pill("warn", "进行中");
          return hasText(p.scan) ? h("span", { class: "small" }, p.scan) : null;
        },
      },
    ], pools);
    if (table) children.push(h("div", { class: "role-sub" }, h("h4", null, "存储池健康与 Scrub"), table));
  }
  const arc = data.arc;
  if (arc) {
    const hit = isNum(arc.interval_hit_pct) ? arc.interval_hit_pct : arc.hit_pct;
    const arcTiles = tiles(
      tile({ label: "ARC 命中率", value: isNum(hit) ? fmtPct(hit) : null }),
      tile({
        label: "ARC 大小 / 上限",
        value: isNum(arc.arc_bytes)
          ? `${fmtBytes(arc.arc_bytes)}${isNum(arc.arc_max_bytes) ? ` / ${fmtBytes(arc.arc_max_bytes)}` : ""}`
          : (isNum(arc.arc_max_bytes) ? fmtBytes(arc.arc_max_bytes) : null),
      }),
    );
    if (arcTiles) children.push(arcTiles);
  }
  const mirrors = data.mirrors || (cur.storage && cur.storage.mirrors) || (cur.gateway && cur.gateway.mirrors);
  const mirrorTable = mirrorsTable(mirrors);
  if (mirrorTable) children.push(h("div", { class: "role-sub" }, h("h4", null, "镜像站同步状态"), mirrorTable));
  return children;
}

function computeSection(data, cur, inv, roles) {
  const children = [];
  const buildTiles = tiles(
    tile({ label: "Nix 构建任务数", value: isNum(data.build_jobs) ? fmtInt(data.build_jobs) : null }),
    tile({ label: "构建内存占用", value: isNum(data.build_mem_bytes) ? fmtBytes(data.build_mem_bytes) : null }),
    tile({ label: "构建 CPU 占用", value: isNum(data.build_cpu_pct) ? fmtPct(data.build_cpu_pct) : null }),
    tile({ label: "Nix Store 体积", value: isNum(data.nix_store_bytes) ? fmtBytes(data.nix_store_bytes) : null }),
  );
  if (buildTiles) children.push(buildTiles);

  const adapted = adaptCompute(cur, inv, roles);
  const gpuTiles = [];
  for (const gpu of adapted.gpus) {
    const m = gpu.metrics;
    if (!m) continue;
    const name = gpu.name || gpu.label || "GPU";
    if (isNum(m.utilPct)) gpuTiles.push(tile({ label: `${name} 利用率`, value: fmtPct(m.utilPct) }));
    if (isNum(m.vramUsed) && isNum(m.vramTotal)) {
      gpuTiles.push(tile({ label: `${name} 显存`, value: `${fmtBytes(m.vramUsed)} / ${fmtBytes(m.vramTotal)}` }));
    } else if (isNum(m.vramPct)) {
      gpuTiles.push(tile({ label: `${name} 显存使用率`, value: fmtPct(m.vramPct) }));
    }
    if (isNum(m.tempC)) gpuTiles.push(tile({ label: `${name} 温度`, value: fmtTemp(m.tempC) }));
    if (isNum(m.powerW)) gpuTiles.push(tile({ label: `${name} 功耗`, value: `${m.powerW.toFixed(1)} W` }));
  }
  const gpuBlock = tiles(...gpuTiles);
  if (gpuBlock) children.push(h("div", { class: "role-sub" }, h("h4", null, "GPU 算力摘要"), gpuBlock));

  const vms = Array.isArray(data.vms) ? data.vms : [];
  if (data.vms_available && vms.length) {
    const table = dataTable([
      { label: "虚拟机", className: "mono", value: (v) => v.name || null },
      {
        label: "状态",
        value: (v) => {
          if (!hasText(v.state)) return null;
          if (/running/i.test(String(v.state))) return pill("ok", v.state);
          if (/shut|stop/i.test(String(v.state))) return pill("", v.state);
          return pill("warn", v.state);
        },
      },
      { label: "vCPU", className: "r num", value: (v) => (isNum(v.vcpu) ? fmtInt(v.vcpu) : null) },
      { label: "内存", className: "r num", value: (v) => (isNum(v.memory_bytes) ? fmtBytes(v.memory_bytes) : null) },
      { label: "后端", className: "small", value: (v) => v.backend || data.vms_backend || null },
    ], vms);
    if (table) children.push(h("div", { class: "role-sub" }, h("h4", null, "虚拟机运行状态"), table));
  }
  return children;
}

function proxySection(data) {
  const children = [];
  const connTiles = tiles(
    tile({ label: "TCP 代理连接数", value: isNum(data.tcp_proxy_connections) ? fmtInt(data.tcp_proxy_connections) : null }),
    tile({ label: "代理连接总数", value: isNum(data.proxy_connections_total) ? fmtInt(data.proxy_connections_total) : null }),
  );
  if (connTiles) children.push(connTiles);

  if (data.hysteria2_available === true) {
    const hystTiles = tiles(
      tile({ label: "在线客户端", value: isNum(data.hysteria2_online_clients) ? fmtInt(data.hysteria2_online_clients) : null }),
      tile({ label: "接收速率", value: isNum(data.hysteria2_rx_bps) ? fmtRate(data.hysteria2_rx_bps) : null }),
      tile({ label: "发送速率", value: isNum(data.hysteria2_tx_bps) ? fmtRate(data.hysteria2_tx_bps) : null }),
    );
    if (hystTiles) children.push(h("div", { class: "role-sub" }, h("h4", null, "Hysteria2"), hystTiles));
  } else if (data.hysteria2_available === false) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "Hysteria2"),
      h("div", { class: "section-note" }, pill("warn", "Hysteria2 统计端点不可用"))));
  }

  if (data.caddy && typeof data.caddy === "object") {
    if (data.caddy.available === true) {
      const caddyTiles = tiles(
        tile({ label: "请求增量", value: isNum(data.caddy.requests_delta) ? fmtInt(data.caddy.requests_delta) : null }),
        tile({ label: "错误增量", value: isNum(data.caddy.errors_delta) ? fmtInt(data.caddy.errors_delta) : null }),
      );
      if (caddyTiles) children.push(h("div", { class: "role-sub" }, h("h4", null, "Caddy"), caddyTiles));
    } else if (data.caddy.available === false) {
      children.push(h("div", { class: "role-sub" }, h("h4", null, "Caddy"),
        h("div", { class: "section-note" }, pill("warn", "Caddy 指标端点不可用"))));
    }
  }

  if (data.docker && typeof data.docker === "object") {
    const docker = data.docker;
    if (docker.available === true) {
      const dockerTiles = tiles(
        tile({ label: "运行中容器", value: isNum(docker.running) ? fmtInt(docker.running) : null }),
        tile({ label: "容器总数", value: isNum(docker.total) ? fmtInt(docker.total) : null }),
      );
      const containers = Array.isArray(docker.containers) ? docker.containers.filter((c) => c && c.name) : [];
      const containerList = containers.length
        ? h("div", { class: "role-list" }, ...containers.map((c) => h("div", { class: "role-list-item" },
          h("strong", { class: "mono" }, c.name),
          hasText(c.image) ? h("span", { class: "small muted grow" }, c.image) : h("span", { class: "spacer" }),
          hasText(c.state) ? (c.state === "running" ? pill("ok", "running") : pill("", c.state)) : null,
        )))
        : null;
      if (dockerTiles || containerList) {
        children.push(h("div", { class: "role-sub" }, h("h4", null, "Docker"), dockerTiles, containerList));
      }
    } else if (docker.available === false) {
      children.push(h("div", { class: "role-sub" }, h("h4", null, "Docker"),
        h("div", { class: "section-note" }, pill("warn", "Docker 接口不可用"))));
    }
  }

  if (isNum(data.postgres_connections) || isNum(data.postgres_db_bytes)) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "PostgreSQL"), tiles(
      tile({ label: "数据库连接数", value: isNum(data.postgres_connections) ? fmtInt(data.postgres_connections) : null }),
      tile({ label: "数据库总大小", value: isNum(data.postgres_db_bytes) ? fmtBytes(data.postgres_db_bytes) : null }),
    )));
  }

  const upstreams = Array.isArray(data.upstreams) ? data.upstreams : null;
  if (data.upstreams_available && upstreams && upstreams.length) {
    const table = dataTable([
      { label: "代理 / 节点", className: "mono", value: (u) => (hasText(u.name) ? u.name : (hasText(u.type) ? u.type : null)) },
      { label: "类型", value: (u) => (hasText(u.type) ? chip(u.type) : null) },
      {
        label: "存活",
        value: (u) => (typeof u.alive === "boolean" ? (u.alive ? pill("ok", "存活") : pill("crit", "不可用")) : null),
      },
      { label: "链路延迟", className: "r num", value: (u) => (isNum(u.delay_ms) ? `${fmtNum(u.delay_ms, 1)} ms` : null) },
      { label: "最近测速", className: "small", value: (u) => dateTimeOrNull(u.last_tested_at) },
    ], upstreams);
    if (table) children.push(h("div", { class: "role-sub" }, h("h4", null, "上游节点延迟（真实代理链路）"), table));
  } else if (data.upstreams_error || data.upstreams_source === "mihomo_api") {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "上游节点延迟（真实代理链路）"),
      h("div", { class: "section-note" }, pill("warn", `上游延迟不可用：${data.upstreams_error || "控制器不可达"}`))));
  }
  return children;
}

function desktopSection(data) {
  const children = [];
  if (data.battery && typeof data.battery === "object") {
    const b = data.battery;
    const batteryTiles = tiles(
      tile({ label: "剩余电量", value: isNum(b.pct) ? fmtPct(b.pct) : null }),
      tile({ label: "电池状态", value: isRenderable(b.status) ? b.status : null }),
      tile({ label: "充放电功率", value: isNum(b.power_w) ? `${fmtNum(b.power_w, 2)} W` : null }),
      tile({ label: "健康度", value: isNum(b.health_pct) ? fmtPct(b.health_pct) : null }),
    );
    if (batteryTiles) {
      children.push(h("div", { class: "role-sub" },
        h("h4", null, `电池${b.name ? ` · ${b.name}` : ""}`),
        batteryTiles,
      ));
    }
  }
  const fanEntries = Object.entries(data.fans_rpm || {}).filter(([label, rpm]) => hasText(label) && isNum(rpm));
  const freqTile = tile({
    label: "CPU 平均频率",
    value: isNum(data.cpu_freq_mhz) ? `${fmtNum(data.cpu_freq_mhz, 0)} MHz` : null,
  });
  const fanList = fanEntries.length
    ? h("div", { class: "role-list" }, ...fanEntries.map(([label, rpm]) => h("div", { class: "role-list-item" },
      h("span", { class: "mono grow" }, label),
      h("span", { class: "num" }, `${fmtInt(rpm)} rpm`),
    )))
    : null;
  const freqTiles = tiles(freqTile);
  if (freqTiles || fanList) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "风扇与 CPU 频率"), freqTiles, fanList));
  }
  return children;
}

function iotSection(data) {
  const children = [];
  if (data.cups_available === true) {
    const printers = Object.entries(data.printers || {}).filter(([name]) => isRenderable(name));
    if (printers.length) {
      children.push(h("div", { class: "role-sub" }, h("h4", null, "CUPS 打印机状态"),
        h("div", { class: "role-list" }, ...printers.map(([name, status]) => h("div", { class: "role-list-item" },
          h("strong", { class: "mono" }, name),
          h("span", { class: "spacer" }),
          isRenderable(status) ? h("span", { class: "small" }, status) : null,
        )))));
    }
  } else if (data.cups_available === false) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "CUPS 打印机状态"),
      h("div", { class: "section-note" }, pill("warn", "CUPS 不可用"))));
  }

  const devices = Object.entries(data.devices || {}).filter(([path, exists]) => isRenderable(path) && typeof exists === "boolean");
  const usbTile = tile({ label: "外接 USB 设备数量", value: isNum(data.usb_count) ? fmtInt(data.usb_count) : null });
  const usbTiles = tiles(usbTile);
  const deviceList = devices.length
    ? h("div", { class: "role-list" }, ...devices.map(([path, exists]) => h("div", { class: "role-list-item" },
      h("span", { class: "mono grow" }, path),
      exists ? pill("ok", "存在") : pill("crit", "缺失"),
    )))
    : null;
  if (usbTiles || deviceList) {
    children.push(h("div", { class: "role-sub" }, h("h4", null, "外接 USB 与设备路径"), usbTiles, deviceList));
  }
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
  const errorEl = h("div", { class: "section-note", hidden: true });
  proxyHistoryPanel.hidden = true;
  batteryHistoryPanel.hidden = true;
  historyGrid.hidden = true;
  container.replaceChildren(live, errorEl, historyGrid);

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
      if (!Array.isArray(children) || !children.length) continue;
      panels.push(panel(
        `角色专属 · ${ROLE_LABEL[role] || role}`,
        { iconName: ROLE_ICON[role] || "server" },
        ...children,
      ));
    }
    live.hidden = !panels.length;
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
      errorEl.hidden = true;
      errorEl.replaceChildren();
      const rx = pickSeries(payload, "hysteria2.rx_bps", "avg")[0];
      const tx = pickSeries(payload, "hysteria2.tx_bps", "avg")[0];
      const proxyOk = bidirChart(hystChart, {
        unit: "bytes/s", timestamps: ts, stepSec: step,
        rx: rx ? rx.values : [], tx: tx ? tx.values : [],
        rxLabel: "Hysteria2 接收", txLabel: "Hysteria2 发送",
      });
      proxyHistoryPanel.hidden = !proxyOk;
      const pctOk = lineChart(batteryPctChart, {
        unit: "pct", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "battery.pct", "avg"),
      });
      const powerOk = lineChart(batteryPowerChart, {
        unit: "w", timestamps: ts, stepSec: step, height: 150,
        series: pickSeries(payload, "battery.power_w", "avg"),
      });
      batteryPctChart.hidden = !pctOk;
      batteryPowerChart.hidden = !powerOk;
      batteryHistoryPanel.hidden = !pctOk && !powerOk;
      historyGrid.hidden = proxyHistoryPanel.hidden && batteryHistoryPanel.hidden;
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      proxyHistoryPanel.hidden = true;
      batteryHistoryPanel.hidden = true;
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
