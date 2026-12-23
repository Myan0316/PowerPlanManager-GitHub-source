// Desktop-only, explicit reads of a limited Windows log view. Never polls.
(() => {
  const byId = id => document.getElementById(id);
  const start = byId("open-sleep-wake-timeline");
  const dialog = byId("sleep-wake-timeline");
  const title = byId("sleep-wake-title");
  const status = byId("sleep-wake-status");
  const list = byId("sleep-wake-records");
  const reload = byId("reload-sleep-wake-timeline");
  const WINDOW = 7 * 24 * 60 * 60 * 1000;
  const events = new Map([
    ["enter_sleep", "进入睡眠"],
    ["resume_sleep", "从睡眠恢复"],
    ["enter_modern_standby", "进入现代待机"],
    ["leave_modern_standby", "退出现代待机"],
    ["observe_wake", "系统记录唤醒"],
  ]);
  const messages = new Map([
    ["unsupported_platform", "此功能需要 Windows。"],
    ["log_unavailable", "当前设备未提供所需的 Windows 系统日志。"],
    ["permission_denied", "当前权限无法读取 Windows 系统日志，未请求提升权限。"],
    ["timeout", "等待 Windows 日志超时。可以重新读取。"],
    ["cleanup_unconfirmed", "Windows 日志读取未正常结束，未显示记录。"],
    ["invalid_observation_time", "无法核对系统时间，未显示记录。"],
    ["unverified_records", "Windows 有记录，但无法核对本次返回的记录。"],
    ["view_unavailable", "当前视图的读取已失效，请重新打开。"],
  ]);
  const failure = "暂时无法读取睡眠和唤醒记录。";
  let generation = 0;
  let loading = false;

  function current() {
    return document.documentElement.dataset.mode === "pro" && !document.hidden && window.desktopVisible !== false;
  }

  function clear() {
    generation++;
    loading = false;
    reload.removeAttribute("aria-disabled");
    list.replaceChildren();
    list.hidden = true;
    status.textContent = "";
  }

  function draw(snapshot) {
    const timestamp = x => Number.isSafeInteger(x) && x >= 0 && x <= 253402300799999;
    if (snapshot?.schema_version !== 1 || snapshot.source !== "windows.event_log.system" ||
        snapshot.window_ms !== WINDOW || typeof snapshot.limited !== "boolean" ||
        !Array.isArray(snapshot.records) || snapshot.records.length > 12) {
      status.textContent = failure;
      return;
    }
    const rows = snapshot.records;
    if (snapshot.status === "unavailable" && !rows.length) {
      status.textContent = messages.get(snapshot.reason) ?? failure;
      return;
    }
    if (!timestamp(snapshot.observed_at_ms) || !rows.every((row, i) =>
      row && events.has(row.kind) && timestamp(row.logged_at_ms) &&
      row.logged_at_ms <= snapshot.observed_at_ms && row.logged_at_ms >= snapshot.observed_at_ms - WINDOW &&
      (i === 0 || row.logged_at_ms <= rows[i - 1].logged_at_ms) &&
      (row.kind === "observe_wake" ? ["unknown", "reported_timer"].includes(row.wake_source) : row.wake_source === null))) {
      status.textContent = failure;
      return;
    }
    if (snapshot.status === "empty" && !rows.length && !snapshot.limited) {
      status.textContent = "近 7 天未找到匹配日志。不代表设备未睡眠或不支持睡眠。";
      return;
    }
    if (!["available", "partial"].includes(snapshot.status) || !rows.length) {
      status.textContent = failure;
      return;
    }
    status.textContent = (snapshot.status === "partial" ? "部分日志无法核对。" : "") +
      `已读取 ${rows.length} 条记录。` + (snapshot.limited ? "还有匹配记录未显示。" : "");
    for (const row of rows) {
      const item = document.createElement("li");
      const time = document.createElement("time");
      const stamp = new Date(row.logged_at_ms);
      time.dateTime = stamp.toISOString();
      time.textContent = stamp.toLocaleString();
      const detail = row.wake_source === "reported_timer" ? " · Windows 报告：唤醒定时器"
        : row.wake_source === "unknown" ? " · 唤醒来源未知" : "";
      item.append(time, document.createTextNode(" · " + events.get(row.kind) + detail));
      list.append(item);
    }
    list.hidden = false;
  }

  async function read() {
    if (loading || !dialog.open || !current()) return;
    clear();
    const bridge = window.pywebview?.api;
    if (typeof bridge?.get_sleep_wake_timeline_locally !== "function") {
      status.textContent = "当前桌面连接不能读取历史。仍可使用“浏览诊断信息”。";
      return;
    }
    const request = generation;
    loading = true;
    reload.setAttribute("aria-disabled", "true");
    status.textContent = "正在读取 Windows 系统日志…";
    const presenting = () => request === generation && dialog.open && current();
    try {
      const snapshot = await bridge.get_sleep_wake_timeline_locally();
      if (presenting()) draw(snapshot);
    } catch {
      if (presenting()) status.textContent = failure;
    } finally {
      if (request === generation) {
        loading = false;
        reload.removeAttribute("aria-disabled");
      }
    }
  }

  start.addEventListener("click", () => {
    if (!current() || !start.getClientRects().length || document.querySelector("dialog[open]")) return;
    clear();
    dialog.showModal();
    title.focus();
    read();
  });
  reload.addEventListener("click", read);
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    clear();
    if (current() && start.getClientRects().length) start.focus();
  });
  function closeIfUnavailable() {
    if (!dialog.open || current()) return;
    clear();
    dialog.close();
  }
  document.addEventListener("visibilitychange", closeIfUnavailable);
  window.addEventListener("ppm-desktop-visibility", closeIfUnavailable);
  new MutationObserver(closeIfUnavailable).observe(document.documentElement,
    {attributes: true, attributeFilter: ["data-mode"]});
})();
