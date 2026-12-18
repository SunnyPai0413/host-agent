// Host detail · Services & deployment tab: systemd units, deployment state, DCG and timeline.

import { adaptServices } from "../../core/adapt.js";
import { h, keepScroll, replace } from "../../core/dom.js";
import {
  fmtBytes, fmtDateTime, fmtInt, fmtNum, fmtShortHash, isNum,
} from "../../core/format.js";
import { pickSeries, rangeOf, stepOf } from "../../core/history.js";
import { deploymentStatusInfo } from "../../core/status.js";
import {
  chip, emptyBlock, missing, panel, pill, tile, tiles,
} from "../../ui/components.js";
import { bucketCells, timelineChart } from "../../ui/charts.js";
import { mountHostDcgPanel } from "../dcg.js";

function statusPill(dep) {
  const info = deploymentStatusInfo(dep);
  return pill(info.pillLevel, info.label, info.icon || undefined);
}

function resourceCell(u) {
  const r = u.resources;
  if (!r) return h("span", { class: "small muted" }, "按需加载");
  const mem = isNum(r.memoryBytes) ? fmtBytes(r.memoryBytes) : missing({ note: false });
  const cpu = isNum(r.cpuUsageUsec) ? `${(r.cpuUsageUsec / 1e6).toFixed(1)} s` : missing({ note: false });
  const io = isNum(r.ioRBytes) || isNum(r.ioWBytes)
    ? `${isNum(r.ioRBytes) ? fmtBytes(r.ioRBytes) : "—"} / ${isNum(r.ioWBytes) ? fmtBytes(r.ioWBytes) : "—"}`
    : missing({ note: false });
  return h("div", { class: "stack", style: { gap: "2px" } },
    h("span", { class: "small" }, "内存 ", mem),
    h("span", { class: "small" }, "CPU 累计 ", cpu),
    h("span", { class: "small" }, "IO R/W ", io),
  );
}

function servicesTable(data) {
  if (!data.units.length) return emptyBlock("暂无已采集的服务单元（systemd 未启用或尚未采集）");
  return h("div", { class: "stack" },
    h("div", { class: "table-wrap glass-inset" },
      h("table", { class: "table" },
        h("thead", null, h("tr", null,
          h("th", null, "Unit"), h("th", null, "状态"), h("th", null, "Result"),
          h("th", { class: "r" }, "重启次数"), h("th", { class: "r" }, "退出码"),
          h("th", null, "资源占用 (cgroup)"), h("th", null, "监听端口"),
        )),
        h("tbody", null, ...data.units.map((u) => h(
          "tr", { class: u.healthy ? "" : "row-crit" },
          h("td", { class: "mono" }, u.unit),
          h("td", null, u.healthy ? pill("ok", `${u.active || "—"}/${u.sub || "—"}`) : pill("crit", `${u.active || "—"}/${u.sub || "—"}`)),
          h("td", { class: "mono small" }, u.result || "—"),
          h("td", { class: "r num" }, isNum(u.restarts) ? fmtInt(u.restarts) : missing({ note: false })),
          h("td", { class: "r num" }, isNum(u.exitCode) ? fmtInt(u.exitCode) : missing({ note: false })),
          h("td", null, resourceCell(u)),
          h("td", { class: "mono small" }, u.listenPorts.length ? u.listenPorts.join(", ") : missing({ note: false })),
        ))),
      )),
  );
}

function deploymentPanel(data, cur) {
  const dep = data.deployment;
  const children = [];
  if (dep) {
    const successRefCommit = dep.gitRefCommit || dep.lastSuccessfulCommit || null;
    children.push(tiles(
      tile({
        label: "部署状态",
        value: statusPill(dep),
        sub: dep.statusReason ? `原因：${dep.statusReason}` : null,
        miss: { kind: "unavailable", note: "未上报" },
      }),
      tile({ label: "当前 generation", value: isNum(dep.generation) ? fmtInt(dep.generation) : null, miss: { kind: "unavailable", note: "未提供" } }),
      tile({
        label: "当前运行 Commit（已核对）",
        value: dep.commit && dep.commitVerified
          ? h("span", { class: "mono", title: dep.commit }, fmtShortHash(dep.commit, 12))
          : null,
        sub: dep.commit && dep.commitVerified
          ? `来源：${dep.commitSource || "transaction"}`
          : "当前运行系统未匹配到 GitOps 部署记录",
        miss: { kind: "unavailable", note: "当前运行系统未匹配到 GitOps 部署记录" },
      }),
      tile({
        label: "目标 Commit",
        value: dep.targetCommit ? h("span", { class: "mono", title: dep.targetCommit }, fmtShortHash(dep.targetCommit, 12)) : null,
        miss: { kind: "unavailable", note: "无可靠部署目标" },
      }),
      tile({
        label: "成功引用 Commit",
        value: successRefCommit ? h("span", { class: "mono", title: successRefCommit }, fmtShortHash(successRefCommit, 12)) : null,
        sub: dep.lastSuccessfulCommit && dep.gitRefCommit && dep.lastSuccessfulCommit !== dep.gitRefCommit
          ? `最近成功部署：${fmtShortHash(dep.lastSuccessfulCommit, 12)}`
          : null,
        miss: { kind: "unavailable", note: "尚无成功引用记录" },
      }),
      tile({
        label: "目标阻止状态",
        value: dep.targetBlocked === true
          ? pill("warn", "已阻止")
          : dep.targetBlocked === false
            ? pill("ok", "未阻止")
            : null,
        miss: { kind: "unavailable", note: "无法判断或旧版 Agent 未提供" },
      }),
      tile({
        label: "上一历史成功 Commit",
        value: dep.lastGoodCommit ? h("span", { class: "mono", title: dep.lastGoodCommit }, fmtShortHash(dep.lastGoodCommit, 12)) : null,
        miss: { kind: "unavailable", note: "尚无历史成功记录" },
      }),
      tile({
        label: "同步阶段 / 模式",
        value: dep.syncPhase || dep.syncMode
          ? [dep.syncPhase, dep.syncMode].filter(Boolean).join(" · ")
          : null,
        miss: { kind: "unavailable", note: "无事务记录" },
      }),
      tile({
        label: "reboot_pending",
        value: dep.rebootPending ? pill("warn", "需要重启") : pill("ok", "无需重启"),
      }),
      tile({
        label: "最近部署结果",
        value: dep.latestPhase || dep.latestTarget
          ? [dep.latestPhase, dep.latestTarget].filter(Boolean).join(" · ")
          : null,
        miss: { kind: "unavailable", note: "暂无最近部署记录" },
      }),
      tile({
        label: "待处理事务 (pending)",
        value: dep.pendingPhase || dep.pendingTarget
          ? [dep.pendingPhase, dep.pendingTarget].filter(Boolean).join(" · ")
          : null,
        miss: { kind: "unavailable", note: "无待处理事务" },
      }),
      tile({
        label: "历史 blocked 记录数",
        value: isNum(dep.blockedCount) ? fmtInt(dep.blockedCount) : null,
        miss: { kind: "unavailable", note: "未提供" },
      }),
      tile({
        label: "rollbackAttempt",
        value: isNum(dep.rollbackAttempt) ? fmtInt(dep.rollbackAttempt) : null,
        miss: { kind: "unavailable", note: "未提供" },
      }),
      tile({
        label: "当前系统路径",
        value: dep.currentSystem || null,
        miss: { kind: "unavailable", note: "未提供" },
      }),
      tile({
        label: "默认 profile 闭包",
        value: dep.defaultSystem || null,
        miss: { kind: "unavailable", note: "未提供" },
      }),
    ));
    if (cur && cur.deployment && cur.deployment.ts) {
      children.push(h("div", { class: "section-note" }, `部署状态采样时间：${fmtDateTime(cur.deployment.ts * 1000)}`));
    }
  } else {
    children.push(emptyBlock("未启用 NixOS 部署状态采集或暂无数据"));
  }
  if (data.certs.length) {
    children.push(h("div", { class: "role-sub" },
      h("h4", null, "ACME 证书"),
      h("div", { class: "table-wrap glass-inset" },
        h("table", { class: "table" },
          h("thead", null, h("tr", null,
            h("th", null, "域名"), h("th", null, "状态"), h("th", { class: "r" }, "剩余天数"),
            h("th", null, "到期时间"), h("th", null, "SHA-256 指纹"),
          )),
          h("tbody", null, ...data.certs.map((c) => h(
            "tr", null,
            h("td", { class: "mono small" }, c.domain || "—"),
            h("td", null, c.status === "ok" ? pill("ok", "正常") : c.status === "expiring" ? pill("warn", "即将到期") : pill("crit", c.status || "异常")),
            h("td", { class: "r num" }, isNum(c.days_remaining) ? fmtNum(c.days_remaining, 1) : missing({ note: false })),
            h("td", { class: "small" }, c.not_after ? fmtDateTime(c.not_after) : "—"),
            h("td", { class: "mono small" }, c.fingerprint ? fmtShortHash(c.fingerprint, 20) : "—"),
          ))),
        )),
    ));
  }
  return panel("GitOps / NixOS 部署状态", { iconName: "git-branch" }, ...children);
}

function socketsPanel(data) {
  const sockets = data.listeningSockets || [];
  if (!sockets.length) return panel("监听 Socket", { iconName: "network" }, emptyBlock("未采集到监听 Socket"));
  return panel("监听 Socket", { iconName: "network", sub: `${sockets.length} 个` },
    h("div", { class: "table-wrap glass-inset" },
      h("table", { class: "table" },
        h("thead", null, h("tr", null,
          h("th", null, "协议"), h("th", null, "监听地址"), h("th", { class: "r" }, "端口"),
          h("th", null, "systemd 服务"), h("th", null, "进程"),
        )),
        h("tbody", null, ...sockets.map((s) => h(
          "tr", null,
          h("td", { class: "mono small" }, s.protocol || "—"),
          h("td", { class: "mono small" }, s.address || "—"),
          h("td", { class: "r num" }, isNum(s.port) ? String(s.port) : "—"),
          h("td", { class: "mono small" }, s.unit || "—"),
          h("td", null, h("div", { class: "small" }, s.process || "—"), h("div", { class: "mono small muted" }, s.cmdline || "")),
        ))),
      )),
  );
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
    h("span", { class: "small muted" }, "默认不读取 cgroup；勾选后重新请求 /api/v1/services?include_resources=1"),
  );
  const live = h("div", { class: "stack" });
  const dcgContainer = h("div");
  const timelineHost = h("div", { class: "chart-host" });
  const timelinePanel = panel("服务异常时间线", { iconName: "activity" }, timelineHost);
  container.replaceChildren(toolbar, live, dcgContainer, timelinePanel);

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

    const summaryRow = h("div", { class: "section-note" },
      failedNames.length
        ? [pill("crit", `${failedNames.length} 个异常服务`, "triangle-alert"), ...failedNames.map((n) => chip(n))]
        : (data.available ? pill("ok", "全部服务正常") : pill("", "无服务状态")),
      data.okCount !== null || data.failedCount !== null
        ? h("span", { class: "small muted" }, `正常 ${isNum(data.okCount) ? data.okCount : "—"} · 异常 ${isNum(data.failedCount) ? data.failedCount : "—"}`)
        : null,
    );

    const servicesPanel = panel(
      "受监控服务",
      { iconName: "server", sub: `${data.units.length} 个单元` },
      summaryRow,
      servicesTable(data),
    );

    const panels = [servicesPanel, socketsPanel(data), deploymentPanel(data, cur)];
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
      timelineChart(timelineHost, {
        rows,
        t0,
        t1,
        empty: { text: "该时间范围暂无服务状态历史（service.up_sec / down_sec / restarts）" },
      });
    } catch (err) {
      if (destroyed || myGen !== gen) return;
      replace(timelineHost, h("div", { class: "empty" }, `历史加载失败：${err.message || "请求失败"}`));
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
