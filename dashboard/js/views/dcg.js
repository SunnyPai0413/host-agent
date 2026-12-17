// DCG 一次性审批队列视图：完整保留既有展示、完整命令预览弹窗、确认弹窗与单次批准/拒绝/撤销。

import { postDcgMutation } from "../api.js";

function makeEl(tag, className, text) {
  const el = document.createElement(tag);
  if (className) el.className = className;
  if (text !== undefined) el.textContent = text;
  return el;
}

function formatTime(iso) {
  if (!iso) return "-";
  const d = new Date(iso);
  if (Number.isNaN(d.getTime())) return iso;
  return d.toLocaleString("zh-CN", { hour12: false });
}

function shortHash(hash) {
  if (!hash) return "-";
  return hash.length > 12 ? `${hash.slice(0, 12)}...` : hash;
}

export function renderDcgView(root, { pending, active, dialogEls, showToast, onRefresh }) {
  root.replaceChildren();

  async function mutateEntry(nodeUrl, path, actionLabel, hostname) {
    await postDcgMutation(nodeUrl, path);
    showToast(`${hostname} 已完成${actionLabel}`);
    await onRefresh();
  }

  function openPreview(entry, kind) {
    dialogEls.previewTitle.textContent =
      kind === "pending"
        ? `待审批命令预览 · ${entry.hostname}`
        : `有效单次授权详情 · ${entry.hostname}`;

    dialogEls.previewMeta.replaceChildren();
    const pairs = [
      ["主机", entry.hostname],
      ["短码", entry.short_code || "-"],
      ["完整哈希", entry.full_hash || "-"],
      [kind === "pending" ? "工作目录" : "作用域", entry.cwd || entry.scope_path || "-"],
      ["拦截原因", entry.reason || "-"],
      ["创建时间", formatTime(entry.created_at)],
      ["过期时间", formatTime(entry.expires_at)],
      ["授权模式", entry.single_use ? "single-use（单次有效）" : "reusable"],
    ];
    for (const [k, v] of pairs) {
      dialogEls.previewMeta.append(makeEl("dt", "", k), makeEl("dd", "", v));
    }
    dialogEls.previewCommand.textContent = entry.command || "";

    dialogEls.previewActions.replaceChildren();
    if (kind === "pending") {
      const approveBtn = makeEl("button", "btn btn-approve", "单次批准 (single-use)");
      approveBtn.type = "button";
      approveBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认单次批准主机 ${entry.hostname} 执行以下原始命令？\n\n${entry.command}`)) return;
        approveBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/approve`, "单次批准", entry.hostname);
          dialogEls.previewDialog.close();
        } catch (err) {
          showToast(err.message);
        } finally {
          approveBtn.disabled = false;
        }
      });

      const rejectBtn = makeEl("button", "btn btn-danger", "拒绝请求");
      rejectBtn.type = "button";
      rejectBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认拒绝并移除主机 ${entry.hostname} 的待审批请求 ${entry.short_code}？`)) return;
        rejectBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/reject`, "拒绝请求", entry.hostname);
          dialogEls.previewDialog.close();
        } catch (err) {
          showToast(err.message);
        } finally {
          rejectBtn.disabled = false;
        }
      });
      dialogEls.previewActions.append(rejectBtn, approveBtn);
    } else {
      const revokeBtn = makeEl("button", "btn btn-danger", "撤销授权");
      revokeBtn.type = "button";
      revokeBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认撤销主机 ${entry.hostname} 上的有效授权 ${entry.short_code}？`)) return;
        revokeBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/active/${encodeURIComponent(entry.full_hash)}/revoke`, "撤销授权", entry.hostname);
          dialogEls.previewDialog.close();
        } catch (err) {
          showToast(err.message);
        } finally {
          revokeBtn.disabled = false;
        }
      });
      dialogEls.previewActions.append(revokeBtn);
    }

    dialogEls.previewDialog.showModal();
  }

  function renderEntryCard(entry, kind) {
    const card = makeEl("article", "entry-card");
    const top = makeEl("div", "entry-top");
    const tags = makeEl("div", "entry-tags");
    tags.append(
      makeEl("span", "tag tag-host", entry.hostname),
      makeEl("span", "tag tag-code", `CODE ${entry.short_code || "-"}`),
      makeEl("span", "tag", `HASH ${shortHash(entry.full_hash)}`),
      makeEl("span", "tag tag-single", "single-use")
    );
    top.append(tags);

    const reason = makeEl("div", "entry-reason", entry.reason || "无附加说明");
    const cmd = makeEl("pre", "entry-cmd", entry.command || "");

    const footer = makeEl("div", "entry-footer");
    const meta = makeEl("span", "", `目录：${entry.cwd || entry.scope_path || "-"} · 过期：${formatTime(entry.expires_at)}`);
    const actions = makeEl("div", "entry-actions");

    const previewBtn = makeEl("button", "btn", "完整预览");
    previewBtn.type = "button";
    previewBtn.addEventListener("click", () => openPreview(entry, kind));
    actions.append(previewBtn);

    if (kind === "pending") {
      const approveBtn = makeEl("button", "btn btn-approve", "单次批准");
      approveBtn.type = "button";
      approveBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认单次批准主机 ${entry.hostname} 执行以下原始命令？\n\n${entry.command}`)) return;
        approveBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/approve`, "单次批准", entry.hostname);
        } catch (err) {
          showToast(err.message);
        } finally {
          approveBtn.disabled = false;
        }
      });
      const rejectBtn = makeEl("button", "btn btn-danger", "拒绝");
      rejectBtn.type = "button";
      rejectBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认拒绝主机 ${entry.hostname} 的待审批请求 ${entry.short_code}？`)) return;
        rejectBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/pending/${encodeURIComponent(entry.full_hash)}/reject`, "拒绝请求", entry.hostname);
        } catch (err) {
          showToast(err.message);
        } finally {
          rejectBtn.disabled = false;
        }
      });
      actions.append(approveBtn, rejectBtn);
    } else {
      const revokeBtn = makeEl("button", "btn btn-danger", "撤销");
      revokeBtn.type = "button";
      revokeBtn.addEventListener("click", async () => {
        if (!window.confirm(`确认撤销主机 ${entry.hostname} 上的有效授权 ${entry.short_code}？`)) return;
        revokeBtn.disabled = true;
        try {
          await mutateEntry(entry.baseUrl, `/api/v1/dcg/active/${encodeURIComponent(entry.full_hash)}/revoke`, "撤销授权", entry.hostname);
        } catch (err) {
          showToast(err.message);
        } finally {
          revokeBtn.disabled = false;
        }
      });
      actions.append(revokeBtn);
    }

    footer.append(meta, actions);
    card.append(top, reason, cmd, footer);
    return card;
  }

  const pendingPanel = makeEl("section", "panel");
  const ph1 = makeEl("div", "panel-header");
  ph1.append(makeEl("h2", "", "待审批队列（Pending）"), makeEl("span", "badge", String(pending.length)));
  const plist = makeEl("div", "card-list");
  if (pending.length === 0) {
    plist.append(makeEl("div", "empty-state", "当前没有待审批的 DCG 命令"));
  } else {
    for (const entry of pending) plist.append(renderEntryCard(entry, "pending"));
  }
  pendingPanel.append(ph1, plist);

  const activePanel = makeEl("section", "panel");
  const ph2 = makeEl("div", "panel-header");
  ph2.append(makeEl("h2", "", "有效一次性授权（Active Single-Use）"), makeEl("span", "badge", String(active.length)));
  const alist = makeEl("div", "card-list");
  if (active.length === 0) {
    alist.append(makeEl("div", "empty-state", "当前没有未消耗的有效一次性授权"));
  } else {
    for (const entry of active) alist.append(renderEntryCard(entry, "active"));
  }
  activePanel.append(ph2, alist);

  root.append(pendingPanel, activePanel);
}
