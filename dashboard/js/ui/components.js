// Shared presentational building blocks.

import { h } from "../core/dom.js";
import { compact, isRenderable } from "../core/visibility.js";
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
// Empty states (reserved for meaningful page-level states: no matching search, no nodes)
// ---------------------------------------------------------------------------

export function emptyBlock(text) {
  return h("div", { class: "empty" }, text);
}

// ---------------------------------------------------------------------------
// Atoms
// ---------------------------------------------------------------------------

export function pill(level, text, iconName) {
  if (!isRenderable(text)) return null;
  return h("span", { class: `pill ${level || ""}` }, iconName ? icon(iconName) : null, text);
}

export function dot(level) {
  return h("span", { class: `dot ${level || ""}` });
}

export function chip(text, title) {
  if (!isRenderable(text)) return null;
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

/** Label/value tile. Tiles without a real value are omitted entirely. */
export function tile({ label, value, unit, sub, level, wide, iconName, stale }) {
  if (!isRenderable(value)) return null;
  const valueEl = h("div", { class: "tile-value" }, value);
  if (unit) valueEl.append(h("small", null, unit));
  const el = h(
    "div",
    { class: `tile ${level === "warn" || level === "crit" ? level : ""} ${wide ? "wide" : ""}` },
    h("div", { class: "tile-label" }, iconName ? icon(iconName) : null, label),
    valueEl,
  );
  if (stale) el.append(h("div", { class: "tile-sub na-note stale" }, `数据过期 · ${stale}`));
  if (isRenderable(sub)) el.append(h("div", { class: "tile-sub" }, sub));
  return el;
}

export function tiles(...items) {
  const children = compact(items);
  if (!children.length) return null;
  return h("div", { class: "tiles" }, children);
}

export function panel(title, { iconName, actions, sub, className = "" } = {}, ...children) {
  const content = compact(children);
  if (!content.length) return null;
  const head = h(
    "div",
    { class: "panel-head" },
    h("h3", null, iconName ? icon(iconName) : null, title),
    isRenderable(sub) ? h("span", { class: "panel-sub" }, sub) : null,
    actions ? h("div", { class: "spacer" }, actions) : null,
  );
  return h("section", { class: `panel glass ${className}` }, head, ...content);
}

export function kv(pairs) {
  const items = (pairs || []).filter(([, value]) => isRenderable(value));
  if (!items.length) return null;
  const dl = h("dl", { class: "kv" });
  for (const [k, v] of items) dl.append(h("dt", null, k), h("dd", null, v));
  return dl;
}

export function statCard({ iconName, label, value, sub, level }) {
  if (!isRenderable(value)) return null;
  return h(
    "article",
    { class: `stat glass ${level === "warn" || level === "crit" ? `stat-${level}` : ""}` },
    h("div", { class: "stat-head" }, h("span", { class: "stat-icon" }, icon(iconName)), h("span", { class: "stat-label" }, label)),
    h("div", { class: "stat-value" }, value),
    isRenderable(sub) ? h("div", { class: "stat-sub" }, sub) : null,
  );
}

/**
 * Dynamic table: columns and rows that contain no renderable value are dropped,
 * so tables never render placeholder dashes or permanently empty columns.
 * columns: [{ label, className?, value(row) => Node|string|number|null }]
 */
export function dataTable(columns, rows, { rowClass, empty = null } = {}) {
  const list = Array.isArray(rows) ? rows : [];
  if (!list.length || !columns || !columns.length) return empty;
  const activeColumns = columns.filter((col) => list.some((row) => isRenderable(col.value(row))));
  if (!activeColumns.length) return empty;
  const bodyRows = [];
  for (const row of list) {
    const values = activeColumns.map((col) => col.value(row));
    if (!values.some(isRenderable)) continue;
    const cells = activeColumns.map((col, index) => h(
      "td",
      { class: col.className || null },
      isRenderable(values[index]) ? values[index] : null,
    ));
    bodyRows.push(h("tr", { class: rowClass ? rowClass(row) : null }, ...cells));
  }
  if (!bodyRows.length) return empty;
  return h("div", { class: "table-wrap glass-inset" },
    h("table", { class: "table" },
      h("thead", null, h("tr", null, ...activeColumns.map((col) => h("th", { class: col.className || null }, col.label)))),
      h("tbody", null, ...bodyRows),
    ));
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
