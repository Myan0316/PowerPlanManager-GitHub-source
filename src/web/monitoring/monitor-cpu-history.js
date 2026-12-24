// Bounded in-memory view over the existing visible desktop monitor stream.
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

// Plot only actual observations on a time axis; never connect or invent samples.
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
  const svg = "http://www.w3.org/2000/svg";
  const labels = {
    waiting: "等待本次打开后的有效读数。",
    missing: "当前没有有效 CPU 读数，未补入旧值。",
    expired: "读数已过期，已清空本次记录。",
    time: "无法核对读数时间，已清空本次记录。",
    source: "无法核对单处理器组的读数来源，未保留记录。",
    unverified: "读数不一致，已清空本次记录。",
  };
  let scope, reducer = createMonitorCpuHistory();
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

  function renderChart(points) {
    chart.hidden = !points.length;
    single.hidden = points.length !== 1;
    lastTime.hidden = points.length < 2;
    writeTime(firstTime, points[0]);
    writeTime(lastTime, points.length > 1 ? points.at(-1) : null);
    marks.replaceChildren(...projectMonitorCpuHistory(points).map(({x, y}) => {
      const dot = document.createElementNS(svg, "path");
      dot.setAttribute("vector-effect", "non-scaling-stroke");
      // A round cap on a zero-length path stays the same size on narrow windows.
      dot.setAttribute("d", "M" + x.toFixed(2) + " " + y.toFixed(2) + "h0");
      return dot;
    }));
  }

  function render({points, state}) {
    details.hidden = !shown();
    if (details.hidden) details.open = false;
    // No live region for every sample. Preserve focus on the native summary
    // and scrollable list while the text rows update without animation.
    status.textContent = labels[state] ?? (state === "duplicate"
      ? "尚无新样本 · 现有 " + points.length + " 条"
      : points.length + " 条 · Windows 系统计时（单处理器组）");
    if (details.hidden || !details.open || !points.length) {
      renderChart([]);
      list.replaceChildren();
      list.hidden = true;
      return;
    }
    renderChart(points);
    list.replaceChildren(...points.slice().reverse().map(point => {
      const item = document.createElement("li"), stamp = document.createElement("time");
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
    details.open = false;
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
    render(reducer.observe(data, Date.now(), ticket.started));
  }

  details.addEventListener("toggle", () => render(reducer.view()));
  new MutationObserver(changes => {
    if (comparisonOpen() || changes.some(record => record.oldValue === "true")) reset();
  }).observe(page, {attributes: true, attributeFilter: ["data-comparison-open"], attributeOldValue: true});

  return {lifetime, reset, sampleTicket, observe, expire: () => render(reducer.clear("expired"))};
})();
