(() => {
  const el = id => document.getElementById(id);
  const panel = el("app-priority-dialog"), menu = el("tools-menu");
  const list = el("priority-app"), status = el("app-priority-status"), read = el("read-app-priority");
  const readSets = el("read-app-default-cpu-sets"), readAffinity = el("read-app-hard-affinity");
  const reload = el("reload-priority-apps");
  const processButton = el("process-app-priority");
  const labels = new Map([["idle", "空闲"], ["below_normal", "低于正常"], ["normal", "正常"],
                          ["above_normal", "高于正常"], ["high", "高"], ["realtime", "实时"]]);
  const bridge = () => window.pywebview?.api;
  const locallyVisible = () => document.documentElement.dataset.mode === "pro" &&
    window.desktopVisible !== false && !document.hidden;
  const local = () => panel.open && locallyVisible();
  let generation = 0, currentView, scanning, activeTicket, blocked = false;
  let returnFocus, closeHandled = false;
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
  const affinityResult = addResult("app-hard-affinity-result", "硬亲和性（允许的逻辑处理器）");
  results.append(resultTitle, listResults);
  reload.after(results);

  const intro = panel.querySelector("p:not([id])");
  const readOnlyIntro = intro.textContent;
  const manual = document.createElement("section");
  manual.setAttribute("aria-labelledby", "app-priority-manual-title");
  const manualTitle = document.createElement("h3");
  manualTitle.id = "app-priority-manual-title";
  manualTitle.textContent = "手动调整进程优先级";
  const manualHelp = document.createElement("p");
  const manualStatus = document.createElement("p");
  manualStatus.id = "app-priority-manual-status";
  manualStatus.setAttribute("aria-live", "polite");
  function manualButton(id, label) {
    const button = document.createElement("button");
    button.type = "button";
    button.id = id;
    button.textContent = label;
    return button;
  }
  const lower = manualButton("lower-app-priority-locally", "调为低于正常");
  const restore = manualButton("restore-app-priority-locally", "恢复为正常");
  manual.append(manualTitle, manualHelp, lower, restore, manualStatus);
  results.after(manual);

  const affinity = document.createElement("section");
  affinity.hidden = true;
  affinity.setAttribute("aria-labelledby", "app-affinity-manual-title");
  const affinityTitle = document.createElement("h3");
  affinityTitle.id = "app-affinity-manual-title";
  affinityTitle.textContent = "限制进程可用的逻辑处理器";
  const affinityHelp = document.createElement("p");
  affinityHelp.textContent = "先读取硬亲和性，再取消勾选不允许使用的逻辑处理器。只修改所选进程掩码，不独占核心。离开或超时不会自动恢复。";
  const affinityChoices = document.createElement("fieldset");
  affinityChoices.className = "fields";
  const restrict = manualButton("restrict-app-hard-affinity-locally", "限制使用所选处理器");
  const restoreAffinity = manualButton("restore-app-hard-affinity-locally", "恢复原进程掩码");
  const affinityStatus = document.createElement("p");
  affinityStatus.id = "app-affinity-manual-status";
  affinityStatus.setAttribute("aria-live", "polite");
  affinity.append(affinityTitle, affinityHelp, affinityChoices, restrict, restoreAffinity, affinityStatus);
  manual.after(affinity);
  let affinityCapability = "read_only", originalNumbers, affinityInputs = [], affinityPresetProof, affinityPresetBound = false;
  let priorityPreset;
  let setsCapability = "read_only";
  const setsEditor = window.createLocalCpuSetsEditor?.(affinity, manualButton, updateManual,
                                                     loadCpuSets, runManual);

  let manualCapability = "read_only", adjustment, manualPending = 0, manualBlocked = false, readPending = false;
  const manualUnknown = "上次调整或句柄清理未确认。先核对该进程，再完全退出应用重开；不会自动重试或恢复。";
  const manualMessages = new Map([
    ["cancelled", "已取消，没有执行这次调整。"],
    ["applied", "已核对为低于正常。需要时可另行确认恢复。"],
    ["restored", "已核对为正常。"],
    ["applied_session_closed", "已核对为低于正常，但该窗口的调整会话已结束。不会自动恢复。"],
    ["changed_or_unavailable", "进程或优先级已变化，未继续调整。"],
    ["confirmation_unavailable", "无法显示确认窗口，没有执行这次调整。"],
    ["read_only", "当前版本只读，尚未开放优先级调整。"],
    ["expired", "本次扫描已过期。不会自动恢复，请先核对进程当前状态。"],
    ["unavailable", "当前无法确认此窗口适合调整。没有执行这次请求。"],
  ]);
  const affinityMessages = new Map([
    ["cancelled", "已取消，没有执行这次调整。若要另选处理器，请重新扫描。"],
    ["applied", "已核对所选进程掩码。需要时可另行确认恢复原掩码。"],
    ["restored", "已核对恢复原进程掩码。"],
    ["applied_session_closed", "已核对限制，但调整会话已结束。不会自动恢复。"],
    ["changed_or_unavailable", "进程、掩码或拓扑已变化，未继续调整。"],
    ["confirmation_unavailable", "无法显示确认窗口，没有执行这次调整。"],
    ["read_only", "当前版本只读，尚未开放调整。"],
    ["expired", "本次扫描已过期。不会自动恢复，请先核对进程当前状态。"],
    ["unavailable", "无法确认当前进程适合调整，未执行此请求。"],
  ]);
  const manualHazards = new Set(["restart_required", "write_unconfirmed", "cleanup_unconfirmed", "write_cleanup_unconfirmed"]);

  function manualAvailable() {
    const api = bridge();
    return manualCapability === "local_confirmation" &&
      typeof api?.lower_app_priority_locally === "function" &&
      typeof api?.restore_app_priority_locally === "function" &&
      typeof api?.leave_app_priority_adjustment === "function";
  }

  function affinityAvailable() {
    const api = bridge();
    return affinityCapability === "local_confirmation" &&
      typeof api?.restrict_app_hard_affinity_locally === "function" &&
      typeof api?.restore_app_hard_affinity_locally === "function" &&
      typeof api?.leave_app_priority_adjustment === "function";
  }

  function setsAvailable() {
    const api = bridge();
    return !!setsEditor && setsCapability === "local_confirmation" &&
      typeof api?.prepare_app_cpu_sets_locally === "function" &&
      typeof api?.set_app_cpu_sets_locally === "function" &&
      typeof api?.restore_app_cpu_sets_locally === "function" &&
      typeof api?.leave_app_priority_adjustment === "function";
  }

  async function loadCpuSets() {
    if (!local() || !setsAvailable() || setsEditor.prepare.disabled) return;
    const request = generation, view = currentView, selected = list.value;
    const current = () => local() && generation === request && view === currentView && selected === list.value;
    readPending = true;
    list.disabled = reload.disabled = read.disabled = readSets.disabled = readAffinity.disabled = true;
    setsEditor.preview(null);
    setsEditor.status.textContent = "正在核对可选 CPU Set…";
    updateManual();
    try {
      const reply = await bridge().prepare_app_cpu_sets_locally(view, Number(selected));
      if (reply?.reason === "cleanup_unconfirmed" || manualHazards.has(reply?.status)) { fenceManual(); return; }
      if (current()) setsEditor.status.textContent = setsEditor.preview(reply)
        ? "已核对，请选择；会在本机确认前重新核对。" : "不能核对这次可选范围，请重新扫描。";
    } catch {
      if (current()) setsEditor.status.textContent = "不能核对这次可选范围，请重新扫描。";
    } finally {
      if (current() && !blocked) {
        readPending = false;
        list.disabled = list.options.length < 2;
        reload.disabled = false;
        updateReadButtons();
      }
      updateManual();
    }
  }

  function showAffinityChoices(numbers) {
    affinityPresetProof = undefined;
    affinityPresetBound = false;
    originalNumbers = numbers;
    const legend = document.createElement("legend");
    legend.textContent = "当前允许的组 0 逻辑处理器";
    affinityInputs = (numbers ?? []).map(number => {
      const box = document.createElement("input");
      box.type = "checkbox";
      box.checked = true;
      box.value = String(number);
      const label = document.createElement("label");
      label.append(box, " 逻辑处理器 " + number);
      return {box, label};
    });
    affinityChoices.replaceChildren(legend, ...affinityInputs.map(item => item.label));
    affinityChoices.hidden = !numbers;
    updateManual();
  }
  function selectedAffinityNumbers() {
    return affinityInputs.filter(item => item.box.checked).map(item => Number(item.box.value));
  }
  affinityChoices.addEventListener("change", updateManual);

  function updateManual() {
    const available = manualAvailable();
    const blockedForNow = blocked || manualBlocked || manualPending > 0 || readPending ||
      !currentView || list.value === "" || list.selectedOptions[0]?.disabled || adjustment?.ended;
    lower.hidden = restore.hidden = !available;
    lower.disabled = !available || blockedForNow || adjustment?.applied === true || (!!adjustment && adjustment.kind !== "priority");
    restore.disabled = !available || blockedForNow || adjustment?.applied !== true || adjustment?.kind !== "priority";
    const writeAffinity = affinityAvailable();
    const selected = selectedAffinityNumbers();
    affinity.hidden = !writeAffinity;
    affinityChoices.disabled = !writeAffinity || blockedForNow || !!adjustment || affinityPresetBound;
    restrict.disabled = !writeAffinity || blockedForNow || (!!adjustment && adjustment.kind !== "affinity") ||
      adjustment?.applied === true || !originalNumbers || !selected.length || selected.length === originalNumbers.length;
    restoreAffinity.disabled = !writeAffinity || blockedForNow ||
      adjustment?.applied !== true || adjustment?.kind !== "affinity";
    setsEditor?.availability(setsAvailable(), blockedForNow, adjustment);
    intro.textContent = available
      ? readOnlyIntro + " 调整优先级是单独的操作。"
      : readOnlyIntro;
    manualHelp.textContent = available
      ? "仅调整所选窗口的进程，每次都需本机确认。离开或超时不会自动恢复。"
      : "当前版本只读，尚未开放优先级调整。";
    if (manualBlocked) {
      manualStatus.textContent = affinityStatus.textContent = manualUnknown;
      if (setsEditor) setsEditor.status.textContent = manualUnknown;
    }
  }

  function fenceManual() {
    manualBlocked = true;
    if (adjustment) adjustment.ended = true;
    updateManual();
  }

  function changeSelection() {
    const prior = adjustment;
    adjustment = undefined;
    if (!manualBlocked) {
      manualStatus.textContent = prior?.applied && prior.kind === "priority"
        ? "已离开上一窗口。不会自动恢复它的优先级。" : "";
      affinityStatus.textContent = prior?.applied && prior.kind === "affinity"
        ? "已离开上一窗口。不会自动恢复它的进程掩码。" : "";
      if (setsEditor) setsEditor.status.textContent = prior?.applied && prior.kind === "cpu_sets"
        ? "已离开上一窗口。不会自动恢复它的默认 CPU Set。" : "";
    }
    if (!prior || typeof bridge()?.leave_app_priority_adjustment !== "function") {
      updateManual();
      return;
    }
    manualPending++;
    updateManual();
    Promise.resolve().then(() => bridge().leave_app_priority_adjustment(prior.view, prior.index))
      .then(reply => { if (reply?.status !== "closed") fenceManual(); })
      .catch(fenceManual)
      .finally(() => { manualPending--; updateManual(); });
  }

  async function runManual(restoring, kind = "priority") {
    const hard = kind === "affinity", soft = kind === "cpu_sets";
    const button = soft ? (restoring ? setsEditor?.restore : setsEditor?.apply)
      : hard ? (restoring ? restoreAffinity : restrict) : (restoring ? restore : lower);
    if (!local() || !button || button.disabled) return;
    const chosen = soft && !restoring ? setsEditor.pendingChoice() : null;
    if (soft && !restoring && !chosen) return;
    const view = currentView, index = Number(list.value), request = generation;
    const binding = adjustment ??= {view, index, kind, applied:false, ended:false,
      original:hard ? [...originalNumbers] : undefined,
      selected:hard ? selectedAffinityNumbers() : undefined,
      preset:hard ? affinityPresetProof :
        kind === "priority" && priorityPreset?.view === view && priorityPreset?.index === index ? priorityPreset.proof : undefined,
      ...chosen};
    if (binding.view !== view || binding.index !== index || binding.kind !== kind) return;
    const feedback = soft ? setsEditor.status : hard ? affinityStatus : manualStatus;
    const value = soft ? setsResult : hard ? affinityResult : priorityResult;
    const messages = soft ? setsEditor.feedback : hard ? affinityMessages : manualMessages;
    const current = () => local() && generation === request && currentView === view && adjustment === binding;
    manualPending++;
    list.disabled = reload.disabled = read.disabled = readSets.disabled = readAffinity.disabled = true;
    updateManual();
    feedback.textContent = "等待本机确认…";
    try {
      const method = soft
        ? (restoring ? "restore_app_cpu_sets_locally" : "set_app_cpu_sets_locally")
        : hard ? (restoring ? "restore_app_hard_affinity_locally" : "restrict_app_hard_affinity_locally")
        : (restoring ? "restore_app_priority_locally" : "lower_app_priority_locally");
      const options = restoring ? [] : soft ? [binding.signature, binding.selected, ...(binding.preset ? [binding.preset] : [])]
        : hard ? [binding.original, binding.selected, ...(binding.preset ? [binding.preset] : [])]
          : (binding.preset ? [binding.preset] : []);
      const reply = await bridge()[method](view, index, ...options);
      if (manualHazards.has(reply?.status) || !messages.has(reply?.status)) { fenceManual(); return; }
      if (!current()) return;
      if ((reply.status === "applied" && restoring) || (reply.status === "restored" && !restoring)) {
        fenceManual();
        return;
      }
      feedback.textContent = messages.get(reply.status);
      if (reply.status === "applied" || reply.status === "restored" || reply.status === "applied_session_closed") {
        binding.applied = reply.status === "applied";
        binding.ended = !binding.applied;
        beginResult(value);
        const restored = reply.status === "restored";
        value.textContent = hard ? "组 0 · 逻辑处理器 " + (restored ? binding.original : binding.selected).join("、")
          : soft ? ((restored ? binding.original : binding.selected).length
            ? "组 0 · 逻辑处理器 " + (restored ? binding.original : binding.selected).join("、") : "未设置")
          : (restored ? "正常" : "低于正常");
      } else if (reply.status !== "cancelled") {
        if (binding.applied) value.textContent = "未知（请重新读取）";
        binding.ended = true;
      }
    } catch {
      if (current() && !results.hidden) value.textContent = "未知（请重新读取）";
      fenceManual(); // Unknown dispatch; never retry just because a reply was lost.
    } finally {
      manualPending--;
      if (current() && !blocked) {
        list.disabled = list.options.length < 2;
        reload.disabled = false;
        updateReadButtons();
      }
      updateManual();
    }
  }
  lower.addEventListener("click", () => runManual(false));
  restore.addEventListener("click", () => runManual(true));
  restrict.addEventListener("click", () => runManual(false, "affinity"));
  restoreAffinity.addEventListener("click", () => runManual(true, "affinity"));
  showAffinityChoices();

  function clearResults() {
    showAffinityChoices();
    setsEditor?.preview(null);
    results.hidden = true;
    priorityResult.textContent = setsResult.textContent = affinityResult.textContent = "";
  }

  function beginResult(target) {
    if (results.hidden) {
      priorityResult.textContent = typeof bridge()?.read_app_priority === "function" ? "未读取" : "当前连接不支持";
      setsResult.textContent = typeof bridge()?.read_app_default_cpu_sets === "function" ? "未读取" : "当前连接不支持";
      affinityResult.textContent = typeof bridge()?.read_app_hard_affinity === "function" ? "未读取" : "当前连接不支持";
      results.hidden = false;
    }
    target.textContent = "正在读取…";
  }

  function stop() {
    blocked = true;
    generation++;
    clearResults();
    updateManual();
    list.disabled = read.disabled = readSets.disabled = readAffinity.disabled = reload.disabled = true;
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
    adjustment = undefined;
    manualCapability = affinityCapability = setsCapability = "read_only";
    readPending = false;
    if (!manualBlocked) {
      manualStatus.textContent = affinityStatus.textContent = "";
      if (setsEditor) setsEditor.status.textContent = "";
    }
    updateManual();
    clearResults();
    list.replaceChildren();
    list.disabled = read.disabled = readSets.disabled = readAffinity.disabled = true;
    reload.disabled = blocked;
    status.textContent = blocked ? restart : "";
  }

  async function refresh() {
    reset();
    if (blocked) return;
    if (!local() || typeof bridge()?.list_priority_apps !== "function" ||
        typeof bridge()?.prepare_priority_scan !== "function") {
      status.textContent = "当前桌面连接不支持读取应用进程信息。";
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
      manualCapability = reply.manual_priority;
      affinityCapability = reply.manual_hard_affinity;
      setsCapability = reply.manual_cpu_sets;
      if ([manualCapability, affinityCapability, setsCapability].includes("restart_required")) fenceManual();
      updateManual();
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
    readPending = false;
    clearResults();
    changeSelection();
    updateReadButtons();
    updateManual();
    status.textContent = list.value === "" ? "请选择应用窗口。" : "已选择窗口，请点击要读取的项目。";
  });

  function updateReadButtons() {
    const missing = blocked || !currentView || list.value === "" || list.selectedOptions[0]?.disabled;
    read.disabled = missing || typeof bridge()?.read_app_priority !== "function";
    readSets.disabled = missing || typeof bridge()?.read_app_default_cpu_sets !== "function";
    readAffinity.disabled = missing || typeof bridge()?.read_app_hard_affinity !== "function";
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

  function describeAffinity(reply) {
    if (reply?.status === "unavailable") {
      if (reply.reason === "multiple_groups") return {
        message:"本机有多个处理器组。当前版本不显示范围不完整的硬亲和性结果。", value:"当前不支持多处理器组",
      };
      if (reply.reason === "unsupported_platform") return {
        message:"当前桌面环境不支持读取单组进程掩码。", value:"当前环境不支持",
      };
      return null;
    }
    const numbers = reply?.allowed_logical_processors, total = reply?.active_logical_processor_count;
    if (reply?.status !== "available" || reply.scope !== "single_group_process_mask" || reply.group_id !== 0 ||
        !Number.isInteger(total) || total < 1 || total > 64 ||
        !Array.isArray(numbers) || !numbers.length || numbers.length > total ||
        numbers.some((item, i) => !Number.isInteger(item) || item < 0 || item >= 64 || (i > 0 && item <= numbers[i - 1]))) return null;
    return {message:"已读取本次进程掩码。再次点击可刷新。", numbers,
            value:`组 0 · 逻辑处理器 ${numbers.join("、")}（允许 ${numbers.length} / ${total} 个）`};
  }

  async function readSelected(method, target, loading, unavailable, describe) {
    if (blocked || !local() || !currentView || list.value === "" || list.selectedOptions[0]?.disabled ||
        typeof bridge()?.[method] !== "function") return;
    const request = ++generation;
    const view = currentView, selection = list.value;
    const current = () => local() && generation === request && view === currentView && selection === list.value;
    status.textContent = loading;
    readPending = true;
    updateManual();
    beginResult(target);
    read.disabled = readSets.disabled = readAffinity.disabled = true;
    function show(outcome) {
      status.textContent = outcome?.message ?? unavailable;
      target.textContent = outcome?.value ?? "未知（未能核对）";
      if (target === affinityResult && !adjustment) showAffinityChoices(outcome?.numbers);
    }
    try {
      const reply = await bridge()[method](view, Number(selection));
      if (reply?.reason === "cleanup_unconfirmed") { stop(); return; }
      if (current()) show(describe(reply));
    } catch {
      if (current()) show(null);
    } finally {
      if (current()) {
        readPending = false;
        updateReadButtons();
        updateManual();
      }
    }
  }
  read.addEventListener("click", () => readSelected("read_app_priority", priorityResult, "正在读取优先级…",
    "优先级未知。窗口可能已关闭或无法读取，请重新扫描。",
    reply => reply?.status === "available" && labels.has(reply.priority)
      ? {message:"当前进程优先级：" + labels.get(reply.priority) + "。", value:labels.get(reply.priority)} : null));
  readSets.addEventListener("click", () => readSelected("read_app_default_cpu_sets", setsResult, "正在读取默认 CPU Set…",
    "默认 CPU Set 未知。窗口可能已关闭，或 Windows 未能提供可核对的配置。请重新扫描后再试。", describeSets));

  readAffinity.addEventListener("click", () => readSelected("read_app_hard_affinity", affinityResult, "正在读取硬亲和性…",
    "硬亲和性未能核对。窗口可能已关闭、受保护或权限不足，也可能是 CPU 拓扑已变化。可重新扫描后再读。", describeAffinity));

  const schedulingPresets = window.attachSchedulingPresets?.({
    dialog: panel, anchor: panel.querySelector("form[method=dialog]"), api: bridge, visible: local,
    selection: () => !blocked && !manualPending && !readPending && currentView && list.value !== "" &&
      !list.selectedOptions[0]?.disabled ? {view: currentView, index: Number(list.value), generation} : null,
    focusPriority: (proof) => {
      if (lower.hidden || lower.disabled || !currentView || list.value === "") return false;
      priorityPreset = {view:currentView,index:Number(list.value),proof};
      manualStatus.textContent = "已载入优先级预设，尚未调整进程；需点击操作并本机确认。";
      lower.focus();
      return true;
    },
    loadCpuSetsChoice: (reply, subset, proof, bound) => {
      if (!setsAvailable() || blocked || manualBlocked || manualPending || readPending || adjustment ||
          !local() || !currentView || list.value === "" || list.selectedOptions[0]?.disabled ||
          !setsEditor.loadPreset(reply, subset, proof, bound)) return false;
      setsEditor.status.textContent = "已载入预设默认 CPU Set，尚未调整进程；需点击应用并本机确认。";
      updateManual();
      setsEditor.apply.focus();
      return true;
    },
    loadAffinityChoice: (allowed, subset, proof, bound) => {
      if (!affinityAvailable() || blocked || manualBlocked || manualPending || readPending || adjustment ||
          !local() || !currentView || list.value === "" || list.selectedOptions[0]?.disabled ||
          subset.length >= allowed.length || subset.some(n => !allowed.includes(n))) return false;
      showAffinityChoices(allowed);
      affinityPresetProof = proof;
      affinityPresetBound = bound === true;
      for (const {box} of affinityInputs) box.checked = subset.includes(Number(box.value));
      affinityStatus.textContent = affinityPresetBound
        ? "已载入此程序的绑定规则。点击应用后，本机将再次核对并确认；要另选，请重新读取硬亲和性。"
        : "已载入预设的逻辑处理器，可编辑。应用仍需单独点击并在本机确认。";
      updateManual();
      restrict.focus();
      return true;
    },
  });
  // The composition owner invokes the same native inspector round as a
  // manual preset. Adopt only its verified receipt, so the existing restore
  // controls and selection/close lifecycle remain authoritative.
  async function runCombination(context, operation) {
    if (!local() || blocked || manualBlocked || manualPending || readPending || adjustment ||
        context.view !== currentView || context.index !== Number(list.value) || context.generation !== generation)
      return {status:"not_executed",power:"not_executed",cpu:"not_executed"};
    const current = () => local() && context.view === currentView && context.index === Number(list.value) &&
      context.generation === generation;
    manualPending++;
    list.disabled = reload.disabled = read.disabled = readSets.disabled = readAffinity.disabled = true;
    updateManual();
    try {
      const reply = await operation();
      if (manualHazards.has(reply?.cpu) || reply?.status === "unconfirmed" && !reply?.cpu) fenceManual();
      if (current() && reply?.cpu === "applied" && reply.view === currentView && reply.index === Number(list.value)) {
        const kind=reply.kind, hard=kind==="affinity", soft=kind==="cpu_sets";
        if ((!hard&&!soft&&kind!=="priority") || !Array.isArray(reply.original) || !Array.isArray(reply.selected)) {
          fenceManual();
          return {status:"unconfirmed",power:reply.power,cpu:"write_unconfirmed"};
        }
        adjustment={view:currentView,index:reply.index,kind,applied:true,ended:false,
                    original:reply.original,selected:reply.selected};
        const value=soft?setsResult:hard?affinityResult:priorityResult;
        const feedback=soft?setsEditor.status:hard?affinityStatus:manualStatus;
        feedback.textContent="组合中的 CPU 设置已确认；可在本窗口单独确认恢复。";
        beginResult(value);
        value.textContent=hard||soft?"组 0 · 逻辑处理器 "+reply.selected.join("、"):"低于正常";
      }
      return reply;
    } catch {
      fenceManual();
      return {status:"unconfirmed"};
    } finally {
      manualPending--;
      if(current()&&!blocked){list.disabled=list.options.length<2;reload.disabled=false;updateReadButtons();}
      updateManual();
    }
  }
  const combinations = window.attachPerformanceCombinations?.({
    dialog:panel, anchor:panel.querySelector("form[method=dialog]"), api:bridge, visible:local,
    selection:()=>!blocked&&!manualPending&&!readPending&&!adjustment&&currentView&&list.value!==""&&
      !list.selectedOptions[0]?.disabled?{view:currentView,index:Number(list.value),generation}:null,
    runCombination,
  });
  list.addEventListener("change", () => { priorityPreset = undefined; schedulingPresets?.invalidate(); combinations?.invalidate(); });
  reload.addEventListener("click", () => { schedulingPresets?.invalidate(true); combinations?.invalidate(); refresh(); });
  function open(fromMenu) {
    if (!locallyVisible() || panel.open) return;
    if (fromMenu ? !menu.open : document.querySelector("dialog[open]")) return;
    returnFocus = fromMenu ? el("more-tools") : processButton;
    if (fromMenu) menu.close();
    closeHandled = false;
    panel.showModal();
    schedulingPresets?.refreshCapability();
    combinations?.refreshCapability();
    el("app-priority-title").focus();
    refresh();
  }
  el("show-app-priority").addEventListener("click", () => open(true));
  processButton.addEventListener("click", () => open(false));
  function finishClose() {
    if (closeHandled) return;
    closeHandled = true;
    reset();
    if (panel.open) panel.close();
    if (locallyVisible() && returnFocus?.getClientRects().length) returnFocus.focus();
  }
  // Native dialog close events arrive later than loss of visibility and
  // focus restoration. Invalidate pending reads and clear their results
  // before dismissing the dialog, including its Escape and close button.
  panel.addEventListener("cancel", event => { event.preventDefault(); finishClose(); });
  panel.querySelector("form[method=dialog]").addEventListener("submit", event => {
    event.preventDefault();
    finishClose();
  });
  panel.addEventListener("close", () => { if (!panel.open) finishClose(); });
  function closeIfUnavailable() {
    if (panel.open && !local()) finishClose();
  }
  document.addEventListener("visibilitychange", closeIfUnavailable);
  window.addEventListener("ppm-desktop-visibility", closeIfUnavailable);
  new MutationObserver(closeIfUnavailable).observe(document.documentElement,
    {attributes: true, attributeFilter: ["data-mode"]});
})();
