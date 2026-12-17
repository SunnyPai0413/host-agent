// Shared presentational building blocks.

import { h } from "../core/dom.js";
import { GAPS, MISSING_KINDS } from "../core/gaps.js";
import { NA } from "../core/format.js";
import { iconSvg } from "./icons.js";

export function icon(name, size) {
  const el = document.createElement("span");
  el.className = "icon";
  el.innerHTML = iconSvg(name, size); // static, bundled SVG only
  return el;
}

export const ROLE_LABEL = { gateway: "Gateway", storage: "Storage", compute: "Compute", proxy: "Proxy", desktop: "Desktop", iot: "IoT" };
export const ROLE_ICON = { gateway: "globe", storage: "database", compute: "cpu", proxy: "arrow-left-right", desktop: "monitor", iot: "printer" };

export const LEVEL_LABEL = { ok: "正常", warn: "需关注", crit: "异常", info: "提示", pending: "等待中" };

// ---------------------------------------------------------------------------
// Missing values
// ---------------------------------------------------------------------------

/**
 * Placeholder for a value that is not available.
 * @param {{kind?: string, gap?: string, note?: boolean|string}} opts  kind ∈ MISSING_KINDS; gap = id in GAPS.
 */
export function missing({ kind = "unavailable", gap = null, note = true } = {}) {
  const info = gap ? GAPS[gap] : null;
  const kindText = MISSING_KINDS[kind] || MISSING_KINDS.unavailable;
  const title = info
    ? `${kindText}：${info.label}\n所需字段：${info.fields}\n现有来源：${info.source}`
    : kindText;
  const wrap = h("span", { class: "na-wrap", title });
  wrap.append(h("span", { class: "na" }, NA));
  if (note) wrap.append(h("span", { class: `na-note ${kind}` }, typeof note === "string" ? note : kindText));
  return wrap;
}

/** Format a value, or fall back to a typed missing placeholder when it is null/undefined/NaN. */
export function orMissing(value, format, miss) {
  if (value === null || value === undefined || (typeof value === "number" && !Number.isFinite(value))) {
    return missing(miss);
  }
  return format ? format(value) : value;
}

export function emptyBlock(text, miss) {
  const box = h("div", { class: "empty" }, text);
  if (miss) box.append(missing({ ...miss, note: miss.note ?? true }));
  return box;
}

// ---------------------------------------------------------------------------
// Atoms
// ---------------------------------------------------------------------------

export function pill(level, text, iconName) {
  return h("span", { class: `pill ${level || ""}` }, iconName ? icon(iconName) : null, text);
}

export function dot(level) {
  return h("span", { class: `dot ${level || ""}` });
}

export function chip(text, title) {
  return h("span", { class: "chip", title }, text);
}

export function roleChip(role) {
  return h("span", { class: "chip" }, icon(ROLE_ICON[role] || "server", 12), " ", ROLE_LABEL[role] || role);
}

export function progress(pct, level) {
  const w = Number.isFinite(pct) ? Math.max(0, Math.min(100, pct)) : 0;
  return h("div", { class: `progress ${level || ""}` }, h("span", { style: { width: `${w}%` } }));
}

export function segmented(options, value, onChange, { label } = {}) {
  const root = h("div", { class: "segmented", role: "group", "aria-label": label });
  for (const opt of options) {
    const btn = h(
      "button",
      { type: "button", class: opt.value === value ? "active" : "", title: opt.title, "aria-pressed": opt.value === value ? "true" : "false" },
      opt.icon ? icon(opt.icon) : null,
      opt.label ? opt.label : null,
    );
    btn.addEventListener("click", () => onChange(opt.value));
    root.append(btn);
  }
  return root;
}

// ---------------------------------------------------------------------------
// Composite blocks
// ---------------------------------------------------------------------------

/** Label/value tile. `value === null` renders the missing placeholder described by `miss`. */
export function tile({ label, value, unit, sub, level, miss, wide, iconName, stale }) {
  const isMissing = value === null || value === undefined;
  const valueEl = h("div", { class: "tile-value" });
  if (isMissing) valueEl.append(missing(miss || { kind: "unavailable" }));
  else {
    valueEl.append(value);
    if (unit) valueEl.append(h("small", null, unit));
  }
  const el = h(
    "div",
    { class: `tile ${level === "warn" || level === "crit" ? level : ""} ${isMissing ? "is-missing" : ""} ${wide ? "wide" : ""}` },
    h("div", { class: "tile-label" }, iconName ? icon(iconName) : null, label),
    valueEl,
  );
  if (stale) el.append(h("div", { class: "tile-sub na-note stale" }, `数据过期 · ${stale}`));
  if (sub) el.append(h("div", { class: "tile-sub" }, sub));
  return el;
}

export function tiles(...items) {
  return h("div", { class: "tiles" }, items.filter(Boolean));
}

export function panel(title, { iconName, actions, sub, className = "" } = {}, ...children) {
  const head = h(
    "div",
    { class: "panel-head" },
    h("h3", null, iconName ? icon(iconName) : null, title),
    sub ? h("span", { class: "panel-sub" }, sub) : null,
    actions ? h("div", { class: "spacer" }, actions) : null,
  );
  return h("section", { class: `panel glass ${className}` }, head, ...children);
}

export function kv(pairs) {
  const dl = h("dl", { class: "kv" });
  for (const [k, v] of pairs) dl.append(h("dt", null, k), h("dd", null, v === null || v === undefined ? missing({ note: false }) : v));
  return dl;
}

export function statCard({ iconName, label, value, sub, level }) {
  return h(
    "article",
    { class: `stat glass ${level === "warn" || level === "crit" ? `stat-${level}` : ""}` },
    h("div", { class: "stat-head" }, h("span", { class: "stat-icon" }, icon(iconName)), h("span", { class: "stat-label" }, label)),
    h("div", { class: "stat-value" }, value),
    h("div", { class: "stat-sub" }, sub),
  );
}

// ---------------------------------------------------------------------------
// Toast
// ---------------------------------------------------------------------------

let toastEl = null;
let toastTimer = null;

export function toast(message) {
  if (!toastEl) {
    toastEl = h("div", { class: "toast", role: "status", "aria-live": "polite" });
    document.body.append(toastEl);
  }
  toastEl.textContent = message;
  toastEl.classList.add("visible");
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => toastEl.classList.remove("visible"), 4200);
}
