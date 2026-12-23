(() => {
  const el = id => document.getElementById(id);
  const panel = el("app-priority-dialog"), menu = el("tools-menu");
  const list = el("priority-app"), status = el("app-priority-status"), read = el("read-app-priority");
  const readSets = el("read-app-default-cpu-sets");
  const reload = el("reload-priority-apps");
  const processButton = el("process-app-priority");
  const labels = new Map([["idle", "空闲"], ["below_normal", "低于正常"], ["normal", "正常"],
                          ["above_normal", "高于正常"], ["high", "高"], ["realtime", "实时"]]);
  const bridge = () => window.pywebview?.api;
  const local = () => panel.open && document.documentElement.dataset.mode === "pro" && window.desktopVisible !== false;
  let generation = 0, currentView, scanning, activeTicket, blocked = false;
  let returnFocus;
  const restart = "无法确认上次操作已结束。请完全退出应用后重开。";

  const results = document.createElement("section");
  results.id = "app-priority-results";
  results.hidden = true;
  results.setAttribute("aria-labelledby", "app-priority-results-title");
  const resultTitle = document.createElement("h3");
  resultTitle.id = "app-priority-results-title";
  resultTitle.textContent = "所选窗口的最近读取（非实时）";
  const listResults = document.createElement("dl");
  function addResult(id, title) {
    const label = document.createElement("dt");
    label.textContent = title;
    const value = document.createElement("dd");
    value.id = id;
    value.style.marginInlineStart = "0";
    value.style.overflowWrap = "anywhere";
    listResults.append(label, value);
    return value;
  }
  const priorityResult = addResult("app-priority-result", "进程优先级");
  const setsResult = addResult("app-default-cpu-sets-result", "默认 CPU Set");
  results.append(resultTitle, listResults);
  reload.after(results);

  function clearResults() {
    results.hidden = true;
    priorityResult.textContent = setsResult.textContent = "";
  }

  function beginResult(target) {
    if (results.hidden) {
      priorityResult.textContent = typeof bridge()?.read_app_priority === "function" ? "未读取" : "当前连接不支持";
      setsResult.textContent = typeof bridge()?.read_app_default_cpu_sets === "function" ? "未读取" : "当前连接不支持";
      results.hidden = false;
    }
    target.textContent = "正在读取…";
  }

  function stop() {
    blocked = true;
    generation++;
    clearResults();
    list.disabled = read.disabled = readSets.disabled = reload.disabled = true;
    status.textContent = restart;
  }

  function release(view) {
    if (typeof view === "string") bridge()?.close_priority_view?.(view)?.then(reply => {
      if (reply?.reason === "cleanup_unconfirmed") stop();
    }).catch(stop);
  }

  function cancel(ticket) {
    if (typeof ticket === "string") bridge()?.cancel_priority_scan?.(ticket)?.catch(stop);
  }

  function reset() {
    generation++;
    release(currentView);
    cancel(activeTicket);
    activeTicket = undefined;
    currentView = undefined;
    clearResults();
    list.replaceChildren();
    list.disabled = read.disabled = readSets.disabled = true;
    reload.disabled = blocked;
    status.textContent = blocked ? restart : "";
  }

  async function refresh() {
    reset();
    if (blocked) return;
    if (!local() || typeof bridge()?.list_priority_apps !== "function" ||
        typeof bridge()?.prepare_priority_scan !== "function") {
      status.textContent = "当前桌面连接不支持读取应用优先级。";
      return;
    }
    const request = generation;
    reload.disabled = true;
    status.textContent = scanning ? "等待上次扫描结束。若一直未完成，请完全退出应用后重开。" : "正在扫描可见窗口…";
    // Serialize host admissions, not just paints. Starting B before A has
    // replied would let a delayed A replace B's native view after reopen.
    const work = Promise.resolve(scanning).catch(stop).then(async () => {
      if (blocked || request !== generation || !local()) return null;
      status.textContent = "正在扫描可见窗口…";
      const prepared = await bridge().prepare_priority_scan();
      if (prepared?.reason === "cleanup_unconfirmed") { stop(); return null; }
      if (blocked || request !== generation || !local()) { cancel(prepared?.ticket); return null; }
      if (prepared?.status !== "ready" || typeof prepared.ticket !== "string") return null;
      const ticket = activeTicket = prepared.ticket;
      try {
        return await bridge().list_priority_apps(ticket);
      } catch (error) {
        cancel(ticket);
        throw error;
      } finally {
        if (activeTicket === ticket) activeTicket = undefined;
      }
    });
    scanning = work;
    try {
      const reply = await work;
      if (reply?.reason === "cleanup_unconfirmed") { stop(); return; }
      if (request !== generation || !local()) { release(reply?.view); return; }
      if (reply?.status !== "ready" || typeof reply.view !== "string" || !Array.isArray(reply.choices)) {
        release(reply?.view);
        status.textContent = "暂时无法扫描可见窗口。";
        return;
      }
      currentView = reply.view;
      list.append(new Option("请选择应用窗口", ""));
      for (const item of reply.choices) {
        if (!Number.isSafeInteger(item?.index) || item.index < 0 || typeof item.name !== "string" ||
            typeof item.title !== "string") continue;
        const option = new Option(`${list.options.length}. ${item.title} (${item.name})${item.readable === true ? "" : " · 无法读取"}`, item.index);
        option.disabled = item.readable !== true;
        list.append(option);
      }
      list.disabled = list.options.length < 2;
      status.textContent = list.disabled ? "没有可列出的应用窗口。" : "选择窗口后，再点击读取。编号仅用于区分本次扫描结果。";
      if (reply.choices.length === reply.limit) status.textContent += "仅列出首批窗口。";
    } catch {
      // A rejected JS reply does not prove native admission never occurred.
      // No new work may be sent from this renderer until app exit.
      stop();
    } finally {
      if (scanning === work) scanning = undefined;
      if (!blocked && request === generation && local()) reload.disabled = false;
    }
  }

  list.addEventListener("change", () => {
    generation++;
    clearResults();
    updateReadButtons();
    status.textContent = list.value === "" ? "请选择应用窗口。" : "已选择窗口，请点击要读取的项目。";
  });

  function updateReadButtons() {
    const missing = blocked || !currentView || list.value === "" || list.selectedOptions[0]?.disabled;
    read.disabled = missing || typeof bridge()?.read_app_priority !== "function";
    readSets.disabled = missing || typeof bridge()?.read_app_default_cpu_sets !== "function";
  }

  function describeSets(reply) {
    if (reply?.status !== "available" || !Array.isArray(reply.coordinates)) return null;
    if (reply.selection === "unselected" && !reply.coordinates.length) {
      return {message:"本次读取：此进程未设置默认 CPU Set。", value:"未设置"};
    }
    if (reply.selection !== "selected" || !reply.coordinates.length || reply.coordinates.length > 4096) return null;
    const shown = reply.coordinates.map(item =>
      Number.isInteger(item?.group_id) && item.group_id >= 0 && item.group_id <= 65535 &&
      Number.isInteger(item?.processor_number) && item.processor_number >= 0 && item.processor_number < 64
        ? `组 ${item.group_id} · 逻辑处理器 ${item.processor_number}` : null);
    if (shown.includes(null) || new Set(shown).size !== shown.length) return null;
    const value = shown.join("；");
    return {message:"本次读取的默认 CPU Set：" + value + "。", value};
  }

  async function readSelected(method, target, loading, unavailable, describe) {
    if (blocked || !local() || !currentView || list.value === "" || list.selectedOptions[0]?.disabled ||
        typeof bridge()?.[method] !== "function") return;
    const request = ++generation;
    const view = currentView, selection = list.value;
    const current = () => local() && generation === request && view === currentView && selection === list.value;
    status.textContent = loading;
    beginResult(target);
    read.disabled = readSets.disabled = true;
    function show(outcome) {
      status.textContent = outcome?.message ?? unavailable;
      target.textContent = outcome?.value ?? "未知（未能核对）";
    }
    try {
      const reply = await bridge()[method](view, Number(selection));
      if (reply?.reason === "cleanup_unconfirmed") { stop(); return; }
      if (current()) show(describe(reply));
    } catch {
      if (current()) show(null);
    } finally {
      if (current()) updateReadButtons();
    }
  }
  read.addEventListener("click", () => readSelected("read_app_priority", priorityResult, "正在读取优先级…",
    "优先级未知。窗口可能已关闭或无法读取，请重新扫描。",
    reply => reply?.status === "available" && labels.has(reply.priority)
      ? {message:"当前进程优先级：" + labels.get(reply.priority) + "。", value:labels.get(reply.priority)} : null));
  readSets.addEventListener("click", () => readSelected("read_app_default_cpu_sets", setsResult, "正在读取默认 CPU Set…",
    "默认 CPU Set 未知。窗口可能已关闭，或 Windows 未能提供可核对的配置。请重新扫描后再试。", describeSets));

  reload.addEventListener("click", refresh);
  function open(fromMenu) {
    if (document.documentElement.dataset.mode !== "pro" || window.desktopVisible === false || panel.open) return;
    if (fromMenu ? !menu.open : document.querySelector("dialog[open]")) return;
    returnFocus = fromMenu ? el("more-tools") : processButton;
    if (fromMenu) menu.close();
    panel.showModal();
    el("app-priority-title").focus();
    refresh();
  }
  el("show-app-priority").addEventListener("click", () => open(true));
  processButton.addEventListener("click", () => open(false));
  panel.addEventListener("close", () => {
    if (panel.open) return;
    reset();
    if (document.documentElement.dataset.mode === "pro" && returnFocus?.getClientRects().length) returnFocus.focus();
  });
  function closeIfUnavailable() {
    if (panel.open && !local()) { panel.close(); reset(); }
  }
  window.addEventListener("ppm-desktop-visibility", closeIfUnavailable);
  new MutationObserver(closeIfUnavailable).observe(document.documentElement,
    {attributes: true, attributeFilter: ["data-mode"]});
})();
