// Global aggregation. Semantics preserved from the previous dashboard:
//  * resources/traffic are summed over the de-duplicated host set (a local VM whose parent host
//    is also online, or any `local-vm`, is excluded) so public traffic is never counted twice;
//  * service counters and DCG counts are summed over every online host (no VM failure is hidden).

import { isNum } from "./format.js";

export function dedupHosts(models) {
  const online = models.filter((m) => m.state === "online");
  const onlineNames = new Set(online.map((m) => m.name));
  return online.filter((m) => {
    if (m.parentHost && onlineNames.has(m.parentHost)) return false;
    if (m.hostClass === "local-vm") return false;
    return true;
  });
}

export function aggregateGlobal(models) {
  const online = models.filter((m) => m.state === "online");
  const unreachable = models.filter((m) => m.state === "unreachable");
  const pending = models.filter((m) => m.state === "pending");
  const selected = dedupHosts(models);

  let rx = 0;
  let tx = 0;
  let hasRx = false;
  let hasTx = false;
  const egressHosts = [];
  for (const m of selected) {
    // Only hosts with an explicit public-egress sample contribute (no inference from LAN/tunnel traffic).
    if (isNum(m.pubRxBps) || isNum(m.pubTxBps)) {
      if (isNum(m.pubRxBps)) { rx += m.pubRxBps; hasRx = true; }
      if (isNum(m.pubTxBps)) { tx += m.pubTxBps; hasTx = true; }
      egressHosts.push(m.name);
    }
  }

  let servicesOk = 0;
  let servicesFailed = 0;
  let servicesReporting = 0;
  const failedHosts = [];
  for (const m of online) {
    if (isNum(m.servicesOk) || isNum(m.servicesFailed)) servicesReporting += 1;
    if (isNum(m.servicesOk)) servicesOk += m.servicesOk;
    if (isNum(m.servicesFailed)) {
      servicesFailed += m.servicesFailed;
      if (m.servicesFailed > 0) failedHosts.push(m.name);
    }
  }

  const dcgHosts = models.filter((m) => m.dcgEnabled);
  return {
    total: models.length,
    onlineCount: online.length,
    unreachableNames: unreachable.map((m) => m.name),
    pendingCount: pending.length,
    publicRxBps: hasRx ? rx : null,
    publicTxBps: hasTx ? tx : null,
    egressHosts,
    excludedVmCount: online.length - selected.length,
    servicesOk,
    servicesFailed,
    servicesReporting,
    failedHosts,
    dcgAvailable: dcgHosts.length > 0,
    dcgPending: dcgHosts.reduce((n, m) => n + (m.dcgPending || 0), 0),
  };
}
