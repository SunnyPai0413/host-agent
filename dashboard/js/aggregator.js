// 跨主机汇总纯函数：严格区分物理/独立节点与重复虚拟资源，排除缺失数据与离线主机。

export function formatBytes(bytes) {
  if (bytes === null || bytes === undefined || Number.isNaN(bytes)) return "-";
  const units = ["B", "KiB", "MiB", "GiB", "TiB", "PiB"];
  let v = Number(bytes);
  let i = 0;
  while (Math.abs(v) >= 1024 && i < units.length - 1) {
    v /= 1024;
    i += 1;
  }
  return `${v.toFixed(i === 0 ? 0 : 1)} ${units[i]}`;
}

export function formatRate(bps) {
  if (bps === null || bps === undefined || Number.isNaN(bps)) return "-";
  return `${formatBytes(bps)}/s`;
}

export function formatUptime(sec) {
  if (sec === null || sec === undefined || Number.isNaN(sec)) return "-";
  const s = Math.floor(sec);
  const d = Math.floor(s / 86400);
  const h = Math.floor((s % 86400) / 3600);
  const m = Math.floor((s % 3600) / 60);
  if (d > 0) return `${d}d ${h}h`;
  if (h > 0) return `${h}h ${m}m`;
  return `${m}m`;
}

/**
 * 计算跨主机全局汇总。
 * @param {Array<{node: object, ok: boolean, summary: object|null}>} results
 * @param {"dedup"|"all"|"bare-metal"|"local-vm"|"cloud-vps"|"iot"|"workstation"} scope
 */
export function aggregateClusterSummaries(results, scope = "dedup") {
  const onlineHosts = [];
  const offlineHosts = [];

  for (const r of results) {
    if (r && r.ok && r.summary) {
      onlineHosts.push(r.summary);
    } else if (r && r.node) {
      offlineHosts.push(r.node.hostname);
    }
  }

  const onlineNames = new Set(onlineHosts.map((s) => s.hostname));

  // dedup 模式：排除已知宿主机同在集群内的重复 VM，同时保留物理裸机、独立云 VPS、IoT 与工作站；
  // 并在返回值中单独统计 local-vm 以便透明展示，避免与宿主机资源重复叠加。
  const selected = onlineHosts.filter((s) => {
    if (scope === "all") return true;
    if (scope === "dedup") {
      if (s.parent_host && onlineNames.has(s.parent_host)) return false;
      if (s.host_class === "local-vm") return false;
      return true;
    }
    return s.host_class === scope;
  });

  let cpuWeightedSum = 0;
  let cpuCoreSum = 0;
  let memUsedSum = 0;
  let memTotalSum = 0;
  let storageUsedSum = 0;
  let storageEffSum = 0;
  let pubRxSum = 0;
  let pubTxSum = 0;
  let pubCount = 0;
  let maxTemp = null;
  let maxTempHost = null;
  let minSsdLife = null;
  let minSsdHost = null;
  let servicesOk = 0;
  let servicesFailed = 0;
  let dcgPending = 0;
  let dcgActive = 0;
  let missingCpu = 0;

  for (const s of selected) {
    if (typeof s.cpu_pct === "number" && typeof s.cpu_cores === "number" && s.cpu_cores > 0) {
      cpuWeightedSum += s.cpu_pct * s.cpu_cores;
      cpuCoreSum += s.cpu_cores;
    } else {
      missingCpu += 1;
    }

    if (typeof s.mem_used_bytes === "number" && typeof s.mem_total_bytes === "number" && s.mem_total_bytes > 0) {
      memUsedSum += s.mem_used_bytes;
      memTotalSum += s.mem_total_bytes;
    }

    if (
      typeof s.storage_used_bytes === "number" &&
      typeof s.storage_effective_bytes === "number" &&
      s.storage_effective_bytes > 0
    ) {
      storageUsedSum += s.storage_used_bytes;
      storageEffSum += s.storage_effective_bytes;
    }

    // 公网流量仅累加明确具备公网出口数据的主机，避免内网/隧道重复计数
    if (typeof s.public_rx_bps === "number" || typeof s.public_tx_bps === "number") {
      pubRxSum += Number(s.public_rx_bps || 0);
      pubTxSum += Number(s.public_tx_bps || 0);
      pubCount += 1;
    }
  }

  // 硬件极值、服务计数与 DCG 待审批始终跨全部在线主机汇总（不遗漏任何 VM 异常）
  for (const s of onlineHosts) {
    if (typeof s.max_temp_c === "number" && (maxTemp === null || s.max_temp_c > maxTemp)) {
      maxTemp = s.max_temp_c;
      maxTempHost = s.hostname;
    }
    if (typeof s.min_ssd_life_pct === "number" && (minSsdLife === null || s.min_ssd_life_pct < minSsdLife)) {
      minSsdLife = s.min_ssd_life_pct;
      minSsdHost = s.hostname;
    }
    if (typeof s.services_ok === "number") servicesOk += s.services_ok;
    if (typeof s.services_failed === "number") servicesFailed += s.services_failed;
    if (typeof s.dcg_pending_count === "number") dcgPending += s.dcg_pending_count;
    if (typeof s.dcg_active_count === "number") dcgActive += s.dcg_active_count;
  }

  return {
    scope,
    totalNodes: results.length,
    onlineCount: onlineHosts.length,
    offlineHosts,
    includedResourceNodes: selected.length,
    excludedVmCount: scope === "dedup" ? onlineHosts.length - selected.length : 0,
    cpuPct: cpuCoreSum > 0 ? cpuWeightedSum / cpuCoreSum : null,
    cpuCores: cpuCoreSum,
    missingCpu,
    memUsedBytes: memTotalSum > 0 ? memUsedSum : null,
    memTotalBytes: memTotalSum > 0 ? memTotalSum : null,
    memPct: memTotalSum > 0 ? (memUsedSum / memTotalSum) * 100.0 : null,
    storageUsedBytes: storageEffSum > 0 ? storageUsedSum : null,
    storageEffectiveBytes: storageEffSum > 0 ? storageEffSum : null,
    storagePct: storageEffSum > 0 ? (storageUsedSum / storageEffSum) * 100.0 : null,
    publicRxBps: pubCount > 0 ? pubRxSum : null,
    publicTxBps: pubCount > 0 ? pubTxSum : null,
    publicEgressNodes: pubCount,
    maxTempC: maxTemp,
    maxTempHost,
    minSsdLifePct: minSsdLife,
    minSsdHost,
    servicesOk,
    servicesFailed,
    dcgPending,
    dcgActive,
  };
}
