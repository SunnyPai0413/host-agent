// DCG one-time approval queue view and reusable queue panels for host detail.

import { fetchHostDcgQueue, postDcgMutation } from "../core/api.js";
import { h, replace } from "../core/dom.js";
import { fmtDateTime, fmtShortHash, isNum } from "../core/format.js";
import { isRenderable } from "../core/visibility.js";
import { emit, state } from "../core/store.js";
import {
  emptyBlock, icon, panel, pill, toast as defaultToast,
} from "../ui/components.js";

let preview = null;

function ensurePreviewDialog() {
  if (preview && preview.dialog.isConnected) return preview;
  const dialog = h("dialog", { class: "modal narrow dcg-preview" });
  const title = h("h3", null, "完整命令预览");
  const closeBtn = h("button", { type: "button", class: "btn btn-icon btn-sm", title: "关闭", "aria-label": "关闭" }, icon("x"));
  const head = h("div", { class: "modal-head" }, title, h("div", { class: "spacer" }, closeBtn));
  const meta = h("dl", { class: "kv dcg-preview-meta" });
  const command = h("pre", { class: "code" });
  const actions = h("div", { class: "modal-foot" });
  const body = h("div", { class: "modal-body" }, meta, h("div", { class: "stack" }, h("span", { class: "small muted" }, "待执行命令"), command));
  dialog.append(head, body, actions);
  closeBtn.addEventListener("click", () => dialog.close());
  dialog.addEventListener("click", (ev) => { if (ev.target === dialog) dialog.close(); });
  const mount = document.getElementById("dialog-root") || document.body;
  mount.append(dialog);
  preview = { dialog, title, meta, command, actions };
  return preview;
}

function metaPairs(entry, kind) {
  const pairs = [];
  const add = (key, value) => { if (isRenderable(value)) pairs.push([key, value]); };
  add("主机", entry.hostname);
  add("短码", entry.short_code);
  add(kind === "pending" ? "工作目录" : "作用域", entry.cwd || entry.scope_path);
  add("拦截原因", entry.reason);
  if (isRenderable(entry.created_at)) add("创建时间", fmtDateTime(entry.created_at));
  if (isRenderable(entry.expires_at)) add("过期时间", fmtDateTime(entry.expires_at));
  if (typeof entry.single_use === "boolean") add("授权模式", entry.single_use ? "single-use（单次有效）" : "reusable");
  return pairs;
}

async function mutateEntry(entry, path, actionLabel, { showToast, onChanged, button }) {
  if (button) button.disabled = true;
  try {
    await postDcgMutation(entry.baseUrl, path);
    showToast(`${entry.hostname} 已完成${actionLabel}`);
    await onChanged?.();
    return true;
  } catch (err) {
    showToast(err.message || "DCG 操作失败");
    return false;
  } finally {
    if (button) button.disabled = false;
  }
}

export function openDcgPreview(entry, kind, { showToast = defaultToast, onChanged } = {}) {
  const refs = ensurePreviewDialog();
  refs.title.textContent = kind === "pending"
    ? `待审批命令预览 · ${entry.hostname || ""}`
    : `有效单次授权详情 · ${entry.hostname || ""}`;
  replace(refs.meta, ...metaPairs(entry, kind).flatMap(([k, v]) => [h("dt", null, k), h("dd", null, v)]));
  refs.command.textContent = entry.command || "";

  const buttons = [];
  const close = () => refs.dialog.close();

  if (kind === "pending") {
    const rejectBtn = h("button", { type: "button", class: "btn btn-danger" }, "拒绝请求");
    rejectBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认拒绝并移除主机 ${entry.hostname} 的待审批请求 ${entry.short_code || ""}？`)) return;
      const ok = await mutateEntry(entry, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/reject`, "拒绝请求", { showToast, onChanged, button: rejectBtn });
      if (ok) close();
    });
    const approveBtn = h("button", { type: "button", class: "btn btn-ok" }, "单次批准 (single-use)");
    approveBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认单次批准主机 ${entry.hostname} 执行以下命令？\n\n${entry.command || ""}`)) return;
      const ok = await mutateEntry(entry, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/approve`, "单次批准", { showToast, onChanged, button: approveBtn });
      if (ok) close();
    });
    buttons.push(rejectBtn, approveBtn);
  } else {
    const revokeBtn = h("button", { type: "button", class: "btn btn-danger" }, "撤销授权");
    revokeBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认撤销主机 ${entry.hostname} 上的有效授权 ${entry.short_code || ""}？`)) return;
      const ok = await mutateEntry(entry, `/api/v1/dcg/active/${encodeURIComponent(entry.full_hash)}/revoke`, "撤销授权", { showToast, onChanged, button: revokeBtn });
      if (ok) close();
    });
    buttons.push(revokeBtn);
  }
  replace(refs.actions, ...buttons);
  if (!refs.dialog.open) refs.dialog.showModal();
}

function renderEntryCard(entry, kind, opts) {
  const tags = h(
    "div", { class: "dcg-card-head" },
    isRenderable(entry.hostname) ? h("span", { class: "dcg-tag host" }, icon("server", 12), entry.hostname) : null,
    isRenderable(entry.short_code) ? h("span", { class: "dcg-tag code" }, `CODE ${entry.short_code}`) : null,
    isRenderable(entry.full_hash) ? h("span", { class: "dcg-tag hash" }, `HASH ${fmtShortHash(entry.full_hash, 12)}`) : null,
    entry.single_use ? h("span", { class: "dcg-tag single" }, "single-use") : null,
  );
  const reason = isRenderable(entry.reason) ? h("div", { class: "dcg-reason" }, entry.reason) : null;
  const command = isRenderable(entry.command) ? h("pre", { class: "code dcg-command" }, entry.command) : null;
  const metaParts = [];
  const scope = isRenderable(entry.cwd) ? entry.cwd : (isRenderable(entry.scope_path) ? entry.scope_path : null);
  if (scope) metaParts.push(`目录：${scope}`);
  if (isRenderable(entry.expires_at)) metaParts.push(`过期：${fmtDateTime(entry.expires_at)}`);
  const meta = metaParts.length ? h("span", { class: "dcg-meta" }, metaParts.join(" · ")) : null;
  const actions = h("div", { class: "dcg-actions" });
  const previewBtn = h("button", { type: "button", class: "btn btn-sm" }, icon("search"), "完整预览");
  previewBtn.addEventListener("click", () => openDcgPreview(entry, kind, opts));
  actions.append(previewBtn);

  if (kind === "pending") {
    const approveBtn = h("button", { type: "button", class: "btn btn-sm btn-ok" }, icon("check"), "单次批准");
    approveBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认单次批准主机 ${entry.hostname} 执行以下命令？\n\n${entry.command || ""}`)) return;
      await mutateEntry(entry, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/approve`, "单次批准", { ...opts, button: approveBtn });
    });
    const rejectBtn = h("button", { type: "button", class: "btn btn-sm btn-danger" }, icon("x"), "拒绝");
    rejectBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认拒绝主机 ${entry.hostname} 的待审批请求 ${entry.short_code || ""}？`)) return;
      await mutateEntry(entry, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/reject`, "拒绝请求", { ...opts, button: rejectBtn });
    });
    actions.append(approveBtn, rejectBtn);
  } else {
    const revokeBtn = h("button", { type: "button", class: "btn btn-sm btn-danger" }, icon("x"), "撤销");
    revokeBtn.addEventListener("click", async () => {
      if (!window.confirm(`确认撤销主机 ${entry.hostname} 上的有效授权 ${entry.short_code || ""}？`)) return;
      await mutateEntry(entry, `/api/v1/dcg/active/${encodeURIComponent(entry.full_hash)}/revoke`, "撤销授权", { ...opts, button: revokeBtn });
    });
    actions.append(revokeBtn);
  }
  return h("article", { class: "dcg-card glass-inset" }, tags, reason, command, h("div", { class: "dcg-foot" }, meta, actions));
}

export function renderDcgPanels(container, { pending = [], active = [], onChanged, showToast = defaultToast, emptyText = null } = {}) {
  const opts = { onChanged, showToast };
  const panels = [];
  if (pending.length) {
    panels.push(panel(
      "待审批队列（Pending）",
      { iconName: "shield-check", sub: `${pending.length} 项` },
      h("div", { class: "dcg-grid" }, ...pending.map((e) => renderEntryCard(e, "pending", opts))),
    ));
  }
  if (active.length) {
    panels.push(panel(
      "有效一次性授权（Active Single-Use）",
      { iconName: "shield-check", sub: `${active.length} 项` },
      h("div", { class: "dcg-grid" }, ...active.map((e) => renderEntryCard(e, "active", opts))),
    ));
  }
  if (!panels.length) {
    replace(container, ...(emptyText ? [emptyBlock(emptyText)] : []));
    return false;
  }
  replace(container, ...panels);
  return true;
}

function dcgEnabledNodes() {
  return state.nodes.filter((node) => {
    const latest = state.summaries.get(node.hostname);
    if (latest && latest.ok && latest.summary) return latest.summary.dcg_enabled === true;
    return node.dcgEnabled === true;
  });
}

function sortQueue(items) {
  return [...items].sort((a, b) => String(b.created_at || "").localeCompare(String(a.created_at || "")));
}

export function mountDcgView(root, ctx) {
  const showToast = ctx.showToast || defaultToast;
  const page = h("div", { class: "page" });
  const toolbar = h("div", { class: "toolbar" });
  const info = h("div", { class: "toolbar-group" });
  const refreshBtn = h("button", { type: "button", class: "btn btn-sm" }, icon("refresh-cw"), "刷新队列");
  const updated = h("span", { class: "small muted", hidden: true });
  toolbar.append(info, h("div", { class: "toolbar-group" }, updated, refreshBtn));
  const panels = h("div", { class: "dcg-panel-list" });
  page.append(toolbar, panels);
  root.replaceChildren(page);

  let destroyed = false;
  let loading = false;

  async function refresh() {
    if (destroyed || loading) return;
    loading = true;
    refreshBtn.classList.add("spin");
    try {
      const nodes = dcgEnabledNodes();
      const settled = await Promise.allSettled(nodes.map((n) => fetchHostDcgQueue(n)));
      if (destroyed) return;
      const pending = [];
      const active = [];
      const errors = [];
      for (const item of settled) {
        if (item.status !== "fulfilled") {
          errors.push(item.reason?.message || "请求失败");
          continue;
        }
        const res = item.value;
        if (!res.ok) {
          errors.push(`${res.node.hostname}: ${res.error || "请求失败"}`);
          continue;
        }
        pending.push(...res.pending);
        active.push(...res.active);
      }
      state.dcg = { pending: sortQueue(pending), active: sortQueue(active), fetchedAt: Date.now(), errors };
      emit("dcg", state.dcg);
      renderDcgPanels(panels, {
        pending: state.dcg.pending,
        active: state.dcg.active,
        showToast,
        onChanged: refresh,
        emptyText: errors.length ? null : "当前没有待审批或有效的一次性授权",
      });
      info.replaceChildren(
        pill(state.dcg.pending.length ? "warn" : "ok", `待审批 ${state.dcg.pending.length} 项`),
        pill("", `有效授权 ${state.dcg.active.length} 项`),
        errors.length ? pill("crit", `${errors.length} 台主机拉取失败`, "triangle-alert") : null,
      );
      updated.textContent = `更新于 ${fmtDateTime(Date.now())}`;
      updated.hidden = false;
    } finally {
      loading = false;
      refreshBtn.classList.remove("spin");
    }
  }

  refreshBtn.addEventListener("click", refresh);
  refresh();

  return {
    kind: "dcg",
    update: refresh,
    destroy() { destroyed = true; },
  };
}

/** Single-host DCG queue embedded in the host services tab. */
export function mountHostDcgPanel(container, { node, showToast = defaultToast } = {}) {
  const panels = h("div", { class: "dcg-panel-list" });
  const wrap = h("div", { class: "stack" }, panels);
  container.replaceChildren(wrap);
  let destroyed = false;
  let loading = false;

  async function update() {
    if (destroyed || loading || !node) return;
    loading = true;
    try {
      const res = await fetchHostDcgQueue(node);
      if (destroyed) return;
      if (!res.ok) {
        replace(panels, emptyBlock(`DCG 队列拉取失败：${res.error || "请求失败"}`));
        return;
      }
      if (!res.dcgEnabled) {
        replace(panels);
        return;
      }
      renderDcgPanels(panels, {
        pending: sortQueue(res.pending),
        active: sortQueue(res.active),
        showToast,
        onChanged: update,
      });
    } finally {
      loading = false;
    }
  }

  update();
  return {
    update,
    destroy() { destroyed = true; },
  };
}
