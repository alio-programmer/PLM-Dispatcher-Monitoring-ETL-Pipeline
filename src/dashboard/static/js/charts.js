/* Crisp offline SVG chart engine — Nordic Meteorological Atlas */
(function () {
  "use strict";

  const SVG_NS = "http://www.w3.org/2000/svg";

  function el(tag, attrs = {}, text = null) {
    const node = document.createElementNS(SVG_NS, tag);
    for (const [key, value] of Object.entries(attrs)) {
      if (value !== null && value !== undefined) {
        node.setAttribute(key, String(value));
      }
    }
    if (text !== null) node.textContent = text;
    return node;
  }

  function cssVar(name, fallback) {
    const value = getComputedStyle(document.documentElement).getPropertyValue(name).trim();
    return value || fallback;
  }

  function shortDate(iso) {
    if (!iso || iso.length < 10) return iso || "";
    const parts = iso.slice(0, 10).split("-");
    const months = ["Jan", "Feb", "Mar", "Apr", "May", "Jun", "Jul", "Aug", "Sep", "Oct", "Nov", "Dec"];
    const m = parseInt(parts[1], 10) - 1;
    const d = parseInt(parts[2], 10);
    return `${months[m] || parts[1]} ${d}`;
  }

  function fmtNum(v) {
    return Number(v || 0).toLocaleString("en-US");
  }

  function niceMax(val) {
    if (!val || val <= 0) return 10;
    const exp = Math.floor(Math.log10(val));
    const base = Math.pow(10, exp);
    const frac = val / base;
    let nice;
    if (frac <= 1) nice = 1;
    else if (frac <= 2) nice = 2;
    else if (frac <= 5) nice = 5;
    else nice = 10;
    return nice * base;
  }

  // Shared floating tooltip
  let tooltipEl = null;
  function getTooltip() {
    if (!tooltipEl) {
      tooltipEl = document.createElement("div");
      tooltipEl.className = "chart-tooltip";
      tooltipEl.hidden = true;
      tooltipEl.setAttribute("role", "tooltip");
      document.body.appendChild(tooltipEl);
    }
    return tooltipEl;
  }

  function showTooltip(event, title, lines) {
    const tip = getTooltip();
    tip.textContent = "";
    const heading = document.createElement("strong");
    heading.textContent = title;
    tip.appendChild(heading);
    for (const line of lines) {
      const div = document.createElement("div");
      div.textContent = line;
      tip.appendChild(div);
    }
    tip.hidden = false;
    const rect = tip.getBoundingClientRect();
    let x = (event.clientX || 0) + 14;
    let y = (event.clientY || 0) - 12;
    if (!event.clientX && event.target) {
      const tRect = event.target.getBoundingClientRect();
      x = tRect.left + tRect.width / 2;
      y = tRect.top - rect.height - 8;
    }
    if (x + rect.width > window.innerWidth - 12) x = window.innerWidth - rect.width - 12;
    if (y + rect.height > window.innerHeight - 12) y = window.innerHeight - rect.height - 12;
    if (y < 12) y = 12;
    if (x < 12) x = 12;
    tip.style.left = `${x}px`;
    tip.style.top = `${y}px`;
  }

  function hideTooltip() {
    if (tooltipEl) tooltipEl.hidden = true;
  }

  function bindInteractive(target, title, lines) {
    target.style.cursor = "pointer";
    target.setAttribute("tabindex", "0");
    target.setAttribute("aria-label", `${title}: ${lines.join(", ")}`);
    target.addEventListener("pointerenter", (e) => showTooltip(e, title, lines));
    target.addEventListener("pointermove", (e) => showTooltip(e, title, lines));
    target.addEventListener("pointerleave", hideTooltip);
    target.addEventListener("focus", (e) => showTooltip(e, title, lines));
    target.addEventListener("blur", hideTooltip);
  }

  function addHatchDefs(svg, prefix, colors) {
    const defs = el("defs");

    // Diagonal hatch for TRANSLATING (distinguishable without color)
    const patTrans = el("pattern", {
      id: `${prefix}-translating`,
      width: 6,
      height: 6,
      patternUnits: "userSpaceOnUse",
      patternTransform: "rotate(45)",
    });
    patTrans.appendChild(el("rect", { width: 6, height: 6, fill: colors.translating }));
    patTrans.appendChild(el("line", { x1: 0, y1: 0, x2: 0, y2: 6, stroke: "rgba(255,255,255,0.42)", "stroke-width": 2 }));
    defs.appendChild(patTrans);

    // Dot stipple for INITIAL
    const patInit = el("pattern", {
      id: `${prefix}-initial`,
      width: 6,
      height: 6,
      patternUnits: "userSpaceOnUse",
    });
    patInit.appendChild(el("rect", { width: 6, height: 6, fill: colors.initial }));
    patInit.appendChild(el("circle", { cx: 3, cy: 3, r: 1, fill: "rgba(255,255,255,0.55)" }));
    defs.appendChild(patInit);

    // Vertical stripe for TERMINAL
    const patTerm = el("pattern", {
      id: `${prefix}-terminal`,
      width: 5,
      height: 5,
      patternUnits: "userSpaceOnUse",
    });
    patTerm.appendChild(el("rect", { width: 5, height: 5, fill: colors.terminal }));
    patTerm.appendChild(el("line", { x1: 1, y1: 0, x2: 1, y2: 5, stroke: "rgba(255,255,255,0.38)", "stroke-width": 1.3 }));
    defs.appendChild(patTerm);

    svg.appendChild(defs);
  }

  function themeColors() {
    return {
      text: cssVar("--text", "#0f2433"),
      muted: cssVar("--text-muted", "#435c6e"),
      grid: cssVar("--chart-grid", "#e1eaf1"),
      axis: cssVar("--chart-axis", "#b8cad8"),
      surface: cssVar("--surface", "#ffffff"),
      total: cssVar("--series-total", "#102a3a"),
      completed: cssVar("--series-completed", "#0e6f7a"),
      translating: cssVar("--series-translating", "#2e6fa8"),
      initial: cssVar("--series-initial", "#b96d08"),
      terminal: cssVar("--series-terminal", "#be2f2f"),
      critFg: cssVar("--crit-fg", "#9f1e1e"),
      warnFg: cssVar("--warn-fg", "#874d00"),
      okFg: cssVar("--ok-fg", "#125c40"),
    };
  }

  function emptyState(container, msg) {
    container.textContent = "";
    const box = document.createElement("div");
    box.className = "chart-empty";
    box.textContent = msg;
    container.appendChild(box);
  }

  /* 1. Daily Total vs. Completed Line Chart */
  function renderTrendChart(container, series) {
    if (!container) return;
    if (!series || !series.length) {
      emptyState(container, "No conversion events match the selected date and region filters.");
      return;
    }
    const c = themeColors();
    const W = 620, H = 250;
    const M = { top: 20, right: 26, bottom: 38, left: 54 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;
    const maxVal = niceMax(Math.max(...series.map((d) => d.total_jobs), 10) * 1.12);

    const xAt = (i) => (series.length === 1 ? M.left + pw / 2 : M.left + (i / (series.length - 1)) * pw);
    const yAt = (v) => M.top + ph - (v / maxVal) * ph;

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Daily total versus completed conversion jobs" });

    for (let t = 0; t <= 4; t++) {
      const val = (maxVal / 4) * t;
      const y = yAt(val);
      svg.appendChild(el("line", { x1: M.left, y1: y, x2: W - M.right, y2: y, stroke: t === 0 ? c.axis : c.grid, "stroke-width": 1 }));
      svg.appendChild(el("text", { x: M.left - 8, y: y + 4, "text-anchor": "end", fill: c.muted, "font-size": 11 }, fmtNum(Math.round(val))));
    }

    if (series.length > 1) {
      // Shaded gap showing incomplete work (Translating + Initial + Terminal)
      const areaPts = [
        ...series.map((d, i) => `${xAt(i)},${yAt(d.total_jobs)}`),
        ...series.slice().reverse().map((d, i) => `${xAt(series.length - 1 - i)},${yAt(d.completed_jobs)}`),
      ].join(" ");
      svg.appendChild(el("polygon", { points: areaPts, fill: c.completed, opacity: "0.09" }));

      svg.appendChild(el("polyline", {
        fill: "none",
        stroke: c.total,
        "stroke-width": 2.4,
        "stroke-linejoin": "round",
        points: series.map((d, i) => `${xAt(i)},${yAt(d.total_jobs)}`).join(" "),
      }));
      svg.appendChild(el("polyline", {
        fill: "none",
        stroke: c.completed,
        "stroke-width": 2.4,
        "stroke-linejoin": "round",
        points: series.map((d, i) => `${xAt(i)},${yAt(d.completed_jobs)}`).join(" "),
      }));
    }

    // Peak failure annotation
    const peak = series.reduce((best, cur) => (cur.failure_rate_pct > best.failure_rate_pct ? cur : best), series[0]);
    const peakIdx = series.indexOf(peak);
    if (peak.failure_rate_pct >= 5) {
      const px = xAt(peakIdx);
      const py = yAt(peak.total_jobs);
      svg.appendChild(el("line", { x1: px, y1: py - 2, x2: px, y2: M.top + 2, stroke: c.critFg, "stroke-dasharray": "3 3", "stroke-width": 1, opacity: "0.7" }));
      const anchor = px > W * 0.72 ? "end" : "start";
      const tx = anchor === "end" ? px - 6 : px + 6;
      svg.appendChild(el("text", { x: tx, y: M.top + 10, "text-anchor": anchor, fill: c.critFg, "font-size": 10.5, "font-weight": 650 },
        `Peak fail ${peak.failure_rate_pct.toFixed(1)}% (${shortDate(peak.metric_date)})`));
    }

    series.forEach((d, i) => {
      const cx = xAt(i);
      svg.appendChild(el("text", { x: cx, y: H - 14, "text-anchor": "middle", fill: c.muted, "font-size": 11 }, shortDate(d.metric_date)));

      const dotTotal = el("circle", { cx, cy: yAt(d.total_jobs), r: 4.5, fill: c.total, stroke: c.surface, "stroke-width": 1.6 });
      const dotComp = el("circle", { cx, cy: yAt(d.completed_jobs), r: 4.5, fill: c.completed, stroke: c.surface, "stroke-width": 1.6 });
      svg.appendChild(dotTotal);
      svg.appendChild(dotComp);

      const lines = [
        `Total jobs: ${fmtNum(d.total_jobs)}`,
        `Completed: ${fmtNum(d.completed_jobs)}`,
        `Terminal: ${fmtNum(d.terminal_jobs)} (${d.failure_rate_pct.toFixed(2)}%)`,
        `Throughput: ${d.throughput_per_hour.toFixed(2)} / hr`,
      ];
      const hit = el("rect", { x: cx - 18, y: M.top, width: 36, height: ph, fill: "transparent" });
      bindInteractive(hit, d.metric_date, lines);
      svg.appendChild(hit);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 2. Daily Stacked State-Volume Column Chart (with hatch patterns) */
  function renderStackedStateChart(container, series) {
    if (!container) return;
    if (!series || !series.length) {
      emptyState(container, "No daily state volumes available for the selected filters.");
      return;
    }
    const c = themeColors();
    const W = 560, H = 250;
    const M = { top: 20, right: 18, bottom: 38, left: 54 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;
    const maxVal = niceMax(Math.max(...series.map((d) => d.total_jobs), 10) * 1.1);

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Daily stacked conversion state breakdown" });
    addHatchDefs(svg, "stk", c);

    for (let t = 0; t <= 4; t++) {
      const val = (maxVal / 4) * t;
      const y = M.top + ph - (val / maxVal) * ph;
      svg.appendChild(el("line", { x1: M.left, y1: y, x2: W - M.right, y2: y, stroke: t === 0 ? c.axis : c.grid, "stroke-width": 1 }));
      svg.appendChild(el("text", { x: M.left - 8, y: y + 4, "text-anchor": "end", fill: c.muted, "font-size": 11 }, fmtNum(Math.round(val))));
    }

    const slot = pw / series.length;
    const barW = Math.min(54, Math.max(18, slot * 0.62));
    const segments = [
      { key: "completed_jobs", label: "Completed", fill: c.completed },
      { key: "translating_jobs", label: "Translating", fill: "url(#stk-translating)" },
      { key: "initial_jobs", label: "Initial", fill: "url(#stk-initial)" },
      { key: "terminal_jobs", label: "Terminal", fill: "url(#stk-terminal)" },
    ];

    series.forEach((d, i) => {
      const bx = M.left + slot * i + (slot - barW) / 2;
      let cursorY = M.top + ph;
      const g = el("g");
      for (const seg of segments) {
        const val = Number(d[seg.key] || 0);
        if (val <= 0) continue;
        const h = (val / maxVal) * ph;
        cursorY -= h;
        g.appendChild(el("rect", {
          x: bx,
          y: cursorY,
          width: barW,
          height: h,
          fill: seg.fill,
          stroke: c.surface,
          "stroke-width": 0.7,
        }));
      }
      bindInteractive(g, d.metric_date, [
        `Completed: ${fmtNum(d.completed_jobs)}`,
        `Translating: ${fmtNum(d.translating_jobs)}`,
        `Initial: ${fmtNum(d.initial_jobs)} (${d.initial_backlog_pct.toFixed(1)}%)`,
        `Terminal: ${fmtNum(d.terminal_jobs)} (${d.failure_rate_pct.toFixed(2)}%)`,
      ]);
      svg.appendChild(g);
      svg.appendChild(el("text", { x: bx + barW / 2, y: H - 14, "text-anchor": "middle", fill: c.muted, "font-size": 11 }, shortDate(d.metric_date)));
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 3. Terminal Jobs Descending Horizontal Bar Chart (Dispatcher Health) */
  function renderTerminalBarChart(container, rows) {
    if (!container) return;
    if (!rows || !rows.length) {
      emptyState(container, "No dispatcher records available.");
      return;
    }
    const c = themeColors();
    const rowH = 26;
    const M = { top: 14, right: 110, bottom: 26, left: 116 };
    const W = 580;
    const H = M.top + M.bottom + rows.length * rowH;
    const pw = W - M.left - M.right;
    const maxVal = niceMax(Math.max(...rows.map((r) => r.terminal_jobs), 5) * 1.12);

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Terminal jobs by dispatcher sorted descending" });
    addHatchDefs(svg, "bar", c);

    for (let t = 0; t <= 4; t++) {
      const val = (maxVal / 4) * t;
      const x = M.left + (val / maxVal) * pw;
      svg.appendChild(el("line", { x1: x, y1: M.top, x2: x, y2: H - M.bottom, stroke: t === 0 ? c.axis : c.grid, "stroke-width": 1 }));
      svg.appendChild(el("text", { x, y: H - 8, "text-anchor": "middle", fill: c.muted, "font-size": 10.5 }, fmtNum(Math.round(val))));
    }

    rows.forEach((r, i) => {
      const y = M.top + i * rowH + 4;
      const h = rowH - 10;
      const w = Math.max(2, (r.terminal_jobs / maxVal) * pw);
      const fill = r.health_status === "CRITICAL" ? "url(#bar-terminal)" : r.health_status === "WARNING" ? "url(#bar-initial)" : c.completed;
      const g = el("g");
      g.appendChild(el("text", { x: M.left - 8, y: y + h - 2, "text-anchor": "end", fill: c.text, "font-size": 11, "font-weight": r.health_status !== "HEALTHY" ? 700 : 500 }, r.station_code || r.dispatcher_id));
      g.appendChild(el("rect", { x: M.left, y, width: w, height: h, rx: 2, fill }));
      g.appendChild(el("text", { x: M.left + w + 6, y: y + h - 2, fill: r.health_status === "CRITICAL" ? c.critFg : c.muted, "font-size": 10.5, "font-weight": r.health_status === "CRITICAL" ? 700 : 500 },
        `${fmtNum(r.terminal_jobs)} (${r.failure_rate_pct.toFixed(1)}%)`));
      bindInteractive(g, r.dispatcher_id, [
        `Status: ${r.health_status}`,
        `Terminal jobs: ${fmtNum(r.terminal_jobs)}`,
        `Failure rate: ${r.failure_rate_pct.toFixed(2)}%`,
        `Initial backlog: ${r.initial_backlog_pct.toFixed(2)}%`,
      ]);
      svg.appendChild(g);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 4. Avg Queue Depth vs Avg Duration Bubble Scatter Chart */
  function renderScatterChart(container, points, hasDuration) {
    if (!container) return;
    if (!points || !points.length) {
      emptyState(container, "No dispatcher records available.");
      return;
    }
    if (!hasDuration) {
      emptyState(
        container,
        "Duration metrics are absent in this legacy 7-field export (data/raw). Switch to data/demo to inspect queue depth vs. average duration."
      );
      return;
    }
    const c = themeColors();
    const W = 580, H = 290;
    const M = { top: 24, right: 28, bottom: 42, left: 56 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;

    const validPts = points.filter((p) => p.avg_duration_seconds !== null && p.avg_duration_seconds !== undefined);
    const maxQ = Math.max(niceMax(Math.max(...validPts.map((p) => p.avg_queue_depth), 10) * 1.15), 25);
    const durVals = validPts.map((p) => p.avg_duration_seconds);
    const minD = Math.max(0, Math.floor((Math.min(...durVals) - 25) / 20) * 20);
    const maxD = Math.ceil((Math.max(...durVals) + 30) / 20) * 20;
    const maxJobs = Math.max(...validPts.map((p) => p.total_jobs), 1);

    const xAt = (q) => M.left + (q / maxQ) * pw;
    const yAt = (d) => M.top + ph - ((d - minD) / Math.max(1, maxD - minD)) * ph;

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Average queue depth versus average duration scatter plot" });

    for (let t = 0; t <= 4; t++) {
      const yVal = minD + ((maxD - minD) / 4) * t;
      const y = yAt(yVal);
      svg.appendChild(el("line", { x1: M.left, y1: y, x2: W - M.right, y2: y, stroke: t === 0 ? c.axis : c.grid }));
      svg.appendChild(el("text", { x: M.left - 8, y: y + 4, "text-anchor": "end", fill: c.muted, "font-size": 10.5 }, `${Math.round(yVal)}s`));

      const xVal = (maxQ / 4) * t;
      const x = xAt(xVal);
      svg.appendChild(el("line", { x1: x, y1: M.top, x2: x, y2: M.top + ph, stroke: t === 0 ? c.axis : c.grid }));
      svg.appendChild(el("text", { x, y: H - 22, "text-anchor": "middle", fill: c.muted, "font-size": 10.5 }, xVal.toFixed(0)));
    }

    svg.appendChild(el("text", { x: M.left + pw / 2, y: H - 5, "text-anchor": "middle", fill: c.muted, "font-size": 11 }, "Average Queue Depth (jobs)"));
    svg.appendChild(el("text", {
      transform: `translate(15, ${M.top + ph / 2}) rotate(-90)`,
      "text-anchor": "middle",
      fill: c.muted,
      "font-size": 11,
    }, "Average Duration (sec)"));

    // Threshold contour reference line if within domain
    if (maxQ >= 50) {
      const qx = xAt(50);
      svg.appendChild(el("line", { x1: qx, y1: M.top, x2: qx, y2: M.top + ph, stroke: c.warnFg, "stroke-dasharray": "4 3", "stroke-width": 1.1 }));
      svg.appendChild(el("text", { x: qx + 4, y: M.top + 11, fill: c.warnFg, "font-size": 10, "font-weight": 650 }, "Queue 50 WARN"));
    }

    validPts.forEach((p) => {
      const cx = xAt(p.avg_queue_depth);
      const cy = yAt(p.avg_duration_seconds);
      const r = 7 + (p.total_jobs / maxJobs) * 8;
      const fill = p.health_status === "CRITICAL" ? c.terminal : p.health_status === "WARNING" ? c.initial : c.completed;
      const g = el("g");
      if (p.health_status === "CRITICAL") {
        g.appendChild(el("polygon", {
          points: `${cx},${cy - r - 2} ${cx + r + 2},${cy + r} ${cx - r - 2},${cy + r}`,
          fill,
          opacity: "0.86",
          stroke: c.surface,
          "stroke-width": 1.6,
        }));
      } else if (p.health_status === "WARNING") {
        g.appendChild(el("polygon", {
          points: `${cx},${cy - r - 2} ${cx + r + 2},${cy} ${cx},${cy + r + 2} ${cx - r - 2},${cy}`,
          fill,
          opacity: "0.88",
          stroke: c.surface,
          "stroke-width": 1.6,
        }));
      } else {
        g.appendChild(el("circle", { cx, cy, r, fill, opacity: "0.82", stroke: c.surface, "stroke-width": 1.5 }));
      }
      if (p.health_status !== "HEALTHY") {
        const anchor = cx > W * 0.72 ? "end" : "start";
        const dx = anchor === "end" ? -r - 6 : r + 6;
        g.appendChild(el("text", { x: cx + dx, y: cy + 4, "text-anchor": anchor, fill: p.health_status === "CRITICAL" ? c.critFg : c.warnFg, "font-size": 10.5, "font-weight": 700 }, p.station_code));
      }
      bindInteractive(g, p.dispatcher_id, [
        `Region: ${p.region} (${p.health_status})`,
        `Avg queue depth: ${p.avg_queue_depth.toFixed(2)}`,
        `Avg duration: ${p.avg_duration_seconds.toFixed(1)}s`,
        `Total jobs: ${fmtNum(p.total_jobs)}`,
        `Failure rate: ${p.failure_rate_pct.toFixed(2)}%`,
      ]);
      svg.appendChild(g);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 5. Daily Valid vs Rejected Data Quality Chart */
  function renderQualityChart(container, series) {
    if (!container) return;
    if (!series || !series.length) {
      emptyState(container, "No ingestion runs recorded for the selected date range.");
      return;
    }
    const c = themeColors();
    const W = 620, H = 250;
    const M = { top: 24, right: 50, bottom: 38, left: 56 };
    const pw = W - M.left - M.right;
    const ph = H - M.top - M.bottom;
    const maxValid = niceMax(Math.max(...series.map((d) => d.records_read), 10) * 1.1);
    const maxRate = Math.max(1, niceMax(Math.max(...series.map((d) => d.rejection_rate_pct), 0.2) * 1.25));

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Daily valid records and rejection rate percentage" });
    addHatchDefs(svg, "dq", c);

    for (let t = 0; t <= 4; t++) {
      const val = (maxValid / 4) * t;
      const y = M.top + ph - (val / maxValid) * ph;
      svg.appendChild(el("line", { x1: M.left, y1: y, x2: W - M.right, y2: y, stroke: t === 0 ? c.axis : c.grid }));
      svg.appendChild(el("text", { x: M.left - 8, y: y + 4, "text-anchor": "end", fill: c.muted, "font-size": 10.5 }, fmtNum(Math.round(val))));
      const rVal = (maxRate / 4) * t;
      svg.appendChild(el("text", { x: W - M.right + 8, y: y + 4, "text-anchor": "start", fill: c.critFg, "font-size": 10.5 }, `${rVal.toFixed(2)}%`));
    }

    const slot = pw / series.length;
    const barW = Math.min(48, Math.max(18, slot * 0.56));
    const linePts = [];

    series.forEach((d, i) => {
      const cx = M.left + slot * i + slot / 2;
      const bx = cx - barW / 2;
      const validH = (d.valid_records / maxValid) * ph;
      const rejH = d.rejected_records > 0 ? Math.max(4, (d.rejected_records / maxValid) * ph) : 0;

      const g = el("g");
      g.appendChild(el("rect", { x: bx, y: M.top + ph - validH, width: barW, height: validH, fill: c.completed, opacity: "0.86" }));
      if (rejH > 0) {
        g.appendChild(el("rect", { x: bx, y: M.top + ph - validH - rejH, width: barW, height: rejH, fill: "url(#dq-terminal)" }));
      }
      bindInteractive(g, d.metric_date, [
        `Records read: ${fmtNum(d.records_read)}`,
        `Valid loaded: ${fmtNum(d.valid_records)}`,
        `Rejected (quarantined): ${fmtNum(d.rejected_records)}`,
        `Rejection rate: ${Number(d.rejection_rate_pct).toFixed(2)}%`,
      ]);
      svg.appendChild(g);
      svg.appendChild(el("text", { x: cx, y: H - 14, "text-anchor": "middle", fill: c.muted, "font-size": 11 }, shortDate(d.metric_date)));

      linePts.push(`${cx},${M.top + ph - (d.rejection_rate_pct / maxRate) * ph}`);
    });

    if (series.length > 1) {
      svg.appendChild(el("polyline", { fill: "none", stroke: c.critFg, "stroke-width": 2, points: linePts.join(" ") }));
    }
    series.forEach((d, i) => {
      const cx = M.left + slot * i + slot / 2;
      const cy = M.top + ph - (d.rejection_rate_pct / maxRate) * ph;
      svg.appendChild(el("circle", { cx, cy, r: 4, fill: c.critFg, stroke: c.surface, "stroke-width": 1.5 }));
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 6. Error Code Breakdown Horizontal Bars (Dispatcher Health) */
  function renderErrorChart(container, rows) {
    if (!container) return;
    if (!rows || !rows.length) {
      emptyState(container, "No terminal error codes in the selected window.");
      return;
    }
    const c = themeColors();
    const rowH = 30;
    const M = { top: 12, right: 64, bottom: 16, left: 132 };
    const W = 460;
    const H = M.top + M.bottom + rows.length * rowH;
    const pw = W - M.left - M.right;
    const maxVal = niceMax(Math.max(...rows.map((r) => r.error_count), 1) * 1.1);

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Terminal job counts by error code" });
    rows.forEach((r, i) => {
      const y = M.top + i * rowH + 6;
      const h = rowH - 12;
      const w = Math.max(3, (r.error_count / maxVal) * pw);
      const g = el("g");
      g.appendChild(el("text", { x: M.left - 8, y: y + h - 3, "text-anchor": "end", fill: c.text, "font-size": 10.5 }, r.error_code));
      g.appendChild(el("rect", { x: M.left, y, width: w, height: h, rx: 2, fill: c.terminal, opacity: "0.85" }));
      g.appendChild(el("text", { x: M.left + w + 6, y: y + h - 3, fill: c.muted, "font-size": 10.5 }, fmtNum(r.error_count)));
      bindInteractive(g, r.error_code, [`Terminal jobs: ${fmtNum(r.error_count)}`]);
      svg.appendChild(g);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 7. Regional Comparison Bar Chart (Failure Rate vs 5% & 10% thresholds) */
  function renderRegionalFailureChart(container, rows) {
    if (!container) return;
    if (!rows || !rows.length) {
      emptyState(container, "No regional data available.");
      return;
    }
    const c = themeColors();
    const rowH = 29;
    const M = { top: 28, right: 64, bottom: 24, left: 102 };
    const W = 560;
    const H = M.top + M.bottom + rows.length * rowH;
    const pw = W - M.left - M.right;
    const maxPct = Math.max(12, Math.ceil(Math.max(...rows.map((r) => r.failure_rate_pct), 10) / 5) * 5);

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Regional failure rate compared against 5% warning and 10% critical thresholds" });
    addHatchDefs(svg, "reg", c);

    [
      { val: 5, label: "5% WARN", color: c.warnFg, anchor: "end", dx: -4, dy: -8 },
      { val: 10, label: "10% CRIT", color: c.critFg, anchor: "start", dx: 4, dy: -8 },
    ].forEach((th) => {
      const x = M.left + (th.val / maxPct) * pw;
      svg.appendChild(el("line", { x1: x, y1: M.top - 2, x2: x, y2: H - M.bottom, stroke: th.color, "stroke-dasharray": "3 3", "stroke-width": 1.1 }));
      svg.appendChild(el("text", { x: x + th.dx, y: M.top + th.dy, "text-anchor": th.anchor, fill: th.color, "font-size": 10, "font-weight": 700 }, th.label));
    });

    rows.forEach((r, i) => {
      const y = M.top + i * rowH + 5;
      const h = rowH - 10;
      const w = Math.max(2, (r.failure_rate_pct / maxPct) * pw);
      const fill = r.failure_rate_pct >= 10 ? "url(#reg-terminal)" : r.failure_rate_pct >= 5 || r.initial_backlog_pct >= 15 ? "url(#reg-initial)" : c.completed;
      const g = el("g");
      g.appendChild(el("text", { x: M.left - 8, y: y + h - 3, "text-anchor": "end", fill: c.text, "font-size": 11.5 }, r.region));
      g.appendChild(el("rect", { x: M.left, y, width: w, height: h, rx: 2, fill }));
      g.appendChild(el("text", { x: M.left + w + 6, y: y + h - 3, fill: r.failure_rate_pct >= 10 ? c.critFg : c.muted, "font-size": 11, "font-weight": r.failure_rate_pct >= 10 ? 700 : 500 },
        `${r.failure_rate_pct.toFixed(1)}%`));
      bindInteractive(g, r.region, [
        `Total jobs: ${fmtNum(r.total_jobs)}`,
        `Terminal: ${fmtNum(r.terminal_jobs)} (${r.failure_rate_pct.toFixed(2)}%)`,
        `Initial backlog: ${r.initial_backlog_pct.toFixed(2)}%`,
        `Status: ${r.health_status}`,
      ]);
      svg.appendChild(g);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  /* 8. Regional Initial Backlog % vs 15% Warning Threshold */
  function renderRegionalBacklogChart(container, rows) {
    if (!container) return;
    if (!rows || !rows.length) {
      emptyState(container, "No regional backlog data available.");
      return;
    }
    const sorted = rows.slice().sort((a, b) => b.initial_backlog_pct - a.initial_backlog_pct || a.region.localeCompare(b.region));
    const c = themeColors();
    const rowH = 29;
    const M = { top: 28, right: 64, bottom: 24, left: 102 };
    const W = 560;
    const H = M.top + M.bottom + sorted.length * rowH;
    const pw = W - M.left - M.right;
    const maxPct = Math.max(20, Math.ceil(Math.max(...sorted.map((r) => r.initial_backlog_pct), 15) / 5) * 5);

    const svg = el("svg", { viewBox: `0 0 ${W} ${H}`, role: "img", "aria-label": "Regional initial backlog percentage compared against 15% warning threshold" });
    addHatchDefs(svg, "bkl", c);

    const tx = M.left + (15 / maxPct) * pw;
    svg.appendChild(el("line", { x1: tx, y1: M.top - 2, x2: tx, y2: H - M.bottom, stroke: c.warnFg, "stroke-dasharray": "3 3", "stroke-width": 1.1 }));
    svg.appendChild(el("text", { x: tx, y: M.top - 8, "text-anchor": "middle", fill: c.warnFg, "font-size": 10, "font-weight": 700 }, "15% BACKLOG WARN"));

    sorted.forEach((r, i) => {
      const y = M.top + i * rowH + 5;
      const h = rowH - 10;
      const w = Math.max(2, (r.initial_backlog_pct / maxPct) * pw);
      const fill = r.initial_backlog_pct >= 15 ? "url(#bkl-initial)" : c.translating;
      const g = el("g");
      g.appendChild(el("text", { x: M.left - 8, y: y + h - 3, "text-anchor": "end", fill: c.text, "font-size": 11.5 }, r.region));
      g.appendChild(el("rect", { x: M.left, y, width: w, height: h, rx: 2, fill }));
      g.appendChild(el("text", { x: M.left + w + 6, y: y + h - 3, fill: r.initial_backlog_pct >= 15 ? c.warnFg : c.muted, "font-size": 11, "font-weight": r.initial_backlog_pct >= 15 ? 700 : 500 },
        `${r.initial_backlog_pct.toFixed(1)}%`));
      bindInteractive(g, r.region, [
        `Initial jobs: ${fmtNum(r.initial_jobs)}`,
        `Initial backlog: ${r.initial_backlog_pct.toFixed(2)}%`,
        `Max queue depth: ${r.max_queue_depth}`,
      ]);
      svg.appendChild(g);
    });

    container.textContent = "";
    container.appendChild(svg);
  }

  function renderAllCharts() {
    const dataNode = document.getElementById("dashboard-data");
    if (!dataNode) return;
    let payload;
    try {
      payload = JSON.parse(dataNode.textContent);
    } catch {
      return;
    }

    const trendEl = document.getElementById("chart-trend");
    const stackEl = document.getElementById("chart-stacked");
    const regFailEl = document.getElementById("chart-region-failure");
    const regBacklogEl = document.getElementById("chart-region-backlog");
    const termBarEl = document.getElementById("chart-terminal-bar");
    const scatterEl = document.getElementById("chart-scatter");
    const errorEl = document.getElementById("chart-errors");
    const qualityEl = document.getElementById("chart-quality");

    if (trendEl) renderTrendChart(trendEl, payload.daily_series);
    if (stackEl) renderStackedStateChart(stackEl, payload.daily_series);
    if (regFailEl) renderRegionalFailureChart(regFailEl, payload.regional_summary);
    if (regBacklogEl) renderRegionalBacklogChart(regBacklogEl, payload.regional_summary);
    if (termBarEl) renderTerminalBarChart(termBarEl, payload.terminal_ranking);
    if (scatterEl) renderScatterChart(scatterEl, payload.scatter_points, payload.meta && payload.meta.has_duration_data);
    if (errorEl) renderErrorChart(errorEl, payload.error_breakdown);
    if (qualityEl) renderQualityChart(qualityEl, payload.daily_quality);
  }

  window.PLMCharts = { renderAll: renderAllCharts };

  document.addEventListener("DOMContentLoaded", renderAllCharts);
  window.matchMedia("(prefers-color-scheme: dark)").addEventListener("change", renderAllCharts);
})();
