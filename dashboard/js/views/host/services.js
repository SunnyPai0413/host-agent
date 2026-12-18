// Host detail · Services & deployment tab: systemd units, deployment state, DCG and timeline.

import { adaptServices } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtInt, fmtNum, fmtShortHash, isNum,
} from "../../core/format.js";
import { pickSeries, rangeOf, stepOf } from "../../core/history.js";
import { deploymentStatusInfo } from "../../core/status.js";
import { isRenderable } from "../../core/visibility.js";
import {
  chip, dataTable, panel, pill, tile, tiles,
} from "../../ui/components.js";
import { bucketCells, timelineChart } from "../../ui/charts.js";
import { mountHostDcgPanel } from "../dcg.js";

function statusPill(dep) {
  const info = deploymentStatusInfo(dep);
  return pill(info.pillLevel, info.label, info.icon || undefined);
}

function resourceCell(u) {
  const r = u.resources;
  if (!r) return null;
  const lines = [];
  if (isNum(r.memoryBytes)) lines.push(h("span", { class: "small" }, "内存 ", fmtBytes(r.memoryBytes)));
  if (isNum(r.cpuUsageUsec)) lines.push(h("span", { class: "small" }, "CPU 累计 ", `${(r.cpuUsageUsec / 1e6).toFixed(1)} s`));
  const ioParts = [];
  if (isNum(r.ioRBytes)) ioParts.push(`读 ${fmtBytes(r.ioRBytes)}`);
  if (isNum(r.ioWBytes)) ioParts.push(`写 ${fmtBytes(r.ioWBytes)}`);
  if (ioParts.length) lines.push(h("span", { class: "small" }, "IO ", ioParts.join(" / ")));
  if (!lines.length) return null;
  return h("div", { class: "stack", style: { gap: "2px" } }, ...lines);
}

function servicesTable(data) {
  if (!data.units.length) return null;
  return dataTable([
    { label: "Unit", className: "mono", value: (u) => u.unit || null },
    {
      label: "状态",
      value: (u) => {
        const stateText = [u.active, u.sub].filter(isRenderable).join("/");
        if (stateText) return pill(u.healthy ? "ok" : "crit", stateText);
        if (!u.healthy) return pill("crit", "异常");
        return null;
      },
    },
    { label: "Result", className: "mono small", value: (u) => u.result || null },
    { label: "重启次数", className: "r num", value: (u) => (isNum(u.restarts) ? fmtInt(u.restarts) : null) },
    { label: "退出码", className: "r num", value: (u) => (isNum(u.exitCode) ? fmtInt(u.exitCode) : null) },
    { label: "资源占用 (cgroup)", value: (u) => resourceCell(u) },
    { label: "监听端口", className: "mono small", value: (u) => (u.listenPorts.length ? u.listenPorts.join(", ") : null) },
  ], data.units, { rowClass: (u) => (u.healthy ? null : "row-crit") });
}

function deploymentPanel(data) {
  const dep = data.deployment;
  const children = [];
  if (dep) {
    const successRefCommit = dep.gitRefCommit || dep.lastSuccessfulCommit || null;
    const depTiles = tiles(
      tile({ label: "部署状态", value: statusPill(dep) }),
      tile({ label: "当前 generation", value: isNum(dep.generation) ? fmtInt(dep.generation) : null }),
      tile({
        label: "当前运行 Commit（已核对）",
        value: dep.commit && dep.commitVerified
          ? h("span", { class: "mono", title: dep.commit }, fmtShortHash(dep.commit, 12))
          : null,
      }),
      tile({
        label: "目标 Commit",
        value: dep.targetCommit ? h("span", { class: "mono", title: dep.targetCommit }, fmtShortHash(dep.targetCommit, 12)) : null,
      }),
      tile({
        label: "成功引用 Commit",
        value: successRefCommit ? h("span", { class: "mono", title: successRefCommit }, fmtShortHash(successRefCommit, 12)) : null,
        sub: dep.lastSuccessfulCommit && dep.gitRefCommit && dep.lastSuccessfulCommit !== dep.gitRefCommit
          ? `最近成功部署：${fmtShortHash(dep.lastSuccessfulCommit, 12)}`
          : null,
      }),
      tile({ label: "目标阻止状态", value: dep.targetBlocked === true ? pill("warn", "已阻止") : null }),
      tile({
        label: "待处理事务",
        value: dep.pendingPhase || dep.pendingTarget
          ? [dep.pendingPhase, dep.pendingTarget].filter(Boolean).join(" · ")
          : null,
      }),
      tile({ label: "需要重启", value: dep.rebootPending ? pill("warn", "待重启") : null }),
    );
    if (depTiles) children.push(depTiles);
  }
  if (data.certs.length) {
    const certTable = dataTable([
      { label: "域名", className: "mono small", value: (c) => c.domain || null },
      {
        label: "状态",
        value: (c) => {
          if (c.status === "ok") return pill("ok", "正常");
          if (c.status === "expiring") return pill("warn", "即将到期");
          if (c.status === "expired") return pill("crit", "已过期");
          if (isRenderable(c.status)) return pill("crit", "异常");
          return null;
        },
      },
      { label: "剩余天数", className: "r num", value: (c) => (isNum(c.days_remaining) ? fmtNum(c.days_remaining, 1) : null) },
      { label: "到期时间", className: "small", value: (c) => (c.not_after ? fmtDateTime(c.not_after) : null) },
    ], data.certs);
    if (certTable) {
      children.push(h("div", { class: "role-sub" }, h("h4", null, "ACME 证书"), certTable));
    }
  }
  if (!children.length) return null;
  return panel("部署与证书", { iconName: "git-branch" }, ...children);
}

function socketsPanel(data) {
  const sockets = data.listeningSockets || [];
  if (!sockets.length) return null;
  const table = dataTable([
    { label: "协议", className: "mono small", value: (s) => s.protocol || null },
    { label: "监听地址", className: "mono small", value: (s) => s.address || null },
    { label: "端口", className: "r num", value: (s) => (isNum(s.port) ? String(s.port) : null) },
    { label: "systemd 服务", className: "mono small", value: (s) => s.unit || null },
    { label: "进程", value: (s) => (s.process ? h("div", { class: "small" }, s.process) : null) },
  ], sockets);
  return table ? panel("监听 Socket", { iconName: "network", sub: `${sockets.length} 个` }, table) : null;
}

export function mount(container, hostCtx) {
  const {
    loadHistory, getCur, getServices, getModel, node, prefs,
    requestServices, getIncludeResources, setIncludeResources, showToast,
  } = hostCtx;
  let destroyed = false;
  let gen = 0;
  let dcgCtrl = null;
  let dcgHost = null;
  let dcgEnabledFor = false;

  const check = h("input", { type: "checkbox" });
  check.checked = Boolean(getIncludeResources());
  const toolbar = h("div", { class: "toolbar" },
    h("label", { class: "check" }, check, "按需加载 systemd cgroup CPU / 内存 / IO 占用"),
    h("span", { class: "small muted" }, "默认不读取 cgroup"),
  );
  const live = h("div", { class: "stack" });
  const dcgContainer = h("div");
  const timelineHost = h("div", { class: "chart-host" });
  const timelinePanel = panel("服务异常时间线", { iconName: "activity" }, timelineHost);
  const timelineError = h("div", { class: "section-note", hidden: true });
  timelinePanel.hidden = true;
  container.replaceChildren(toolbar, live, dcgContainer, timelineError, timelinePanel);

  check.addEventListener("change", async () => {
    setIncludeResources(check.checked);
    check.disabled = true;
    try {
      await requestServices(check.checked);
      if (!destroyed) renderLive();
    } finally {
      check.disabled = false;
    }
  });

  function renderLive() {
    const svc = getServices();
    const cur = getCur();
    const model = getModel();
    const svcForAdapt = svc ? { ...svc, deployment: cur?.deployment || svc.deployment } : { deployment: cur?.deployment };
    const data = adaptServices(svcForAdapt, cur);
    const failedNames = data.failedUnits.length
      ? data.failedUnits
      : data.units.filter((u) => !u.healthy).map((u) => u.unit);

    const summaryParts = [];
    if (data.systemdUnavailable && !data.units.length) {
      summaryParts.push(pill("warn", "systemd 状态采集不可用", "triangle-alert"));
    } else if (failedNames.length) {
      summaryParts.push(pill("crit", `${failedNames.length} 个异常服务`, "triangle-alert"));
      summaryParts.push(...failedNames.map((n) => chip(n)));
    } else if (data.available) {
      summaryParts.push(pill("ok", "全部服务正常"));
    }
    const countParts = [];
    if (data.available) {
      if (isNum(data.okCount)) countParts.push(`正常 ${fmtInt(data.okCount)}`);
      if (isNum(data.failedCount)) countParts.push(`异常 ${fmtInt(data.failedCount)}`);
    }
    if (countParts.length) summaryParts.push(h("span", { class: "small muted" }, countParts.join(" · ")));
    const summaryRow = summaryParts.length ? h("div", { class: "section-note" }, ...summaryParts) : null;

    const servicesPanel = panel(
      "受监控服务",
      { iconName: "server", sub: data.units.length ? `${data.units.length} 个单元` : null },
      summaryRow,
      servicesTable(data),
    );

    const panels = [servicesPanel, socketsPanel(data), deploymentPanel(data)].filter(Boolean);
    live.hidden = !panels.length;
    keepScroll(() => replace(live, ...panels));

    if (model.dcgEnabled && node) {
      if (!dcgCtrl || !dcgEnabledFor) {
        if (dcgCtrl) dcgCtrl.destroy();
        dcgContainer.replaceChildren();
        dcgHost = h("div");
        dcgContainer.append(dcgHost);
        dcgCtrl = mountHostDcgPanel(dcgHost, { node, showToast });
        dcgEnabledFor = true;
      }
    } else if (dcgCtrl) {
      dcgCtrl.destroy();
      dcgCtrl = null;
      dcgHost = null;
      dcgEnabledFor = false;
      dcgContainer.replaceChildren();
    }
  }

  async function refreshHistory(force = false) {
    const myGen = ++gen;
    try {
      const payload = await loadHistory(
        ["service.up_sec", "service.down_sec", "service.restarts"],
        "sum",
        force,
      );
      if (destroyed || myGen !== gen) return;
      const range = rangeOf(prefs.range);
      const nowSec = Math.floor(Date.now() / 1000);
      const t0 = nowSec - range.sec;
      const t1 = nowSec;
      const ts = payload.timestamps || [];
      const step = stepOf(payload);
      const up = pickSeries(payload, "service.up_sec", "sum");
      const down = pickSeries(payload, "service.down_sec", "sum");
      const restarts = pickSeries(payload, "service.restarts", "sum");
      const units = new Set();
      for (const list of [up, down, restarts]) for (const s of list) if (s.labels?.unit) units.add(s.labels.unit);
      const rows = [...units].sort((a, b) => a.localeCompare(b)).map((unit) => {
        const find = (list) => list.find((s) => s.labels?.unit === unit);
        const u = find(up);
        const d = find(down);
        const r = find(restarts);
        const states = ts.map((_, i) => {
          const dv = d?.values?.[i];
          const uv = u?.values?.[i];
          const rv = r?.values?.[i];
          if (isNum(dv) && dv > 0) return "bad";
          if (isNum(rv) && rv > 0) return "warn";
          if (isNum(uv) && uv > 0) return "ok";
          return "gap";
        });
        return { label: unit, cells: bucketCells(ts, states, step, t0, t1) };
      });
      const ok = timelineChart(timelineHost, { rows, t0, t1 });
      timelinePanel.hidden = !ok;
      timelineError.hidden = true;
      timelineError.replaceChildren();
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      timelinePanel.hidden = true;
      timelineError.replaceChildren(pill("crit", `历史加载失败：${err.message || "请求失败"}`, "triangle-alert"));
      timelineError.hidden = false;
    }
  }

  renderLive();
  refreshHistory(false);

  return {
    update() {
      renderLive();
      if (dcgCtrl) dcgCtrl.update();
      return refreshHistory(true);
    },
    updateLive() { renderLive(); },
    destroy() {
      destroyed = true;
      gen += 1;
      if (dcgCtrl) dcgCtrl.destroy();
    },
  };
}
