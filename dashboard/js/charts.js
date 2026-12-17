// 零依赖原生 Canvas 2D 列式时序图表组件：支持多序列、缺失值断线与鼠标悬浮 Tooltip。

const PALETTE = ["#4c9aff", "#3fb950", "#d29922", "#f85149", "#bc8cff", "#39c5cf", "#f0883e"];

function fmtVal(v, unit) {
  if (v === null || v === undefined || Number.isNaN(v)) return "-";
  if (unit === "pct") return `${v.toFixed(1)}%`;
  if (unit === "c") return `${v.toFixed(1)} °C`;
  if (unit === "ms") return `${v.toFixed(2)} ms`;
  if (unit === "w") return `${v.toFixed(1)} W`;
  if (unit === "bytes" || unit === "bytes/s") {
    const units = ["B", "KiB", "MiB", "GiB", "TiB"];
    let x = v;
    let i = 0;
    while (Math.abs(x) >= 1024 && i < units.length - 1) {
      x /= 1024;
      i += 1;
    }
    return `${x.toFixed(1)} ${units[i]}${unit === "bytes/s" ? "/s" : ""}`;
  }
  return v >= 100 ? v.toFixed(0) : v.toFixed(2);
}

function fmtTs(sec, spanSec) {
  const d = new Date(sec * 1000);
  if (spanSec > 86400 * 2) {
    return `${String(d.getMonth() + 1).padStart(2, "0")}-${String(d.getDate()).padStart(2, "0")} ${String(d.getHours()).padStart(2, "0")}:00`;
  }
  return `${String(d.getHours()).padStart(2, "0")}:${String(d.getMinutes()).padStart(2, "0")}`;
}

export function renderColumnarChart(container, payload, { title = "", preferredAgg = "avg" } = {}) {
  container.replaceChildren();
  const timestamps = (payload && payload.timestamps) || [];
  const seriesMap = (payload && payload.series) || {};
  const keys = Object.keys(seriesMap);

  const header = document.createElement("div");
  header.className = "chart-header";
  const h = document.createElement("strong");
  h.textContent = title || keys.join(", ") || "无数据";
  const resTag = document.createElement("span");
  resTag.className = "tag";
  resTag.textContent = payload && payload.resolution ? `精度: ${payload.resolution}` : "";
  header.append(h, resTag);
  container.append(header);

  if (timestamps.length === 0 || keys.length === 0) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "该时间范围内暂无有效观测数据（缺失数据不补零）";
    container.append(empty);
    return;
  }

  const lines = keys.map((key, idx) => {
    const s = seriesMap[key];
    const col = s[preferredAgg] || s.val || s.avg || s.max || s.sum || s.min || [];
    const maxCol = (preferredAgg === "avg" && s.max) ? s.max : null;
    return {
      key,
      label: key,
      unit: s.unit || "",
      values: col,
      maxValues: maxCol,
      color: PALETTE[idx % PALETTE.length],
    };
  });

  let minV = Infinity;
  let maxV = -Infinity;
  for (const line of lines) {
    for (const arr of [line.values, line.maxValues]) {
      if (!arr) continue;
      for (const v of arr) {
        if (typeof v === "number" && Number.isFinite(v)) {
          if (v < minV) minV = v;
          if (v > maxV) maxV = v;
        }
      }
    }
  }
  if (!Number.isFinite(minV)) {
    const empty = document.createElement("div");
    empty.className = "empty-state";
    empty.textContent = "所选序列均为不可用/缺失值";
    container.append(empty);
    return;
  }
  if (minV === maxV) {
    minV = Math.max(0, minV - 1);
    maxV = maxV + 1;
  } else {
    const pad = (maxV - minV) * 0.08;
    minV = Math.max(minV >= 0 ? 0 : -Infinity, minV - pad);
    maxV = maxV + pad;
  }

  const wrap = document.createElement("div");
  wrap.className = "chart-canvas-wrap";
  const canvas = document.createElement("canvas");
  canvas.className = "chart-canvas";
  const tooltip = document.createElement("div");
  tooltip.className = "chart-tooltip";
  wrap.append(canvas, tooltip);
  container.append(wrap);

  const legend = document.createElement("div");
  legend.className = "chart-legend";
  for (const l of lines) {
    const item = document.createElement("span");
    item.className = "legend-item";
    const dot = document.createElement("span");
    dot.className = "legend-dot";
    dot.style.background = l.color;
    item.append(dot, document.createTextNode(l.label));
    legend.append(item);
  }
  container.append(legend);

  const dpr = window.devicePixelRatio || 1;
  const width = Math.max(320, container.clientWidth - 20 || 560);
  const height = 220;
  canvas.width = width * dpr;
  canvas.height = height * dpr;
  canvas.style.width = `${width}px`;
  canvas.style.height = `${height}px`;

  const padL = 62;
  const padR = 14;
  const padT = 14;
  const padB = 26;
  const plotW = width - padL - padR;
  const plotH = height - padT - padB;
  const tMin = timestamps[0];
  const tMax = timestamps[timestamps.length - 1];
  const tSpan = Math.max(1, tMax - tMin);
  const unit = lines[0].unit;

  const xOf = (t) => padL + ((t - tMin) / tSpan) * plotW;
  const yOf = (v) => padT + plotH - ((v - minV) / (maxV - minV)) * plotH;

  function draw(hoverIdx = -1) {
    const ctx = canvas.getContext("2d");
    ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
    ctx.clearRect(0, 0, width, height);

    // 网格与 Y 轴刻度
    ctx.strokeStyle = "#263345";
    ctx.lineWidth = 1;
    ctx.fillStyle = "#93a4ba";
    ctx.font = "11px ui-monospace, SFMono-Regular, monospace";
    ctx.textAlign = "right";
    for (let i = 0; i <= 4; i++) {
      const frac = i / 4;
      const val = maxV - frac * (maxV - minV);
      const y = padT + frac * plotH;
      ctx.beginPath();
      ctx.moveTo(padL, y);
      ctx.lineTo(width - padR, y);
      ctx.stroke();
      ctx.fillText(fmtVal(val, unit), padL - 6, y + 4);
    }

    // X 轴时间刻度
    ctx.textAlign = "center";
    const ticks = 4;
    for (let i = 0; i <= ticks; i++) {
      const ts = Math.round(tMin + (i / ticks) * tSpan);
      ctx.fillText(fmtTs(ts, tSpan), xOf(ts), height - 8);
    }

    // 折线（遇到 null/NaN 自动断线，绝不连线或补零）
    for (const line of lines) {
      if (line.maxValues) {
        ctx.save();
        ctx.strokeStyle = line.color;
        ctx.globalAlpha = 0.35;
        ctx.setLineDash([4, 3]);
        ctx.lineWidth = 1.2;
        ctx.beginPath();
        let pen = false;
        for (let i = 0; i < timestamps.length; i++) {
          const v = line.maxValues[i];
          if (typeof v === "number" && Number.isFinite(v)) {
            const x = xOf(timestamps[i]);
            const y = yOf(v);
            if (!pen) { ctx.moveTo(x, y); pen = true; } else { ctx.lineTo(x, y); }
          } else {
            pen = false;
          }
        }
        ctx.stroke();
        ctx.restore();
      }

      ctx.strokeStyle = line.color;
      ctx.lineWidth = 1.8;
      ctx.beginPath();
      let pen = false;
      for (let i = 0; i < timestamps.length; i++) {
        const v = line.values[i];
        if (typeof v === "number" && Number.isFinite(v)) {
          const x = xOf(timestamps[i]);
          const y = yOf(v);
          if (!pen) { ctx.moveTo(x, y); pen = true; } else { ctx.lineTo(x, y); }
        } else {
          pen = false;
        }
      }
      ctx.stroke();
    }

    if (hoverIdx >= 0 && hoverIdx < timestamps.length) {
      const hx = xOf(timestamps[hoverIdx]);
      ctx.strokeStyle = "#93a4ba";
      ctx.lineWidth = 1;
      ctx.beginPath();
      ctx.moveTo(hx, padT);
      ctx.lineTo(hx, padT + plotH);
      ctx.stroke();
    }
  }

  draw();

  canvas.addEventListener("mousemove", (ev) => {
    const rect = canvas.getBoundingClientRect();
    const mx = ev.clientX - rect.left;
    if (mx < padL || mx > width - padR) {
      tooltip.style.display = "none";
      draw(-1);
      return;
    }
    const ratio = (mx - padL) / plotW;
    const targetTs = tMin + ratio * tSpan;
    let best = 0;
    let bestDist = Infinity;
    for (let i = 0; i < timestamps.length; i++) {
      const d = Math.abs(timestamps[i] - targetTs);
      if (d < bestDist) {
        bestDist = d;
        best = i;
      }
    }
    draw(best);
    const dt = new Date(timestamps[best] * 1000).toLocaleString("zh-CN", { hour12: false });
    const rows = [dt];
    for (const l of lines) {
      const v = l.values[best];
      const mxv = l.maxValues ? l.maxValues[best] : null;
      rows.push(`${l.label}: ${fmtVal(v, l.unit)}${mxv !== null && mxv !== undefined ? ` (max ${fmtVal(mxv, l.unit)})` : ""}`);
    }
    tooltip.textContent = rows.join("\n");
    tooltip.style.display = "block";
    tooltip.style.left = `${Math.min(width - 210, Math.max(8, mx + 12))}px`;
    tooltip.style.top = "10px";
  });

  canvas.addEventListener("mouseleave", () => {
    tooltip.style.display = "none";
    draw(-1);
  });
}
