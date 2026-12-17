// API → view-model adapters. All field names of the Host Agent API are interpreted here only;
// views consume the shapes returned below. Missing data is always `null` (never 0 / "").

import { isNum, toMs } from "./format.js";
import { evaluateHost, levelHigh, levelLow, THRESHOLDS } from "./status.js";

const num = (v) => (isNum(v) ? v : null);
const arr = (v) => (Array.isArray(v) ? v : []);
const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});

// Maximum age (seconds) before a /current section counts as stale. Sections not listed never go stale.
export const SECTION_MAX_AGE_SEC = {
  cpu: 60, memory: 90, disk: 60, network: 60, pressure: 180, temperatures: 240,
  filesystems: 1200, systemd: 240, deployment: 400,
};

export function sectionAge(cur, key, nowMs = Date.now()) {
  const ts = obj(cur)[key] && obj(cur)[key].ts;
  if (!isNum(ts)) return null;
  return Math.max(0, Math.round(nowMs / 1000 - ts));
}

export function isSectionStale(cur, key, nowMs = Date.now()) {
  const age = sectionAge(cur, key, nowMs);
  const max = SECTION_MAX_AGE_SEC[key];
  return age !== null && max !== undefined && age > max;
}

// ---------------------------------------------------------------------------
// Host list model (from /summary)
// ---------------------------------------------------------------------------

export function nodeZone(node) {
  const raw = node.location ?? node.zone ?? node.az ?? node.availabilityZone;
  return typeof raw === "string" && raw.trim() ? raw.trim() : null;
}

export function rolesOf(profiles) {
  return arr(profiles).filter((p) => p !== "common");
}

/**
 * @param node       nodes.json entry
 * @param latest     latest fetch result ({ok, summary, error, fetchedAt, latencyMs}) or undefined while pending
 * @param lastGood   last successful fetch result or undefined
 * @param inv        inventory payload (`latest.inventory`) or undefined
 */
export function adaptHostModel(node, latest, lastGood, inv) {
  const state = !latest ? "pending" : latest.ok ? "online" : "unreachable";
  const src = latest && latest.ok ? latest : lastGood;
  const s = src ? src.summary : null;
  const profiles = s ? arr(s.profiles) : [];
  const m = {
    name: node.hostname,
    domain: node.domain || null,
    node,
    state,
    error: latest && !latest.ok ? latest.error : null,
    latencyMs: latest ? latest.latencyMs : null,
    stale: state === "unreachable" && Boolean(s),
    collectedAt: src ? src.fetchedAt : null,
    zone: nodeZone(node),
    profiles,
    roles: rolesOf(profiles),
    hostClass: s ? s.host_class : null,
    parentHost: s ? s.parent_host || null : null,
    uptimeSec: s ? num(s.uptime_sec) : null,
    cpuPct: s ? num(s.cpu_pct) : null,
    cpuCores: s ? num(s.cpu_cores) : null,
    memPct: s ? num(s.mem_used_pct) : null,
    memUsed: s ? num(s.mem_used_bytes) : null,
    memTotal: s ? num(s.mem_total_bytes) : null,
    storageUsed: s ? num(s.storage_used_bytes) : null,
    storageTotal: s ? num(s.storage_effective_bytes) : null,
    storagePct: null,
    rxBps: s ? num(s.total_rx_bps) : null,
    txBps: s ? num(s.total_tx_bps) : null,
    pubRxBps: s ? num(s.public_rx_bps) : null,
    pubTxBps: s ? num(s.public_tx_bps) : null,
    tempC: s ? num(s.max_temp_c) : null,
    ssdLifePct: s ? num(s.min_ssd_life_pct) : null,
    servicesOk: s ? num(s.services_ok) : null,
    servicesFailed: s ? num(s.services_failed) : null,
    deployStatus: s ? s.deployment_status || null : null,
    deployGeneration: s ? num(s.deployment_generation) : null,
    dcgEnabled: Boolean((s && s.dcg_enabled === true) || node.dcgEnabled === true),
    dcgPending: s ? num(s.dcg_pending_count) : null,
    dcgActive: s ? num(s.dcg_active_count) : null,
    inventoryHash: s ? s.inventory_hash || null : null,
    kernel: inv && inv.board ? inv.board.kernel || null : null,
    arch: inv && inv.board ? inv.board.arch || null : null,
    osVersion: null, // not collected by the agent (see gaps.js host.os_version)
  };
  if (m.storageTotal) m.storagePct = (m.storageUsed / m.storageTotal) * 100;
  const verdict = evaluateHost(m);
  m.issues = verdict.issues;
  m.level = verdict.level;
  return m;
}

// ---------------------------------------------------------------------------
// Host detail models (from /current, /inventory, /services)
// ---------------------------------------------------------------------------

export function adaptInfo(model, cur, inv) {
  const c = obj(cur);
  const i = obj(inv);
  const cpuInv = obj(i.cpu);
  const board = obj(i.board);
  const boardText = [board.board_vendor, board.board_name].filter(Boolean).join(" ")
    || [board.product_vendor, board.product_name].filter(Boolean).join(" ") || null;
  const dep = obj(c.deployment);
  return {
    hostname: model.name,
    domain: model.domain,
    zone: model.zone,
    roles: model.roles,
    hostClass: model.hostClass,
    parentHost: model.parentHost,
    os: { kernel: board.kernel || null, arch: board.arch || null, version: null, virtualization: board.virtualization || null },
    cpu: {
      model: cpuInv.model || null,
      physicalCores: num(cpuInv.physical_cores),
      threads: num(cpuInv.logical_threads) ?? num(obj(c.cpu).cores),
      sockets: num(cpuInv.sockets),
      maxMhz: num(cpuInv.max_mhz),
    },
    board: { text: boardText, chipset: board.chipset || null, bios: [board.bios_vendor, board.bios_version].filter(Boolean).join(" ") || null },
    memTotal: num(obj(i.memory).total_bytes) ?? num(obj(c.memory).total_bytes),
    gpus: arr(i.gpus).map((g) => ({
      card: g.card, vendorId: g.vendor_id || null, deviceId: g.device_id || null, driver: g.driver || null, vramTotal: num(g.vram_total_bytes),
    })),
    uptimeSec: model.uptimeSec,
    deployGeneration: num(dep.generation) ?? model.deployGeneration,
    deployStatus: dep.status || model.deployStatus,
    collectedAt: model.collectedAt,
  };
}

export function adaptCompute(cur, inv, roles, nowMs = Date.now()) {
  const c = obj(cur);
  const cpu = obj(c.cpu);
  const mem = obj(c.memory);
  const temps = obj(c.temperatures);
  const pressure = obj(c.pressure);
  const desktop = obj(c.desktop);

  const invGpus = arr(obj(inv).gpus);
  const gpuMetrics = {
    utilPct: num(desktop.gpu_util_pct),
    vramUsed: num(desktop.gpu_vram_used_bytes),
    vramTotal: num(desktop.gpu_vram_total_bytes),
    freqMhz: num(desktop.gpu_freq_mhz),
    tempC: num(desktop.gpu_temp_c),
    powerW: num(desktop.gpu_power_w),
  };
  gpuMetrics.vramPct = isNum(gpuMetrics.vramUsed) && gpuMetrics.vramTotal ? (gpuMetrics.vramUsed / gpuMetrics.vramTotal) * 100 : null;
  const hasMetrics = [gpuMetrics.utilPct, gpuMetrics.vramUsed, gpuMetrics.tempC, gpuMetrics.powerW].some(isNum);

  // The agent collects one GPU (first DRM device with data) and does not identify it. Attach the
  // metrics to the inventory card only when that mapping is unambiguous.
  const gpus = invGpus.map((g, idx) => ({
    id: g.card || `gpu${idx}`,
    label: g.card || `GPU ${idx}`,
    pci: [g.vendor_id, g.device_id].filter(Boolean).join(":") || null,
    driver: g.driver || null,
    vramTotalInv: num(g.vram_total_bytes),
    metrics: null,
  }));
  let unidentified = null;
  if (hasMetrics) {
    if (gpus.length === 1) gpus[0].metrics = gpuMetrics;
    else if (gpus.length === 0) gpus.push({ id: "gpu", label: "GPU", pci: null, driver: null, vramTotalInv: null, metrics: gpuMetrics });
    else unidentified = gpuMetrics;
  }
  const gpuGap = roles.includes("desktop") ? "gpu.multi" : "gpu.non_desktop";

  return {
    cpu: {
      pct: num(cpu.total_pct), cores: num(cpu.cores), softirq: num(cpu.softirq_pct), steal: num(cpu.steal_pct),
      stale: isSectionStale(c, "cpu", nowMs),
    },
    cpuTempC: num(temps.cpu_c),
    maxTempC: num(temps.max_c),
    sensors: arr(temps.sensors).map((s) => ({ chip: s.chip, label: s.label, tempC: num(s.temp_c) })),
    tempStale: isSectionStale(c, "temperatures", nowMs),
    memory: {
      usedBytes: num(mem.used_bytes), totalBytes: num(mem.total_bytes), pct: num(mem.used_pct),
      swapUsed: num(mem.swap_used_bytes), swapTotal: num(mem.swap_total_bytes),
      stale: isSectionStale(c, "memory", nowMs),
    },
    pressure: {
      load1: num(pressure.load1), load5: num(pressure.load5), load15: num(pressure.load15),
      cpu: num(pressure.psi_cpu_some_pct), mem: num(pressure.psi_mem_some_pct), io: num(pressure.psi_io_some_pct),
    },
    gpus,
    unidentifiedGpu: unidentified,
    gpuVisible: gpus.length > 0 || Boolean(unidentified),
    gpuGap,
  };
}

export function diskType(name, invDisk) {
  const iface = invDisk ? invDisk.interface : null;
  if (String(name).startsWith("nvme") || iface === "nvme") return "nvme";
  if (iface === "virtio" || String(name).startsWith("vd")) return "virtual";
  if (invDisk && invDisk.rotational === true) return "hdd";
  if (invDisk && invDisk.rotational === false) return "ssd";
  return "unknown";
}

export const DISK_TYPE_LABEL = { hdd: "HDD", ssd: "SATA SSD", nvme: "NVMe SSD", virtual: "虚拟磁盘", unknown: "未知类型" };
export const DISK_IFACE_LABEL = { nvme: "NVMe", sata_sas: "SATA / SAS", virtio: "VirtIO" };

export function adaptStorage(cur, inv, nowMs = Date.now()) {
  const c = obj(cur);
  const storage = obj(c.storage);
  const fs = obj(c.filesystems);
  const diskIo = obj(c.disk);
  const smartMap = obj(storage.smart);
  const ioDevs = obj(diskIo.devices);

  const pools = arr(storage.pools).map((p) => ({
    name: p.name,
    sizeBytes: num(p.size_bytes), allocBytes: num(p.alloc_bytes), freeBytes: num(p.free_bytes),
    usedPct: num(p.used_pct), health: p.health || null, scan: p.scan || null, scrubbing: Boolean(p.scrub_in_progress),
  }));
  const zfsPools = new Set(pools.map((p) => p.name));
  const mounts = arr(fs.mounts)
    .filter((m) => !(m.fstype === "zfs" && zfsPools.has(m.pool)))
    .map((m) => ({
      mountpoint: m.mountpoint, source: m.source, fstype: m.fstype,
      totalBytes: num(m.effective_bytes), usedBytes: num(m.used_bytes), usedPct: num(m.used_pct),
      counted: Boolean(m.counts_toward_global_capacity),
    }));

  const invDisks = arr(obj(inv).disks);
  const names = [];
  const push = (n) => { if (n && !names.includes(n)) names.push(n); };
  invDisks.forEach((d) => push(d.name));
  Object.keys(smartMap).forEach(push);
  Object.keys(ioDevs).forEach(push);

  const disks = names.map((name) => {
    const d = invDisks.find((x) => x.name === name) || null;
    const sm = smartMap[name] || null;
    const io = ioDevs[name] || null;
    const type = diskType(name, d);
    const smart = sm ? {
      state: sm.state || null,
      passed: typeof sm.passed === "boolean" ? sm.passed : null,
      tempC: num(sm.temp_c),
      lifeRemainingPct: num(sm.ssd_life_remaining_pct),
      writtenBytes: num(sm.total_written_bytes),
      powerOnHours: num(sm.power_on_hours),
      errorsRaw: num(sm.smart_errors_raw), // mixed counter — never shown as a single attribute
    } : null;
    const tempThr = type === "hdd" ? THRESHOLDS.hddTemp : THRESHOLDS.ssdTemp;
    const levels = [];
    if (smart && smart.passed === false) levels.push("crit");
    if (smart) {
      levels.push(levelLow(smart.lifeRemainingPct, THRESHOLDS.ssdLife));
      levels.push(levelHigh(smart.tempC, tempThr));
    }
    const level = levels.includes("crit") ? "crit" : levels.includes("warn") ? "warn" : "ok";
    return {
      name,
      model: d ? d.model : null,
      vendor: d ? d.vendor : null,
      serial: d ? d.serial : null,
      wwn: d ? d.wwn : null,
      firmware: d ? d.firmware : null,
      sizeBytes: d ? num(d.size_bytes) : null,
      iface: d ? d.interface : null,
      rotational: d ? d.rotational : null,
      partitions: d ? arr(d.partitions) : [],
      type,
      smart,
      io: io ? {
        readBps: num(io.read_bps), writeBps: num(io.write_bps), readIops: num(io.read_iops), writeIops: num(io.write_iops),
        awaitMs: num(io.await_ms), utilPct: num(io.util_pct), queueDepth: num(io.queue_depth),
      } : null,
      level,
    };
  });

  return {
    pools,
    mounts,
    disks,
    smartCollected: Object.keys(smartMap).length > 0,
    ioTotals: { readBps: num(diskIo.total_read_bps), writeBps: num(diskIo.total_write_bps) },
    ioStale: isSectionStale(c, "disk", nowMs),
    fsStale: isSectionStale(c, "filesystems", nowMs),
    arc: storage.arc ? {
      bytes: num(storage.arc.arc_bytes), maxBytes: num(storage.arc.arc_max_bytes),
      hitPct: num(storage.arc.interval_hit_pct) ?? num(storage.arc.hit_pct),
    } : null,
    poolIo: obj(storage.pool_io),
  };
}

export function adaptNetwork(cur, inv, nowMs = Date.now()) {
  const c = obj(cur);
  const net = obj(c.network);
  const ifaces = obj(net.interfaces);
  const invNics = arr(obj(inv).nics);

  const names = [];
  const push = (n) => { if (n && !names.includes(n)) names.push(n); };
  Object.keys(ifaces).forEach(push);
  invNics.forEach((n) => push(n.name));

  const list = names.map((name) => {
    const live = ifaces[name] || null;
    const nic = invNics.find((n) => n.name === name) || null;
    return {
      name,
      rxBps: live ? num(live.rx_bps) : null, txBps: live ? num(live.tx_bps) : null,
      rxPps: live ? num(live.rx_pps) : null, txPps: live ? num(live.tx_pps) : null,
      errorsDelta: live ? num(live.errors_delta) : null, dropsDelta: live ? num(live.drops_delta) : null,
      isPublic: Boolean(live && live.is_public_egress),
      live: Boolean(live),
      oper: nic ? nic.operstate : null,
      speedMbps: nic ? num(nic.speed_mbps) : null,
      driver: nic ? nic.driver : null,
      mac: nic ? nic.mac : null,
      sfp: nic ? nic.sfp : null,
    };
  });

  const gw = obj(c.gateway);
  const mw = gw.multiwan ? obj(gw.multiwan) : null;
  const wan = mw ? {
    active: obj(mw.active),
    updatedAt: toMs(mw.updated_at),
    lines: Object.entries(obj(mw.lines)).map(([name, l]) => ({
      name, interface: l.interface || null, provider: l.provider || null, carrier: Boolean(l.carrier), pd: arr(l.pd),
      v4: l.ipv4 ? { state: l.ipv4.state, rttMs: num(l.ipv4.rtt_ms), lossPct: num(l.ipv4.loss_pct) } : null,
      v6: l.ipv6 ? { state: l.ipv6.state, rttMs: num(l.ipv6.rtt_ms), lossPct: num(l.ipv6.loss_pct) } : null,
    })),
  } : null;

  return {
    interfaces: list,
    totalRxBps: num(net.total_rx_bps), totalTxBps: num(net.total_tx_bps),
    publicRxBps: num(net.public_rx_bps), publicTxBps: num(net.public_tx_bps),
    egress: arr(net.public_egress_interfaces),
    stale: isSectionStale(c, "network", nowMs),
    wan,
  };
}

export function adaptServices(svc, cur) {
  const sd = obj(obj(svc).systemd);
  const dep = obj(obj(svc).deployment || obj(cur).deployment);
  const units = arr(sd.units).map((u) => {
    const r = u.resources && typeof u.resources === "object" ? u.resources : null;
    return {
      unit: u.unit, active: u.active_state, sub: u.sub_state, result: u.result || null,
      restarts: num(u.restarts), exitCode: num(u.exit_code), startTs: u.start_ts || null, healthy: u.healthy !== false,
      resources: r ? {
        memoryBytes: num(r.memory_bytes),
        cpuUsageUsec: num(r.cpu_usage_usec),
        ioRBytes: num(r.io_rbytes),
        ioWBytes: num(r.io_wbytes),
      } : null,
    };
  }).sort((a, b) => Number(a.healthy) - Number(b.healthy) || String(a.unit).localeCompare(String(b.unit)));
  const hasDeployment = Object.keys(dep).length > 0;
  const acme = obj(obj(svc).acme || obj(cur).acme);
  return {
    available: sd.available === true || units.length > 0,
    units,
    okCount: num(sd.ok_count),
    failedCount: num(sd.failed_count),
    failedUnits: arr(sd.failed_units),
    timers: arr(sd.timers),
    deployment: hasDeployment ? {
      generation: num(dep.generation), status: dep.status || null,
      pendingPhase: dep.pending_phase || null, pendingTarget: dep.pending_target || null,
      latestPhase: dep.latest_phase || null, latestTarget: dep.latest_target || null,
      blockedCount: num(dep.blocked_count), rebootPending: Boolean(dep.reboot_pending),
      currentSystem: dep.current_system || null,
    } : null,
    certs: arr(acme.certs),
  };
}

const ROLE_ORDER = ["gateway", "storage", "compute", "proxy", "desktop", "iot"];

export function adaptRoles(cur, roles) {
  const c = obj(cur);
  const out = [];
  for (const role of ROLE_ORDER) {
    if (!roles.includes(role)) continue;
    const d = c[role];
    out.push({ role, data: d && typeof d === "object" ? d : null });
  }
  return out;
}

// ---------------------------------------------------------------------------
// Events
// ---------------------------------------------------------------------------

const EVENT_TAB = {
  systemd: "services", deployment: "services", acme: "services",
  storage: "storage", wan: "network", mirror: "roles", build: "roles", print: "roles", device: "roles",
  system: "overview",
};

export function eventTab(ev) {
  return EVENT_TAB[ev.category] || "overview";
}

export const EVENT_CATEGORY_LABEL = {
  systemd: "系统服务", deployment: "部署", acme: "证书", storage: "存储", wan: "WAN 链路",
  mirror: "镜像同步", build: "构建", print: "打印", device: "设备", system: "系统",
};
