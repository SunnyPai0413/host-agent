// Zero-dependency Canvas charts: line / step / area, bidirectional traffic, sparklines and status
// timelines. All colours come from CSS variables, so charts follow the theme (see redrawCharts)
// and resize with their container. Missing samples break the line — nothing is interpolated.

import { h } from "../core/dom.js";
import { fmtBytes, fmtDateTime, fmtMs, fmtNum, fmtRate, isNum } from "../core/format.js";

const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();

function colors() {
  return {
    series: [1, 2, 3, 4, 5, 6].map((i) => cssVar(`--chart-${i}`)),
    grid: cssVar("--chart-grid"),
    axis: cssVar("--chart-axis"),
    text: cssVar("--text-3"),
    ok: cssVar("--ok"),
    warn: cssVar("--warn"),
    crit: cssVar("--crit"),
    muted: cssVar("--muted"),
    surface: cssVar("--glass-hover"),
  };
}

const FONT = '11px ui-monospace, SFMono-Regular, Menlo, Consolas, monospace';

export function formatUnit(unit, v, precise = false) {
  if (!isNum(v)) return "—";
  switch (unit) {
    case "pct": return `${v.toFixed(precise || v < 10 ? 1 : 0)}%`;
    case "c": return precise ? `${v.toFixed(1)} °C` : `${v.toFixed(0)}°`;
    case "ms": return fmtMs(v);
    case "w": return `${v.toFixed(precise ? 1 : 0)} W`;
    case "bytes": return fmtBytes(v, precise ? 2 : 1);
    case "bytes/s": return fmtRate(v);
    case "dbm": return `${v.toFixed(1)} dBm`;
    case "mhz": return `${v.toFixed(0)} MHz`;
    case "rpm": return `${v.toFixed(0)} rpm`;
    case "hours": return `${fmtNum(v, 0)} h`;
    case "bool": return v >= 1 ? "正常" : "异常";
    case "count": case "iops": case "pps": return fmtNum(v, precise ? 2 : 0);
    default: return fmtNum(v, precise ? 2 : 1);
  }
}

function niceScale(min, max, count = 4) {
  const span = max - min || 1;
  const raw = span / count;
  const mag = 10 ** Math.floor(Math.log10(raw));
  const norm = raw / mag;
  const step = (norm <= 1 ? 1 : norm <= 2 ? 2 : norm <= 5 ? 5 : 10) * mag;
  const lo = Math.floor(min / step + 1e-9) * step;
  const hi = Math.ceil(max / step - 1e-9) * step;
  const ticks = [];
  for (let v = lo; v <= hi + step / 2; v += step) ticks.push(Number(v.toFixed(10)));
  return { lo, hi, ticks };
}

function axisTime(sec, span) {
  const d = new Date(sec * 1000);
  const p = (n) => String(n).padStart(2, "0");
  if (span <= 2 * 86400) return `${p(d.getHours())}:${p(d.getMinutes())}`;
  if (span <= 90 * 86400) return `${p(d.getMonth() + 1)}-${p(d.getDate())} ${p(d.getHours())}h`;
  return `${d.getFullYear()}-${p(d.getMonth() + 1)}-${p(d.getDate())}`;
}

function segmentsOf(timestamps, values, gapSec) {
  const segs = [];
  let cur = [];
  for (let i = 0; i < timestamps.length; i += 1) {
    const ok = isNum(values[i]);
    if (!ok) {
      if (cur.length) segs.push(cur);
      cur = [];
      continue;
    }
    if (cur.length && gapSec && timestamps[i] - timestamps[cur[cur.length - 1]] > gapSec) {
      segs.push(cur);
      cur = [];
    }
    cur.push(i);
  }
  if (cur.length) segs.push(cur);
  return segs;
}

function gapThreshold(timestamps, stepSec) {
  if (stepSec) return stepSec * 2.5;
  const deltas = [];
  for (let i = 1; i < timestamps.length; i += 1) if (timestamps[i] > timestamps[i - 1]) deltas.push(timestamps[i] - timestamps[i - 1]);
  if (!deltas.length) return null;
  deltas.sort((a, b) => a - b);
  return deltas[Math.floor(deltas.length / 2)] * 3;
}

/** Shared canvas lifecycle: sizing, HiDPI, resize, hover and theme redraw. */
function mountCanvas(host, { height, draw, tooltip }) {
  const wrap = h("div", { class: "chart-wrap chart-live" });
  const canvas = document.createElement("canvas");
  const tip = h("div", { class: "chart-tip" });
  wrap.append(canvas, tip);
  host.append(wrap);

  const st = { width: 0, hover: null };

  function render() {
    const width = Math.max(160, Math.floor(wrap.clientWidth) || 320);
    const dpr = window.devicePixelRatio || 1;
    canvas.width = Math.round(width * dpr);
    canvas.height = Math.round(height * dpr);
    canvas.style.height = `${height}px`;
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);
    st.width = width;
    st.geom = draw(ctx, width, height, st.hover, colors());
  }

  canvas.addEventListener("mousemove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const x = ev.clientX - rect.left;
    const y = ev.clientY - rect.top;
    const info = tooltip ? tooltip(st.geom, x, y) : null;
    st.hover = info ? info.hover : null;
    render();
    if (info && info.text) {
      tip.textContent = info.text;
      tip.style.display = "block";
      const maxLeft = Math.max(4, st.width - tip.offsetWidth - 4);
      tip.style.left = `${Math.min(maxLeft, Math.max(4, x + 14))}px`;
    } else {
      tip.style.display = "none";
    }
  });
  canvas.addEventListener("mouseleave", () => {
    st.hover = null;
    tip.style.display = "none";
    render();
  });

  wrap._redraw = render;
  if (typeof ResizeObserver !== "undefined") {
    new ResizeObserver(() => {
      if (Math.floor(wrap.clientWidth) !== st.width) render();
    }).observe(wrap);
  }
  render();
  return wrap;
}

/** Re-render every live chart (called after a theme change). */
export function redrawCharts() {
  document.querySelectorAll(".chart-live").forEach((el) => { if (el._redraw) el._redraw(); });
}

function legendOf(series, palette) {
  const box = h("div", { class: "chart-legend" });
  series.forEach((s, i) => {
    box.append(h("span", null, h("i", { style: { background: s.color || palette[i % palette.length] } }), s.label));
  });
  return box;
}

function chartHead(title, meta) {
  if (!title && !meta) return null;
  return h("div", { class: "chart-head" }, title ? h("span", { class: "chart-title" }, title) : null, meta ? h("span", { class: "chart-meta" }, meta) : null);
}

function dataExtent(series) {
  let min = Infinity;
  let max = -Infinity;
  for (const s of series) {
    for (const arr of [s.values, s.band]) {
      if (!arr) continue;
      for (const v of arr) if (isNum(v)) { if (v < min) min = v; if (v > max) max = v; }
    }
  }
  return Number.isFinite(min) ? { min, max } : null;
}

// ---------------------------------------------------------------------------
// Line / step / area
// ---------------------------------------------------------------------------

/**
 * @param host  container element (content is replaced)
 * @param spec  { title, meta, unit, kind: "line"|"step"|"area", timestamps, stepSec, series: [{label, values, band?, color?}],
 *                height, zeroBase, yMax, empty: {text, kind, gap}, legend }
 */
function noChartData(host) {
  host.replaceChildren();
  host.hidden = true;
  return false;
}

export function lineChart(host, spec) {
  const o = { kind: "line", height: 190, zeroBase: true, legend: true, ...spec };
  o.series = (o.series || []).filter((s) => s && Array.isArray(s.values) && s.values.some(isNum));
  host.replaceChildren();
  host.classList.add("chart");
  const ext = dataExtent(o.series);
  if (!ext || !o.timestamps || !o.timestamps.length) return noChartData(host);
  host.hidden = false;
  const head = chartHead(o.title, o.meta);
  if (head) host.append(head);
  const pal0 = colors().series;
  if (o.legend && (o.series.length > 1 || o.forceLegend)) host.append(legendOf(o.series, pal0));

  const ts = o.timestamps;
  const tMin = ts[0];
  const tMax = ts[ts.length - 1] + (o.kind === "step" && o.stepSec ? o.stepSec : 0);
  const tSpan = Math.max(1, tMax - tMin);
  const gapSec = gapThreshold(ts, o.stepSec);

  let lo = o.zeroBase && ext.min >= 0 ? 0 : ext.min;
  let hi = ext.max;
  if (o.unit === "pct") hi = Math.max(hi * 1.1, 10);
  else hi = hi + (hi - lo) * 0.08;
  if (isNum(o.yMax)) hi = o.yMax;
  if (hi <= lo) hi = lo + 1;
  const scale = niceScale(lo, hi, 4);
  if (o.unit === "pct" && scale.hi > 100) scale.hi = Math.max(100, hi);
  lo = scale.lo;
  hi = scale.hi;

  const fmtY = o.fmt || ((v) => formatUnit(o.unit, v));
  const fmtTip = o.fmt || ((v) => formatUnit(o.unit, v, true));

  mountCanvas(host, {
    height: o.height,
    draw(ctx, w, hgt, hover, c) {
      ctx.font = FONT;
      const labels = scale.ticks.map(fmtY);
      const padL = Math.ceil(Math.max(...labels.map((t) => ctx.measureText(t).width))) + 12;
      const g = { padL, padR: 10, padT: 8, padB: 22 };
      g.plotW = w - g.padL - g.padR;
      g.plotH = hgt - g.padT - g.padB;
      g.xOf = (t) => g.padL + ((t - tMin) / tSpan) * g.plotW;
      g.yOf = (v) => g.padT + g.plotH - ((v - lo) / (hi - lo)) * g.plotH;

      ctx.lineWidth = 1;
      ctx.strokeStyle = c.grid;
      ctx.fillStyle = c.text;
      ctx.textAlign = "right";
      ctx.textBaseline = "middle";
      scale.ticks.forEach((tv, i) => {
        const y = Math.round(g.yOf(tv)) + 0.5;
        ctx.beginPath(); ctx.moveTo(g.padL, y); ctx.lineTo(w - g.padR, y); ctx.stroke();
        ctx.fillText(labels[i], g.padL - 6, y);
      });
      ctx.textAlign = "center";
      ctx.textBaseline = "alphabetic";
      for (let i = 0; i <= 4; i += 1) {
        const t = tMin + (i / 4) * tSpan;
        ctx.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
        ctx.fillText(axisTime(Math.round(t), tSpan), g.xOf(t), hgt - 6);
      }

      o.series.forEach((s, si) => {
        const color = s.color || c.series[si % c.series.length];
        if (s.band) drawPath(ctx, g, ts, s.band, gapSec, "line", color, 0.28, [4, 3], 1);
        drawPath(ctx, g, ts, s.values, gapSec, o.kind, color, 1, null, 1.8, o.kind === "area" || o.fill, o.stepSec);
      });

      if (hover !== null) {
        const x = g.xOf(ts[hover]);
        ctx.strokeStyle = c.axis;
        ctx.beginPath(); ctx.moveTo(x, g.padT); ctx.lineTo(x, g.padT + g.plotH); ctx.stroke();
        o.series.forEach((s, si) => {
          if (!isNum(s.values[hover])) return;
          ctx.fillStyle = s.color || c.series[si % c.series.length];
          ctx.beginPath(); ctx.arc(x, g.yOf(s.values[hover]), 3.2, 0, Math.PI * 2); ctx.fill();
        });
      }
      return g;
    },
    tooltip(g, x) {
      if (!g || x < g.padL || x > g.padL + g.plotW) return null;
      const target = tMin + ((x - g.padL) / g.plotW) * tSpan;
      let best = 0;
      let bestD = Infinity;
      for (let i = 0; i < ts.length; i += 1) {
        const d = Math.abs(ts[i] - target);
        if (d < bestD) { bestD = d; best = i; }
      }
      const rows = [fmtDateTime(ts[best])];
      for (const s of o.series) {
        const v = s.values[best];
        if (!isNum(v)) continue;
        const mx = s.band ? s.band[best] : null;
        rows.push(`${s.label}: ${fmtTip(v)}${isNum(mx) && mx !== v ? `  (max ${fmtTip(mx)})` : ""}`);
      }
      return { hover: best, text: rows.join("\n") };
    },
  });
  return true;
}

function drawPath(ctx, g, ts, values, gapSec, kind, color, alpha, dash, width, fill, stepSec) {
  ctx.save();
  ctx.globalAlpha = alpha;
  ctx.strokeStyle = color;
  ctx.lineWidth = width;
  ctx.lineJoin = "round";
  if (dash) ctx.setLineDash(dash);
  const base = g.padT + g.plotH;
  for (const seg of segmentsOf(ts, values, gapSec)) {
    if (seg.length === 1) {
      const i = seg[0];
      ctx.fillStyle = color;
      ctx.beginPath(); ctx.arc(g.xOf(ts[i]), g.yOf(values[i]), 2, 0, Math.PI * 2); ctx.fill();
      continue;
    }
    ctx.beginPath();
    seg.forEach((i, k) => {
      const x = g.xOf(ts[i]);
      const y = g.yOf(values[i]);
      if (k === 0) ctx.moveTo(x, y);
      else if (kind === "step") { ctx.lineTo(x, g.yOf(values[seg[k - 1]])); ctx.lineTo(x, y); }
      else ctx.lineTo(x, y);
    });
    if (kind === "step" && stepSec) {
      const last = seg[seg.length - 1];
      ctx.lineTo(g.xOf(ts[last] + stepSec), g.yOf(values[last]));
    }
    ctx.stroke();
    if (fill) {
      const first = g.xOf(ts[seg[0]]);
      const lastIdx = seg[seg.length - 1];
      const endX = kind === "step" && stepSec ? g.xOf(ts[lastIdx] + stepSec) : g.xOf(ts[lastIdx]);
      ctx.lineTo(endX, base);
      ctx.lineTo(first, base);
      ctx.closePath();
      ctx.globalAlpha = alpha * 0.14;
      ctx.fillStyle = color;
      ctx.fill();
      ctx.globalAlpha = alpha;
    }
  }
  ctx.restore();
}

// ---------------------------------------------------------------------------
// Bidirectional traffic (rx above the axis, tx mirrored below)
// ---------------------------------------------------------------------------

export function bidirChart(host, spec) {
  const o = { height: 200, unit: "bytes/s", rxLabel: "接收", txLabel: "发送", ...spec };
  host.replaceChildren();
  host.classList.add("chart");
  const ts = o.timestamps || [];
  const rx = o.rx || [];
  const tx = o.tx || [];
  const hasRx = rx.some(isNum);
  const hasTx = tx.some(isNum);
  const ext = hasRx || hasTx ? dataExtent([{ values: hasRx ? rx : [] }, { values: hasTx ? tx : [] }]) : null;
  if (!ext || !ts.length) return noChartData(host);
  host.hidden = false;
  const head = chartHead(o.title, o.meta);
  if (head) host.append(head);
  const pal0 = colors().series;
  const legend = [];
  if (hasRx) legend.push({ label: `↓ ${o.rxLabel}`, color: pal0[0] });
  if (hasTx) legend.push({ label: `↑ ${o.txLabel}`, color: pal0[1] });
  host.append(legendOf(legend, pal0));

  const tMin = ts[0];
  const tSpan = Math.max(1, ts[ts.length - 1] - tMin);
  const gapSec = gapThreshold(ts, o.stepSec);
  const m = Math.max(ext.max, 1);
  const scale = niceScale(0, m * 1.08, 2);
  const peak = scale.hi;

  mountCanvas(host, {
    height: o.height,
    draw(ctx, w, hgt, hover, c) {
      ctx.font = FONT;
      const label = formatUnit(o.unit, peak);
      const padL = Math.ceil(ctx.measureText(label).width) + 12;
      const g = { padL, padR: 10, padT: 8, padB: 22 };
      g.plotW = w - g.padL - g.padR;
      g.plotH = hgt - g.padT - g.padB;
      g.mid = g.padT + g.plotH / 2;
      g.xOf = (t) => g.padL + ((t - tMin) / tSpan) * g.plotW;
      g.yUp = (v) => g.mid - (v / peak) * (g.plotH / 2);
      g.yDown = (v) => g.mid + (v / peak) * (g.plotH / 2);

      ctx.lineWidth = 1;
      ctx.strokeStyle = c.grid;
      ctx.fillStyle = c.text;
      ctx.textBaseline = "middle";
      ctx.textAlign = "right";
      for (const [v, y] of [[peak, g.padT], [0, g.mid], [peak, g.padT + g.plotH]]) {
        ctx.beginPath(); ctx.moveTo(g.padL, Math.round(y) + 0.5); ctx.lineTo(w - g.padR, Math.round(y) + 0.5); ctx.stroke();
        ctx.fillText(v === 0 ? "0" : formatUnit(o.unit, v), g.padL - 6, y);
      }
      ctx.textBaseline = "alphabetic";
      for (let i = 0; i <= 4; i += 1) {
        const t = tMin + (i / 4) * tSpan;
        ctx.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
        ctx.fillText(axisTime(Math.round(t), tSpan), g.xOf(t), hgt - 6);
      }
      const area = (vals, yOf, color) => {
        for (const seg of segmentsOf(ts, vals, gapSec)) {
          ctx.beginPath();
          seg.forEach((i, k) => { const x = g.xOf(ts[i]); const y = yOf(vals[i]); if (k === 0) ctx.moveTo(x, y); else ctx.lineTo(x, y); });
          ctx.strokeStyle = color; ctx.lineWidth = 1.6; ctx.stroke();
          ctx.lineTo(g.xOf(ts[seg[seg.length - 1]]), g.mid);
          ctx.lineTo(g.xOf(ts[seg[0]]), g.mid);
          ctx.closePath();
          ctx.globalAlpha = 0.16; ctx.fillStyle = color; ctx.fill(); ctx.globalAlpha = 1;
        }
      };
      area(rx, g.yUp, c.series[0]);
      area(tx, g.yDown, c.series[1]);
      if (hover !== null) {
        const x = g.xOf(ts[hover]);
        ctx.strokeStyle = c.axis; ctx.lineWidth = 1;
        ctx.beginPath(); ctx.moveTo(x, g.padT); ctx.lineTo(x, g.padT + g.plotH); ctx.stroke();
      }
      return g;
    },
    tooltip(g, x) {
      if (!g || x < g.padL || x > g.padL + g.plotW) return null;
      const target = tMin + ((x - g.padL) / g.plotW) * tSpan;
      let best = 0;
      let bestD = Infinity;
      ts.forEach((t, i) => { const d = Math.abs(t - target); if (d < bestD) { bestD = d; best = i; } });
      const rows = [fmtDateTime(ts[best])];
      if (isNum(rx[best])) rows.push(`↓ ${o.rxLabel}: ${formatUnit(o.unit, rx[best], true)}`);
      if (isNum(tx[best])) rows.push(`↑ ${o.txLabel}: ${formatUnit(o.unit, tx[best], true)}`);
      return { hover: best, text: rows.join("\n") };
    },
  });
  return true;
}

// ---------------------------------------------------------------------------
// Sparkline
// ---------------------------------------------------------------------------

/** Compact trend for cards. spec: { timestamps, stepSec, series: [{values, color?}], height, unit, emptyText } */
export function sparkline(host, spec) {
  const o = { height: 34, ...spec };
  o.series = (o.series || []).filter((s) => s && Array.isArray(s.values) && s.values.some(isNum));
  host.replaceChildren();
  if (!o.series.length) return noChartData(host);
  const ext = dataExtent(o.series);
  if (!ext || !o.timestamps || o.timestamps.length < 2) return noChartData(host);
  host.hidden = false;
  const ts = o.timestamps;
  const tMin = ts[0];
  const tSpan = Math.max(1, ts[ts.length - 1] - tMin);
  const gapSec = gapThreshold(ts, o.stepSec);
  const hi = Math.max(ext.max, o.minMax || 1) * 1.08;
  const lo = 0;
  const wrap = mountCanvas(host, {
    height: o.height,
    draw(ctx, w, hgt, _hover, c) {
      const g = { padL: 2, padR: 2, padT: 3, padB: 3 };
      g.plotW = w - 4; g.plotH = hgt - 6;
      g.xOf = (t) => g.padL + ((t - tMin) / tSpan) * g.plotW;
      g.yOf = (v) => g.padT + g.plotH - ((v - lo) / (hi - lo)) * g.plotH;
      o.series.forEach((s, si) => {
        drawPath(ctx, g, ts, s.values, gapSec, "line", s.color || c.series[si % c.series.length], 1, null, 1.5, si === 0 && o.fill !== false);
      });
      return g;
    },
  });
  wrap.classList.add("spark");
  return wrap;
}

// ---------------------------------------------------------------------------
// Status timeline
// ---------------------------------------------------------------------------

export const TIMELINE_LEGEND = [
  { state: "ok", label: "有数据 / 正常" },
  { state: "bad", label: "异常" },
  { state: "warn", label: "关注" },
  { state: "gap", label: "无数据（采集间断，不等同离线）" },
];

/** Turn bucketed states into contiguous cells, filling holes with explicit `gap` cells. */
export function bucketCells(timestamps, states, stepSec, t0, t1) {
  const cells = [];
  const push = (a, b, state) => {
    if (b <= a) return;
    const last = cells[cells.length - 1];
    if (last && last.state === state && last.t1 === a) last.t1 = b;
    else cells.push({ t0: a, t1: b, state });
  };
  let step = stepSec;
  if (!step) {
    const d = [];
    for (let i = 1; i < timestamps.length; i += 1) if (timestamps[i] > timestamps[i - 1]) d.push(timestamps[i] - timestamps[i - 1]);
    d.sort((a, b) => a - b);
    step = d.length ? d[Math.floor(d.length / 2)] : null;
  }
  if (!step) return [{ t0, t1, state: "gap" }];
  let cursor = t0;
  for (let i = 0; i < timestamps.length; i += 1) {
    const a = Math.max(t0, timestamps[i]);
    const b = Math.min(t1, timestamps[i] + step);
    if (b <= a) continue;
    if (a > cursor) push(cursor, a, "gap");
    push(a, b, states[i] || "gap");
    cursor = Math.max(cursor, b);
  }
  if (cursor < t1) push(cursor, t1, "gap");
  return cells;
}

/** spec: { rows: [{label, cells: [{t0, t1, state, title?}]}], t0, t1, empty } */
export function timelineChart(host, spec) {
  const o = { rowHeight: 18, rowGap: 8, ...spec };
  o.rows = (o.rows || []).filter((row) => Array.isArray(row.cells) && row.cells.some((cell) => cell.state && cell.state !== "gap"));
  host.replaceChildren();
  host.classList.add("chart");
  if (!o.rows.length) return noChartData(host);
  host.hidden = false;
  const head = chartHead(o.title, o.meta);
  if (head) host.append(head);
  host.append(h("div", { class: "chart-legend" }, ...(o.legend || TIMELINE_LEGEND).map((l) => h("span", null, h("i", { class: `tl-${l.state}` }), l.label))));
  const span = Math.max(1, o.t1 - o.t0);
  const height = o.rows.length * (o.rowHeight + o.rowGap) + 22;
  const stateText = { ok: "正常 / 有数据", bad: "异常", warn: "关注", gap: "无数据" };

  mountCanvas(host, {
    height,
    draw(ctx, w, hgt, hover, c) {
      ctx.font = FONT;
      const labelW = Math.min(180, Math.ceil(Math.max(...o.rows.map((r) => ctx.measureText(r.label).width))) + 14);
      const g = { labelW, plotX: labelW, plotW: w - labelW - 6 };
      g.xOf = (t) => g.plotX + ((t - o.t0) / span) * g.plotW;
      const fill = { ok: c.ok, bad: c.crit, warn: c.warn };
      ctx.textBaseline = "middle";
      o.rows.forEach((row, ri) => {
        const y = ri * (o.rowHeight + o.rowGap) + 2;
        ctx.fillStyle = c.text; ctx.textAlign = "right";
        ctx.fillText(row.label, labelW - 8, y + o.rowHeight / 2, labelW - 12);
        ctx.fillStyle = c.surface;
        ctx.fillRect(g.plotX, y, g.plotW, o.rowHeight);
        for (const cell of row.cells) {
          if (cell.state === "gap") continue;
          const x0 = g.xOf(cell.t0);
          const x1 = g.xOf(cell.t1);
          ctx.globalAlpha = cell.state === "ok" ? 0.55 : 0.95;
          ctx.fillStyle = fill[cell.state] || c.muted;
          ctx.fillRect(x0, y, Math.max(1, x1 - x0), o.rowHeight);
          ctx.globalAlpha = 1;
        }
        if (hover && hover.row === ri) {
          ctx.strokeStyle = c.axis; ctx.lineWidth = 1;
          ctx.strokeRect(g.xOf(hover.cell.t0) + 0.5, y + 0.5, Math.max(1, g.xOf(hover.cell.t1) - g.xOf(hover.cell.t0)), o.rowHeight - 1);
        }
      });
      ctx.fillStyle = c.text; ctx.textBaseline = "alphabetic";
      for (let i = 0; i <= 4; i += 1) {
        const t = o.t0 + (i / 4) * span;
        ctx.textAlign = i === 0 ? "left" : i === 4 ? "right" : "center";
        ctx.fillText(axisTime(Math.round(t), span), g.xOf(t), hgt - 4);
      }
      return g;
    },
    tooltip(g, x, y) {
      if (!g) return null;
      const ri = Math.floor((y - 2) / (o.rowHeight + o.rowGap));
      const row = o.rows[ri];
      if (!row || x < g.plotX || x > g.plotX + g.plotW) return null;
      const t = o.t0 + ((x - g.plotX) / g.plotW) * span;
      const cell = row.cells.find((cl) => t >= cl.t0 && t < cl.t1);
      if (!cell) return null;
      return {
        hover: { row: ri, cell },
        text: `${row.label}\n${stateText[cell.state] || cell.state}${cell.title ? `\n${cell.title}` : ""}\n${fmtDateTime(cell.t0)} → ${fmtDateTime(cell.t1)}`,
      };
    },
  });
  return true;
}
