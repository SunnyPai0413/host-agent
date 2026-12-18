// API → view-model adapters. All field names of the Host Agent API are interpreted here only;
// views consume the shapes returned below. Missing data is always `null` (never 0 / "").

import { isNum, toMs } from "./format.js";
import { deploymentStatusInfo, evaluateHost, levelHigh, levelLow, THRESHOLDS } from "./status.js";

const num = (v) => (isNum(v) ? v : null);
const arr = (v) => (Array.isArray(v) ? v : []);
const obj = (v) => (v && typeof v === "object" && !Array.isArray(v) ? v : {});
const boolOrNull = (v) => (typeof v === "boolean" ? v : null);
const strOrNull = (v) => (typeof v === "string" && v ? v : null);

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

function summaryLocation(s) {
  if (!s) return null;
  const raw = s.zone ?? s.location;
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
    zone: nodeZone(node) || summaryLocation(s),
    location: s && typeof s.location === "string" && s.location.trim() ? s.location.trim() : nodeZone(node),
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
    deployStatusReason: s ? strOrNull(s.deployment_status_reason) : null,
    deployGeneration: s ? num(s.deployment_generation) : null,
    deployCommit: s && typeof s.deployment_commit === "string" ? s.deployment_commit : null,
    deployTargetCommit: s ? strOrNull(s.deployment_target_commit) : null,
    deployTargetBlocked: s ? boolOrNull(s.deployment_target_blocked) : null,
    dcgEnabled: Boolean((s && s.dcg_enabled === true) || node.dcgEnabled === true),
    dcgPending: s ? num(s.dcg_pending_count) : null,
    dcgActive: s ? num(s.dcg_active_count) : null,
    inventoryHash: s ? s.inventory_hash || null : null,
    kernel: inv && inv.board ? inv.board.kernel || null : null,
    arch: inv && inv.board ? inv.board.arch || null : null,
    osVersion: inv && inv.board ? inv.board.os_pretty_name || inv.board.os_version || null : null,
  };
  if (isNum(m.storageUsed) && isNum(m.storageTotal) && m.storageTotal > 0) {
    m.storagePct = (m.storageUsed / m.storageTotal) * 100;
  }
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
    os: {
      kernel: board.kernel || null, arch: board.arch || null,
      name: board.os_name || null,
      version: board.os_pretty_name || [board.os_name, board.os_version].filter(Boolean).join(" ") || null,
      versionId: board.os_version_id || null,
      buildId: board.os_build_id || null,
      virtualization: board.virtualization || null,
    },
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
      card: g.card, name: g.name || null, pciSlot: g.pci_slot || null,
      vendorId: g.vendor_id || null, deviceId: g.device_id || null, driver: g.driver || null, vramTotal: num(g.vram_total_bytes),
    })),
    location: model.location || null,
    zone: model.zone || null,
    uptimeSec: model.uptimeSec,
    deployGeneration: num(dep.generation) ?? model.deployGeneration,
    deployStatus: dep.status || model.deployStatus,
    deployStatusReason: strOrNull(dep.status_reason) || model.deployStatusReason || null,
    deployCommit: dep.commit || model.deployCommit || null,
    deployTargetCommit: strOrNull(dep.target_commit) || model.deployTargetCommit || null,
    deployTargetBlocked: typeof dep.target_blocked === "boolean" ? dep.target_blocked : model.deployTargetBlocked,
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
  const gpuSection = obj(c.gpu);
  const liveDevices = arr(gpuSection.devices).filter((d) => d && typeof d === "object");

  const invGpus = arr(obj(inv).gpus);
  const metricsOf = (d) => {
    if (!d) return null;
    const utilPct = num(d.util_pct);
    const vramUsed = num(d.vram_used_bytes);
    const vramTotal = num(d.vram_total_bytes);
    const metrics = {
      utilPct,
      vramUsed,
      vramTotal,
      vramPct: isNum(vramUsed) && vramTotal ? (vramUsed / vramTotal) * 100 : null,
      freqMhz: num(d.freq_mhz),
      tempC: num(d.temp_c),
      powerW: num(d.power_w),
    };
    const has = [metrics.utilPct, metrics.vramUsed, metrics.tempC, metrics.powerW, metrics.freqMhz].some(isNum);
    return has ? metrics : null;
  };

  const gpus = [];
  const usedLive = new Set();
  invGpus.forEach((g, idx) => {
    const slot = g.pci_slot || null;
    let match = liveDevices.find((d) => slot && d.pci === slot);
    if (!match && liveDevices.length === 1 && invGpus.length === 1 && !usedLive.has(0)) match = liveDevices[0];
    if (!match) match = liveDevices.find((d, di) => !usedLive.has(di) && (d.card === g.card || d.id === g.card));
    if (match) usedLive.add(liveDevices.indexOf(match));
    gpus.push({
      id: (match && match.id) || slot || g.card || `gpu${idx}`,
      card: g.card || null,
      label: g.name || (match && match.name) || g.card || `GPU ${idx}`,
      name: g.name || (match && match.name) || null,
      pci: slot || (match && match.pci) || null,
      driver: g.driver || (match && match.driver) || null,
      vramTotalInv: num(g.vram_total_bytes) ?? (match ? num(match.vram_total_bytes) : null),
      metrics: metricsOf(match),
    });
  });
  liveDevices.forEach((d, idx) => {
    if (usedLive.has(idx)) return;
    const m = metricsOf(d);
    gpus.push({
      id: d.id || d.card || `gpu${idx}`,
      card: d.card || null,
      label: d.name || d.card || `GPU ${idx}`,
      name: d.name || null,
      pci: d.pci || null,
      driver: d.driver || null,
      vramTotalInv: num(d.vram_total_bytes),
      metrics: m,
    });
  });
  // Legacy fallback for older agents that only populated desktop.gpu_*.
  if (!liveDevices.length) {
    const legacy = {
      util_pct: desktop.gpu_util_pct,
      vram_used_bytes: desktop.gpu_vram_used_bytes,
      vram_total_bytes: desktop.gpu_vram_total_bytes,
      freq_mhz: desktop.gpu_freq_mhz,
      temp_c: desktop.gpu_temp_c,
      power_w: desktop.gpu_power_w,
    };
    const legacyMetrics = metricsOf(legacy);
    if (legacyMetrics) {
      if (gpus.length === 1 && !gpus[0].metrics) gpus[0].metrics = legacyMetrics;
      else if (gpus.length === 0) {
        gpus.push({
          id: "gpu", card: null, label: "GPU", name: null, pci: null, driver: null,
          vramTotalInv: legacyMetrics.vramTotal, metrics: legacyMetrics,
        });
      }
    }
  }
  const gpuVisible = gpus.length > 0;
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
    gpuVisible,
    gpuAvailable: gpuSection.available !== false,
    gpuGap: null,
    unidentifiedGpu: null,
  };
}

export function diskType(name, invDisk, smartType = null) {
  const iface = invDisk ? invDisk.interface : null;
  if (String(name).startsWith("nvme") || iface === "nvme" || smartType === "nvme") return "nvme";
  if (iface === "virtio" || String(name).startsWith("vd")) return "virtual";
  if (smartType === "hdd") return "hdd";
  if (smartType === "sata_ssd") return "ssd";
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
    vdevs: arr(p.vdevs).map((v) => ({
      name: v.name, type: v.type || "disk", state: v.state || null,
      readErrors: num(v.read_errors), writeErrors: num(v.write_errors), cksumErrors: num(v.cksum_errors),
    })),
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
    const type = diskType(name, d, sm ? sm.type : null);
    const smart = sm ? {
      state: sm.state || null,
      passed: typeof sm.passed === "boolean" ? sm.passed : null,
      tempC: num(sm.temp_c),
      maxTempC: num(sm.max_temp_c),
      lifeRemainingPct: num(sm.ssd_life_remaining_pct),
      writtenBytes: num(sm.total_written_bytes),
      powerOnHours: num(sm.power_on_hours),
      powerCycles: num(sm.power_cycle_count),
      errorsRaw: num(sm.smart_errors_raw), // mixed counter — never shown as a single attribute
      collectedAt: num(sm.collected_at),
      lastAttemptAt: num(sm.last_attempt_at),
      type: sm.type || null,
      model: sm.model || null,
      serial: sm.serial || null,
      firmware: sm.firmware || null,
      protocol: sm.protocol || null,
      rotationRate: num(sm.rotation_rate),
      ataAttributes: sm.ata_attributes && typeof sm.ata_attributes === "object" ? sm.ata_attributes : {},
      hdd: sm.hdd && typeof sm.hdd === "object" ? sm.hdd : null,
      sata: sm.sata && typeof sm.sata === "object" ? sm.sata : null,
      nvme: sm.nvme && typeof sm.nvme === "object" ? sm.nvme : null,
      errorLog: sm.error_log && typeof sm.error_log === "object" ? sm.error_log : null,
      stableId: sm.stable_id || null,
      error: sm.error || null,
    } : null;
    const tempThr = type === "hdd" ? THRESHOLDS.hddTemp : THRESHOLDS.ssdTemp;
    const levels = [];
    if (smart && smart.state === "active") {
      if (smart.passed === false) levels.push("crit");
      levels.push(levelLow(smart.lifeRemainingPct, THRESHOLDS.ssdLife));
      levels.push(levelHigh(smart.tempC, tempThr));
    }
    const level = levels.includes("crit") ? "crit" : levels.includes("warn") ? "warn" : null;
    return {
      name,
      stableId: (d && d.id) || (smart && smart.stableId) || null,
      model: (d && d.model) || (smart && smart.model) || null,
      vendor: d ? d.vendor : null,
      serial: (d && d.serial) || (smart && smart.serial) || null,
      wwn: d ? d.wwn : null,
      firmware: (d && d.firmware) || (smart && smart.firmware) || null,
      sizeBytes: d ? num(d.size_bytes) : null,
      iface: d ? d.interface : null,
      rotational: d ? d.rotational : null,
      partitions: d ? arr(d.partitions) : [],
      type,
      smart,
      io: io ? {
        readBps: num(io.read_bps), writeBps: num(io.write_bps), readIops: num(io.read_iops), writeIops: num(io.write_iops),
        awaitMs: num(io.await_ms), readAwaitMs: num(io.read_await_ms), writeAwaitMs: num(io.write_await_ms),
        utilPct: num(io.util_pct), queueDepth: num(io.queue_depth),
      } : null,
      level,
    };
  });

  const raid = arr(storage.raid).map((a) => ({
    name: a.name, state: a.state || null, level: a.level || null, degraded: Boolean(a.degraded),
    sync: a.sync || null,
    devices: arr(a.devices).map((d) => ({ name: d.name, index: d.index, state: d.state || "active" })),
  }));
  return {
    pools,
    mounts,
    disks,
    smartCollected: Object.keys(smartMap).length > 0,
    vdevs: obj(storage.vdevs),
    raid,
    mirrors: obj(storage.mirrors),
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
  const addrMap = obj(net.addresses);
  const invNics = arr(obj(inv).nics);

  const names = [];
  const push = (n) => { if (n && !names.includes(n)) names.push(n); };
  Object.keys(ifaces).forEach(push);
  Object.keys(addrMap).forEach(push);
  invNics.forEach((n) => push(n.name));

  const list = names.map((name) => {
    const live = ifaces[name] || null;
    const nic = invNics.find((n) => n.name === name) || null;
    const addrInfo = addrMap[name] || {};
    return {
      name,
      rxBps: live ? num(live.rx_bps) : null, txBps: live ? num(live.tx_bps) : null,
      rxPps: live ? num(live.rx_pps) : null, txPps: live ? num(live.tx_pps) : null,
      errorsDelta: live ? num(live.errors_delta) : null, dropsDelta: live ? num(live.drops_delta) : null,
      isPublic: Boolean(live && live.is_public_egress),
      live: Boolean(live),
      oper: nic ? nic.operstate : (addrInfo.operstate || null),
      speedMbps: nic ? num(nic.speed_mbps) : null,
      driver: nic ? nic.driver : null,
      mac: nic ? nic.mac : (addrInfo.mac || null),
      sfp: nic ? nic.sfp : null,
      addresses: arr(addrInfo.addresses).map((a) => ({
        family: a.family, local: a.local, prefixlen: num(a.prefixlen),
        scope: a.scope || null, kind: a.kind || "lan",
        deprecated: Boolean(a.deprecated), temporary: Boolean(a.temporary), dynamic: Boolean(a.dynamic),
      })),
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

  const routesRaw = obj(net.routes || gw.routes);
  const routes = {
    default4: arr(routesRaw.default4).map((r) => ({
      family: "ipv4", dst: r.dst || "default", gateway: r.gateway || null, dev: r.dev || null,
      table: r.table || null, protocol: r.protocol || null, metric: num(r.metric), prefsrc: r.prefsrc || null,
    })),
    default6: arr(routesRaw.default6).map((r) => ({
      family: "ipv6", dst: r.dst || "default", gateway: r.gateway || null, dev: r.dev || null,
      table: r.table || null, protocol: r.protocol || null, metric: num(r.metric), prefsrc: r.prefsrc || null,
    })),
    rules4: arr(routesRaw.rules4).map((r) => ({
      priority: num(r.priority), src: r.src || null, dst: r.dst || null, dev: r.dev || null,
      table: r.table || null, fwmark: r.fwmark || null, action: r.action || null, iif: r.iif || null, oif: r.oif || null,
    })),
    rules6: arr(routesRaw.rules6).map((r) => ({
      priority: num(r.priority), src: r.src || null, dst: r.dst || null, dev: r.dev || null,
      table: r.table || null, fwmark: r.fwmark || null, action: r.action || null, iif: r.iif || null, oif: r.oif || null,
    })),
  };
  const tunnelsRaw = arr(net.tunnels && net.tunnels.length ? net.tunnels : gw.tunnels);
  const tunnels = tunnelsRaw.map((t) => ({
    type: t.type || "tunnel",
    name: t.name || t.interface || "tunnel",
    interface: t.interface || null,
    peer: t.peer || null,
    endpoint: t.endpoint || null,
    allowedIps: arr(t.allowed_ips),
    state: t.state || "unknown",
    lastHandshake: t.last_handshake ?? null,
    rxBytes: num(t.rx_bytes),
    txBytes: num(t.tx_bytes),
    relay: t.relay || null,
    self: Boolean(t.self),
  }));

  return {
    interfaces: list,
    totalRxBps: num(net.total_rx_bps), totalTxBps: num(net.total_tx_bps),
    publicRxBps: num(net.public_rx_bps), publicTxBps: num(net.public_tx_bps),
    egress: arr(net.public_egress_interfaces),
    stale: isSectionStale(c, "network", nowMs),
    wan,
    publicIpv4: net.public_ipv4 || null,
    publicIpv6: net.public_ipv6 || null,
    publicIpv4All: arr(net.public_ipv4_all),
    publicIpv6All: arr(net.public_ipv6_all),
    lanIps: arr(net.lan_ips),
    tailscaleIps: arr(net.tailscale_ips),
    routes,
    tunnels,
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
      listenPorts: arr(u.listen_ports).map((p) => num(p)).filter(isNum),
      resources: r ? {
        memoryBytes: num(r.memory_bytes),
        cpuUsageUsec: num(r.cpu_usage_usec),
        ioRBytes: num(r.io_rbytes),
        ioWBytes: num(r.io_wbytes),
      } : null,
    };
  }).sort((a, b) => Number(a.healthy) - Number(b.healthy) || String(a.unit).localeCompare(String(b.unit)));
  const listeningSockets = arr(sd.listening_sockets).map((s) => ({
    protocol: s.protocol || null, address: s.address || null, port: num(s.port),
    pid: num(s.pid), process: s.process || null, cmdline: s.cmdline || null, unit: s.unit || null,
  }));
  const hasDeployment = Object.keys(dep).length > 0;
  const acme = obj(obj(svc).acme || obj(cur).acme);
  return {
    available: sd.available === true || units.length > 0,
    units,
    okCount: num(sd.ok_count),
    failedCount: num(sd.failed_count),
    failedUnits: arr(sd.failed_units),
    timers: arr(sd.timers),
    listeningSockets,
    deployment: hasDeployment ? (() => {
      const statusInfo = deploymentStatusInfo(dep);
      return {
        generation: num(dep.generation), status: dep.status || null,
        statusReason: strOrNull(dep.status_reason),
        statusKey: statusInfo.key,
        statusLabel: statusInfo.label,
        statusLevel: statusInfo.level,
        statusPillLevel: statusInfo.pillLevel,
        statusIcon: statusInfo.icon,
        pendingPhase: dep.pending_phase || null, pendingTarget: dep.pending_target || null,
        latestPhase: dep.latest_phase || null, latestTarget: dep.latest_target || null,
        blockedCount: num(dep.blocked_count), rebootPending: Boolean(dep.reboot_pending),
        currentSystem: dep.current_system || null,
        commit: dep.commit || null,
        commitSource: dep.commit_source || null,
        commitVerified: Boolean(dep.commit_verified),
        targetCommit: strOrNull(dep.target_commit),
        targetBlocked: boolOrNull(dep.target_blocked),
        gitRefCommit: dep.git_ref_commit || null,
        lastSuccessfulCommit: dep.last_successful_commit || null,
        lastGoodCommit: dep.last_good_commit || null,
        syncPhase: dep.sync_phase || null,
        syncMode: dep.sync_mode || null,
        rollbackAttempt: num(dep.rollback_attempt),
        lastGood: dep.last_good || null,
        resultUpdatedAt: num(dep.result_updated_at),
        defaultSystem: dep.default_system || null,
      };
    })() : null,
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
