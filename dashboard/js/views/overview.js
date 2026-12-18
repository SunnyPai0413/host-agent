// Global overview page: 4 summary cards + shared host collection.

import { adaptHostModel } from "../core/adapt.js";
import { aggregateGlobal } from "../core/aggregate.js";
import { h, replace } from "../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtRate, isNum,
} from "../core/format.js";
import { state } from "../core/store.js";
import { statCard } from "../ui/components.js";
import { mountHostCollection } from "./host-collection.js";

function modelsOf() {
  return state.nodes.map((node) => {
    const name = node.hostname;
    return adaptHostModel(
      node,
      state.summaries.get(name),
      state.lastGood.get(name),
      state.inventory.get(name)?.inv,
    );
  });
}

function ratePair(rx, tx, format, labels = ["接收", "发送"]) {
  const rows = [];
  if (isNum(rx)) {
    rows.push(h("div", { class: "rate-row" },
      h("span", { class: "rate-tag" }, `↓ ${labels[0]}`),
      h("span", { class: "num rx" }, format(rx)),
    ));
  }
  if (isNum(tx)) {
    rows.push(h("div", { class: "rate-row" },
      h("span", { class: "rate-tag" }, `↑ ${labels[1]}`),
      h("span", { class: "num tx" }, format(tx)),
    ));
  }
  if (!rows.length) return null;
  return h("div", { class: "rate-pair" }, ...rows);
}

export function mountOverview(root, ctx) {
  const page = h("div", { class: "page" });
  const stats = h("div", { class: "stats-grid" });
  const collectionEl = h("div", { class: "collection" });
  page.append(stats, collectionEl);
  root.replaceChildren(page);

  const collection = mountHostCollection(collectionEl, {
    getModels: modelsOf,
    onOpen: (name) => ctx.navigate({ page: "host", host: name }),
    withFilters: false,
  });

  function renderStats() {
    const models = modelsOf();
    const agg = aggregateGlobal(models);
    const mt = state.monthTraffic;

    const onlineSub = agg.unreachableNames.length
      ? `不可达：${agg.unreachableNames.join("、")}`
      : (agg.pendingCount ? `等待中 ${agg.pendingCount} 台` : "全部在线");
    const onlineCard = agg.total > 0 ? statCard({
      iconName: "server",
      label: "主机在线数 / 总数",
      value: `${agg.onlineCount} / ${agg.total}`,
      sub: onlineSub,
      level: agg.unreachableNames.length ? "crit" : (agg.pendingCount ? "warn" : null),
    }) : null;

    const realtimeValue = ratePair(agg.publicRxBps, agg.publicTxBps, fmtRate);
    const realtimeSub = agg.egressHosts.length
      ? `出口节点 ${agg.egressHosts.length} 个${agg.excludedVmCount ? ` · 已排除 ${agg.excludedVmCount} 台本地 VM 去重` : ""}`
      : null;
    const realtimeCard = statCard({
      iconName: "arrow-left-right",
      label: "公网实时流量",
      value: realtimeValue,
      sub: realtimeSub,
    });

    const monthValue = mt ? ratePair(mt.rxBytes, mt.txBytes, fmtBytes) : null;
    const monthSub = mt && mt.hosts && mt.hosts.length
      ? `去重出口节点：${mt.hosts.join("、")}${isNum(mt.since) ? ` · 统计区间 ${fmtDateTime(mt.since * 1000)} 至今` : ""}`
      : null;
    const monthCard = statCard({
      iconName: "activity",
      label: "公网累计流量（当月）",
      value: monthValue,
      sub: monthSub,
    });

    const servicesValue = agg.servicesReporting
      ? `${agg.servicesOk} 正常 / ${agg.servicesFailed} 异常`
      : null;
    const servicesCard = statCard({
      iconName: "shield-check",
      label: "服务健康状态",
      value: servicesValue,
      sub: agg.failedHosts.length
        ? `受影响主机：${agg.failedHosts.join("、")}`
        : "跨全部在线节点汇总",
      level: agg.servicesFailed > 0 ? "crit" : null,
    });

    const cards = [onlineCard, realtimeCard, monthCard, servicesCard].filter(Boolean);
    stats.hidden = !cards.length;
    replace(stats, ...cards);
  }

  function update() {
    renderStats();
    collection.update();
  }

  update();
  return {
    kind: "overview",
    update,
    destroy() { collection.destroy(); },
  };
}
