// Bounded in-memory view over the desktop monitor stream.
function createMonitorCpuHistory() {
  const MAX_SAMPLES = 60;
  const HISTORY_MS = 120000;
  const FRESH_MS = 5000;
  const validTime = value => Number.isSafeInteger(value) && value >= 0 && value <= 253402300799999;
  let points = [], state = "waiting", marker = null, receiptTime = null;
  const view = () => ({points: points.slice(), state});

  function clear(reason) {
    points = [];
    state = reason;
    return view();
  }

  function observe(data, now, requestedAt) {
    if (!validTime(now) || !validTime(requestedAt) || now < requestedAt ||
        (receiptTime !== null && now < receiptTime)) return clear("time");
    receiptTime = now;
    if (!data) return clear("missing");
    const snapshot = data.sensorSnapshot;
    const at = snapshot?.observed_at_ms;
    if (snapshot?.status === "stale" || (validTime(data.expiresAt) && data.expiresAt <= now)) {
      return clear("expired");
    }
    if (snapshot?.reason === "invalid_sample_time" || !validTime(at) || at > now ||
        !validTime(data.expiresAt) || data.expiresAt !== at + FRESH_MS ||
        (marker !== null && at < marker)) return clear("time");

    if (marker !== null && at - marker >= FRESH_MS) points = [];
    const duplicate = at === marker;
    if (!duplicate && at < requestedAt) return clear("time");
    marker = at;  // Invalid same-time packets cannot later resurrect this observation.
    const rows = Array.isArray(snapshot.metrics) ? snapshot.metrics.filter(row =>
      row?.target === "cpu.total" && row?.metric === "utilization") : [];
    const row = rows.length === 1 ? rows[0] : null;
    if (data.cpuHistoryBasis !== "single_group_system_times") {
      return clear(data.cpuHistoryBasis === "unverified_delta" ? "missing" : "source");
    }
    if (snapshot.status !== "available" || !row || row.status !== "available") return clear("missing");
    if (row.source !== "windows.system_times" || row.unit !== "%") return clear("source");
    if (row.observed_at_ms !== at || !Number.isFinite(row.value) || row.value < 0 || row.value > 100) {
      return clear("unverified");
    }
    if (duplicate) {
      if (points.at(-1)?.value !== row.value || points.at(-1)?.at !== at) return clear("unverified");
      state = "duplicate";
      return view();
    }
    // The existing native sample expiry clears this view before its newest
    // sample goes stale. Keep even the oldest visible point within 2 minutes
    // through that existing deadline; don't add a separate expiry timer.
    points = points.filter(point => point.at >= data.expiresAt - HISTORY_MS).slice(-(MAX_SAMPLES - 1));
    points.push({at, value: row.value});
    state = "ready";
    return view();
  }

  return {view, clear, observe};
}

// Use the same observation timestamps for the line, dots and hover positions.
function projectMonitorCpuHistory(points) {
  if (!points.length) return [];
  const start = points[0].at, span = points.at(-1).at - start;
  return points.map(({at, value}) => ({
    x: span ? 4 + 312 * (at - start) / span : 160,
    y: 53 - 46 * value / 100,
  }));
}

window.monitorCpuHistory = (() => {
  const page = document.getElementById("monitor-view");
  const details = document.getElementById("monitor-cpu-history");
  if (!page || !details) return null;
  const status = document.getElementById("monitor-cpu-history-status");
  const list = document.getElementById("monitor-cpu-history-rows");
  const chart = document.getElementById("monitor-cpu-history-chart");
  const marks = document.getElementById("monitor-cpu-history-marks");
  const firstTime = document.getElementById("monitor-cpu-history-first");
  const lastTime = document.getElementById("monitor-cpu-history-last");
  const single = document.getElementById("monitor-cpu-history-single");
  const areaPath = document.getElementById("monitor-cpu-history-area");
  const linePath = document.getElementById("monitor-cpu-history-line");
  const coreStatus = document.getElementById("monitor-core-status");
  const kpiBox = document.getElementById("monitor-cpu-history-kpis");
  const kpiNow = document.getElementById("cpu-kpi-now");
  const kpiAvg = document.getElementById("cpu-kpi-avg");
  const kpiMax = document.getElementById("cpu-kpi-max");
  const kpiMin = document.getElementById("cpu-kpi-min");
  const hoverLine = document.getElementById("monitor-cpu-history-hover-line");
  const tooltip = document.getElementById("monitor-cpu-history-tooltip");
  const coresGrid = document.getElementById("monitor-cpu-cores-grid");
  const viewSwitch = document.getElementById("cpu-view-switch");
  const plotSvg = chart?.querySelector?.("svg");
  const svg = "http://www.w3.org/2000/svg";
  let coreRequest;
  let cpuViewMode = "overall";
  let perCoreHist = [];
  const labels = {
    waiting: "等待本次打开后的有效读数。",
    missing: "当前没有有效 CPU 读数，未补入旧值。",
    expired: "读数已过期，已清空本次记录。",
    time: "无法核对读数时间，已清空本次记录。",
    source: "无法核对单处理器组的读数来源，未保留记录。",
    unverified: "读数不一致，已清空本次记录。",
  };
  let scope, reducer = createMonitorCpuHistory(), lastPoints = [], lastCoords = [];

  if (viewSwitch) {
    viewSwitch.addEventListener("click", e => {
      e.preventDefault();
      e.stopPropagation();
      const btn = e.target.closest("button[data-cpu-view]");
      if (!btn) return;
      if (cpuViewMode === btn.dataset.cpuView) return;
      cpuViewMode = btn.dataset.cpuView;
      clearCores();
      if (cpuViewMode === "cores" && reducer.view().points.length) samplePerCore();
      for (const b of viewSwitch.querySelectorAll("button")) {
        b.setAttribute("aria-pressed", String(b === btn));
      }
      render(reducer.view());
    });
  }

  function clearCores() {
    coreRequest = null;
    perCoreHist = [];
    coreStatus.hidden = true;
  }

  function renderPerCoreGrid() {
    if (!coresGrid) return;
    coreStatus.hidden = cpuViewMode !== "cores" || !!perCoreHist.length;
    if (cpuViewMode !== "cores" || !perCoreHist.length) {
      coresGrid.hidden = true;
      return;
    }
    coresGrid.hidden = false;
    if (coresGrid.children.length !== perCoreHist.length) {
      coresGrid.replaceChildren(...perCoreHist.map((_, idx) => {
        const cell = document.createElement("div");
        cell.className = "tm-core-cell";
        cell.innerHTML = `<span class="tm-core-id">CPU ${idx}</span><b class="tm-core-val">0%</b>
          <svg viewBox="0 0 60 30" preserveAspectRatio="none">
            <path class="tm-core-grid" vector-effect="non-scaling-stroke" d="M0 10H60 M0 20H60 M20 0V30 M40 0V30"/>
            <path class="tm-core-area" d=""/>
            <path class="tm-core-line" vector-effect="non-scaling-stroke" d=""/>
          </svg>`;
        return cell;
      }));
    }
    const maxPts = 30;
    for (let i = 0; i < perCoreHist.length; i++) {
      const hist = perCoreHist[i];
      const cell = coresGrid.children[i];
      const latest = hist.length ? hist[hist.length - 1] : 0;
      cell.querySelector(".tm-core-val").textContent = Math.round(latest) + "%";
      if (hist.length < 2) {
        cell.querySelector(".tm-core-line").setAttribute("d", "");
        cell.querySelector(".tm-core-area").setAttribute("d", "");
      } else {
        const lineD = hist.map((v, k) => {
          const x = 60 - ((hist.length - 1 - k) / (maxPts - 1)) * 60;
          const y = 29 - (Math.max(0, Math.min(100, v)) / 100) * 27;
          return (k ? "L" : "M") + x.toFixed(1) + " " + y.toFixed(1);
        }).join(" ");
        const firstX = 60 - ((hist.length - 1) / (maxPts - 1)) * 60;
        cell.querySelector(".tm-core-line").setAttribute("d", lineD);
        cell.querySelector(".tm-core-area").setAttribute("d", `${lineD} L60 29 L${firstX.toFixed(1)} 29 Z`);
      }
    }
  }

  async function samplePerCore() {
    const api = window.pywebview?.api;
    if (!api?.get_per_core_utilization || coreRequest || !details.open || cpuViewMode !== "cores") return;
    const request = coreRequest = {};
    coreStatus.textContent = "正在读取逻辑处理器占用…";
    try {
      const res = await api.get_per_core_utilization();
      const arr = res?.per_core;
      if (request !== coreRequest || !shown() || !details.open || cpuViewMode !== "cores") return;
      if (!Array.isArray(arr) || !arr.length || !arr.every(v => Number.isFinite(v) && v >= 0 && v <= 100)) {
        throw new Error("Invalid per-core sample");
      }
      if (perCoreHist.length !== arr.length) {
        perCoreHist = arr.map(() => []);
      }
      for (let i = 0; i < arr.length; i++) {
        perCoreHist[i].push(arr[i]);
        if (perCoreHist[i].length > 30) perCoreHist[i].shift();
      }
      if (cpuViewMode === "cores") renderPerCoreGrid();
    } catch {
      if (coreRequest === request) {
        coreStatus.textContent = "暂时无法读取逻辑处理器占用。";
        perCoreHist = [];
        renderPerCoreGrid();
      }
    } finally {
      if (coreRequest === request) coreRequest = null;
    }
  }
  const comparisonOpen = () => page.dataset.comparisonOpen === "true";
  const shown = () => !!scope && !page.hidden && !comparisonOpen() &&
    window.desktopVisible !== false && !document.hidden && document.hasFocus?.() !== false;

  function writeTime(stamp, point) {
    if (!point) {
      stamp.removeAttribute("datetime");
      stamp.textContent = "";
      return;
    }
    const date = new Date(point.at);
    stamp.dateTime = date.toISOString();
    stamp.textContent = date.toLocaleTimeString();
  }

  function clearHover() {
    if (hoverLine) hoverLine.setAttribute("hidden", "");
    if (tooltip) tooltip.hidden = true;
  }

  function renderKpis(points) {
    if (!kpiBox) return;
    if (!points.length) {
      kpiBox.hidden = true;
      return;
    }
    const latest = points.at(-1).value;
    let sum = 0, max = -Infinity, min = Infinity;
    for (const p of points) {
      sum += p.value;
      if (p.value > max) max = p.value;
      if (p.value < min) min = p.value;
    }
    const avg = sum / points.length;
    kpiBox.hidden = false;
    if (kpiNow) kpiNow.textContent = latest.toFixed(1) + "%";
    if (kpiAvg) kpiAvg.textContent = avg.toFixed(1) + "%";
    if (kpiMax) kpiMax.textContent = max.toFixed(1) + "%";
    if (kpiMin) kpiMin.textContent = min.toFixed(1) + "%";
  }

  function renderChart(points) {
    lastPoints = points;
    const coords = projectMonitorCpuHistory(points);
    lastCoords = coords;
    chart.hidden = !points.length || cpuViewMode === "cores";
    single.hidden = points.length !== 1;
    lastTime.hidden = points.length < 2;
    writeTime(firstTime, points[0]);
    writeTime(lastTime, points.length > 1 ? points.at(-1) : null);
    if (linePath && areaPath) {
      if (coords.length >= 2) {
        const lineD = coords.map((c, i) => (i ? "L" : "M") + c.x.toFixed(2) + " " + c.y.toFixed(2)).join(" ");
        linePath.setAttribute("d", lineD);
        areaPath.setAttribute("d", `${lineD} L${coords.at(-1).x.toFixed(2)} 53 L${coords[0].x.toFixed(2)} 53 Z`);
      } else {
        linePath.setAttribute("d", "");
        areaPath.setAttribute("d", "");
      }
    }
    clearHover();
    marks.replaceChildren(...coords.map(({x, y}) => {
      const dot = document.createElementNS(svg, "path");
      dot.setAttribute("vector-effect", "non-scaling-stroke");
      // A round cap on a zero-length path stays the same size on narrow windows.
      dot.setAttribute("d", "M" + x.toFixed(2) + " " + y.toFixed(2) + "h0");
      return dot;
    }));
  }

  if (plotSvg && hoverLine && tooltip) {
    plotSvg.addEventListener("pointermove", e => {
      if (!lastCoords.length) return;
      const rect = plotSvg.getBoundingClientRect();
      if (!rect.width) return;
      const svgX = ((e.clientX - rect.left) / rect.width) * 320;
      let bestIdx = 0, bestDist = Infinity;
      for (let i = 0; i < lastCoords.length; i++) {
        const d = Math.abs(lastCoords[i].x - svgX);
        if (d < bestDist) { bestDist = d; bestIdx = i; }
      }
      const c = lastCoords[bestIdx], p = lastPoints[bestIdx];
      hoverLine.setAttribute("x1", c.x.toFixed(2));
      hoverLine.setAttribute("x2", c.x.toFixed(2));
      hoverLine.removeAttribute("hidden");
      const margin = Math.min(50, 6400 / rect.width);
      const pctX = Math.max(margin, Math.min(100 - margin, (c.x / 320) * 100));
      tooltip.style.left = pctX + "%";
      tooltip.textContent = `${new Date(p.at).toLocaleTimeString()} · ${p.value.toFixed(1)}%`;
      tooltip.hidden = false;
    });
    plotSvg.addEventListener("pointerleave", clearHover);
  }

  function render({points, state}) {
    details.hidden = !shown();
    if (details.hidden) details.open = false;
    if (viewSwitch) viewSwitch.hidden = !window.pywebview?.api?.get_per_core_utilization;
    // No live region for every sample. Preserve focus on the native summary
    // and scrollable list while the text rows update without animation.
    status.textContent = labels[state] ?? (state === "duplicate"
      ? "尚无新样本 · 现有 " + points.length + " 条"
      : points.length + " 条 · Windows 系统计时（单处理器组）");
    if (details.hidden || !details.open || !points.length) {
      clearCores();
      renderKpis([]);
      renderChart([]);
      if (coresGrid) coresGrid.hidden = true;
      list.replaceChildren();
      list.hidden = true;
      return;
    }
    renderKpis(points);
    renderChart(points);
    renderPerCoreGrid();
    list.replaceChildren(...points.slice().reverse().map(point => {
      const item = document.createElement("li"), stamp = document.createElement("time");
      item.style.setProperty("--pct", Math.min(100, Math.max(0, point.value)).toFixed(1) + "%");
      writeTime(stamp, point);
      item.append(stamp, document.createTextNode(" · " + point.value.toFixed(1) + "%"));
      return item;
    }));
    list.hidden = false;
  }

  function reset() {
    // Each visible route/compare/native lifetime gets a distinct local receipt
    // ticket. A reply from before the reset cannot seed the new list.
    if (scope) scope = {...scope};
    reducer = createMonitorCpuHistory();
    clearCores();
    details.open = shown() && window.innerHeight > 560;
    render(reducer.view());
  }

  function lifetime(generation, session) {
    scope = Number.isSafeInteger(generation) && Number.isSafeInteger(session)
      ? {generation, session} : null;
    reset();
  }

  function sampleTicket(generation, session) {
    if (!shown() || scope.generation !== generation || scope.session !== session) return null;
    return {scope, started: Date.now()};
  }

  function observe(ticket, data) {
    if (!ticket || ticket.scope !== scope || !shown()) return;
    const now = Date.now();
    if (Array.isArray(data?.cpuHistory) && !reducer.view().points.length) {
      // Replay only the desktop's bounded CPU rows through the same source,
      // unit and continuity checks. The live response must still be fresh.
      for (const point of data.cpuHistory.slice(-60)) {
        const at = point?.at;
        if (!Number.isSafeInteger(at) || at > now || at < now - 120000) continue;
        reducer.observe({
          cpuHistoryBasis: point.basis, expiresAt: at + 5000,
          sensorSnapshot: {status: "available", observed_at_ms: at, metrics: point.metrics},
        }, at, at);
      }
    }
    const view = reducer.observe(data, now, ticket.started);
    if (view.points.length) samplePerCore();
    render(view);
  }

  details.addEventListener("toggle", () => {
    const view = reducer.view();
    if (details.open && view.points.length) samplePerCore();
    render(view);
  });
  new MutationObserver(changes => {
    if (comparisonOpen() || changes.some(record => record.oldValue === "true")) reset();
  }).observe(page, {attributes: true, attributeFilter: ["data-comparison-open"], attributeOldValue: true});

  return {lifetime, reset, sampleTicket, observe, expire: () => render(reducer.clear("expired"))};
})();
