// The two workspaces project the same plan list, rule status and editor session.
// No power operation is initiated by a layout change or selection.
window.workspace = (() => {
  const root = document.documentElement;
  const find = id => plans.find(plan => plan.id === id);
  const active = () => planStatus === "ready" ? plans.find(plan => plan.active) : null;
  const text = error => error?.message || String(error);
  const narrow = matchMedia("(max-width: 719px)");
  const shortDaily = matchMedia("(max-height: 520px)");
  const routeMotion = matchMedia("(prefers-reduced-motion: no-preference) and (forced-colors: none)");
  const routePages = {normal:"normal-view", overview:"pro-overview", tasks:"pro-tasks", plans:"pro-view",
    editor:"editor-view", monitor:"monitor-view", rules:"pro-rules", processes:"pro-processes", hardware:"pro-hardware"};
  let visiblePage;
  let home = {};
  let statusSequence = 0;
  let screen = "overview";
  let changingMode = false;
  let scenario;
  let presetSelection;
  let scenarioOutcome;
  let scenarioRecheck = false;
  let previewSequence = 0;
  let previewQueue = Promise.resolve();
  let visibleRefresh = false;
  let pendingTool;
  let checkingFocus = false;
  let monitorReturn;
  let editorReturn;

  function placeAssistant() {
    const assistant = el("draft-assistant");
    const normal = root.dataset.mode === "normal";
    const overview = !normal && screen === "overview";
    const assistantSlot = el(overview ? "overview-assistant-slot" :
      normal && !shortDaily.matches ? "normal-assistant-slot" : "global-utility");
    const label = overview ? "预览参数改动" : "辅助定制";
    if (assistant.textContent !== label) assistant.textContent = label;
    if (assistant.parentElement !== assistantSlot) {
      const focused = assistant === document.activeElement;
      assistantSlot.prepend(assistant);
      if (focused && assistant.getClientRects().length) assistant.focus();
    }
  }

  function syncNavIndicator() {
    const nav = el("workspace-nav");
    if (!nav || nav.hidden || matchMedia("(max-width: 840px)").matches) return;
    let ind = nav.querySelector(".nav-indicator");
    if (!ind) {
      ind = document.createElement("span");
      ind.className = "nav-indicator";
      ind.setAttribute("aria-hidden", "true");
      nav.prepend(ind);
      nav.classList.add("has-indicator");
    }
    const activeBtn = nav.querySelector('button[aria-current="page"]');
    if (!activeBtn || !activeBtn.offsetHeight) {
      ind.classList.remove("ready");
      return;
    }
    ind.style.height = activeBtn.offsetHeight + "px";
    ind.style.transform = `translateY(${activeBtn.offsetTop}px)`;
    ind.classList.add("ready");
  }

  // Batch layout reads after all route changes, including resize bursts.
  let indicatorFrame;
  function scheduleIndicators() {
    if (indicatorFrame) return;
    indicatorFrame = requestAnimationFrame(() => {
      indicatorFrame = null;
      if (root.dataset.mode !== "pro") return;
      syncNavIndicator();
      if (screen === "plans") window.syncPlansIndicator?.();
    });
  }

  function layout(animateRoute = true) {
    const pro = root.dataset.mode === "pro";
    const route = pro ? screen : "normal";
    placeAssistant();
    const settings = el("settings-button");
    const utility = el("global-utility");
    if (settings && utility && settings.parentElement !== utility) utility.append(settings);
    const statusBar = el("workspace-status");
    const mainSlot = el("normal-view").parentElement;
    if (statusBar && mainSlot && statusBar.parentElement !== mainSlot) mainSlot.append(statusBar);
    const title = {overview:"概览", tasks:"高级任务", plans:"电源计划", editor:"电源计划 / 高级设置", monitor:"实时监控",
      rules:"应用规则", processes:"进程核心分配", hardware:"硬件信息"}[screen];
    el("professional-breadcrumb").textContent = title ? "专业模式 / " + title : "";
    el("workspace-nav").hidden = !pro;
    for (const [name, page] of Object.entries(routePages)) el(page).hidden = route !== name;
    for (const button of el("workspace-nav").querySelectorAll("[data-workspace]")) {
      const route = screen === "editor" ? "plans" : screen === "tasks" ? "overview" : screen;
      if (button.dataset.workspace === route) button.setAttribute("aria-current", "page");
      else button.removeAttribute("aria-current");
    }
    if (!narrow.matches) el("pro-view").dataset.pane = "detail";
    root.dataset.screen = route;
    // The route is already live. Motion is paint-only and never gates navigation or sampling.
    const nextPage = el(routePages[route]);
    if (nextPage !== visiblePage) {
      visiblePage?.classList.remove("workspace-route-entering");
      if (visiblePage && animateRoute && routeMotion.matches) {
        nextPage.classList.add("workspace-route-entering");
      }
      visiblePage = nextPage;
    }
    scheduleIndicators();
    syncMonitor();
    window.hardwareInventoryView?.sync();
  }

  async function mode(value, persist = true, resume = true) {
    if (persist && (working || busy || changingMode)) return;
    const previous = root.dataset.mode === "pro" ? "pro" : "normal";
    const next = value === "pro" ? "pro" : "normal";
    const entry = persist && next === "pro" && previous === "normal";
    if (persist && next === previous) return;
    parameterEditor.remember();
    cancelPreview(false);
    if (screen === "monitor") screen = "plans";
    if (!resume) screen = "plans";
    if (persist) changingMode = true;
    const applyMode = (target, animate) => {
      root.dataset.mode = target;
      for (const name of ["normal", "pro"]) {
        el("mode-" + name).setAttribute("aria-pressed", String(name === target));
      }
      layout(animate);
      if (target === "pro") {
        renderArtwork(find(selected));
        if (screen === "editor") parameterEditor.resume();
      }
      renderStatus();
    };
    try {
      applyMode(next, persist);
      let grant;
      if (persist && api?.set_workspace) {
        grant = await api.set_workspace(next);
        appearance.Workspace = next;
        parameterEditor.showGrant(grant);
      }
      if (entry && grant?.available && grant.policy === "onEntry" && !grant.expires) {
        el("entry-authorization").showModal();
      }
    } catch (error) {
      applyMode(previous, false);
      el("message").textContent = "切换模式失败。" + text(error);
    } finally {
      changingMode = false;
      renderStatus();
    }
  }

  function monitorVisible() {
    return root.dataset.mode === "pro" && !el("monitor-view").hidden;
  }

  function openWorkspace(next, trigger) {
    if (root.dataset.mode !== "pro" || working || changingMode || document.querySelector("dialog[open]")) return;
    if (next === "monitor" && !api?.hardware_status) return;
    if (screen === next) return;
    if (screen === "editor") parameterEditor.remember();
    if (next === "monitor") {
      monitorReturn = {screen, trigger};
      el("back-monitor").textContent = screen === "plans" ? "‹ 返回计划" : "‹ 返回上一页";
    }
    if (next === "plans") {
      showDetail(false);
      el(narrow.matches ? "browse-plans" : "filter-plans").focus();
      return;
    }
    screen = next;
    layout();
    renderStatus();
    const id = {overview: "pro-overview-title", tasks: "pro-tasks-title", rules: "pro-rules-title", processes: "pro-processes-title",
                monitor: "monitor-title", hardware:"pro-hardware-title"}[next];
    if (id) el(id).focus();
  }

  function backFromMonitor() {
    const previous = monitorReturn;
    monitorReturn = null;
    if (previous?.screen === "editor") parameterEditor.resume();
    else if (previous?.screen && previous.screen !== "plans") {
      screen = previous.screen;
      layout();
      renderStatus();
    } else showDetail(false);
    if (previous?.trigger?.getClientRects().length) previous.trigger.focus();
    else el("workspace-nav").querySelector('[data-workspace="monitor"]').focus();
  }

  function showEditor(resume = false) {
    if (!resume) editorReturn = screen === "tasks" ? "tasks" : undefined;
    screen = "editor";
    layout();
    renderStatus();
  }

  function showDetail(focus = true) {
    screen = "plans";
    el("pro-view").dataset.pane = "detail";
    layout();
    renderStatus();
    if (narrow.matches && focus) el("browse-plans").focus();
  }

  function backFromEditor() {
    if (editorReturn !== "tasks") {
      showDetail(false);
      return false;
    }
    editorReturn = undefined;
    screen = "tasks";
    layout();
    renderStatus();
    const opener = el("task-open-editor");
    (opener.disabled ? el("pro-tasks-title") : opener).focus();
    return true;
  }

  async function continueEditing() {
    const pages = parameters.dirtyPages();
    if (!pages.length) return;
    const current = parameterEditor.current();
    if (root.dataset.mode === "normal") await mode("pro", true, false);
    if (root.dataset.mode !== "pro") return;
    if (pages.length === 1) return parameterEditor.open(pages[0]);
    const body = openPanel("选择要继续编辑的计划");
    for (const page of pages) {
      const b = element("button", page.name + " · " + page.drafts.size + " 项 · " +
        (page.deleted ? "计划已删除" : page.id.slice(0, 8)));
      b.onclick = () => { el("panel").close(); parameterEditor.open(page); };
      body.append(b);
      if (current === page) b.focus();
    }
  }

  function setPrevious(button, target, action, label) {
    button.hidden = !action;
    button.disabled = busy || working || !active() || home.unknown || !target;
    button.textContent = action ? label + (target ? " · " + target.name : " · 目标不可用") : "";
    button.title = button.textContent;
    button.onclick = action;
  }

  function reason() {
    const state = home.status;
    if (!active()) return "请刷新并核对系统状态";
    if (state?.overridden) return state.skipped ? "已按规则恢复，本轮跳过" : "本轮让位，保留你的选择";
    if (state?.engaged && state.target === active().id) {
      return state.switched ? "由 " + state.process + " 触发" : "匹配前已在目标计划";
    }
    return home.previous?.from === active().id ? "本次手动启用" : "Windows 当前选择";
  }

  function renderPowerStatus() {
    // This is a one-shot observation from the existing home refresh, not a
    // live monitor or evidence that a plan or rule changed.
    const status = home.powerStatus;
    const valid = status && [true, false, null].includes(status.battery_present);
    const source = valid && status.source === "ac" ? "接通电源" :
      valid && status.source === "battery" && status.battery_present === true ? "使用电池" : null;
    const label = source || (status === undefined ? "供电未读取" : "供电无法确认");
    const reading = source && source + (status.battery_present === false ? "；未检测到电池。" : "。");
    const title = reading ? "最近一次刷新：" + reading : label;
    for (const id of ["current-supply", "overview-supply", "task-live-supply"]) {
      const node = el(id);
      node.textContent = label;
      node.title = title;
    }
    const detail = el("detail-supply");
    if (detail) detail.textContent = reading ? "供电（最近一次刷新）：" + reading : label;
  }

  function renderStatus() {
    const current = active();
    const state = home.status || {};
    el("refresh").disabled = working || busy || !api;
    el("settings-button").disabled = working || changingMode || !api?.operation;
    const unknown = home.unknown || !!parameters.pending();
    el("manage-plan").disabled = !find(selected) || busy || working || !current;
    el("more-tools").disabled = !api || busy || working;
    el("show-monitor").disabled = !api?.hardware_status || working;
    for (const button of document.querySelectorAll('[data-workspace="monitor"]')) {
      button.disabled = !api?.hardware_status || working || changingMode;
    }
    for (const button of document.querySelectorAll('[data-workspace]:not([data-workspace="monitor"])')) {
      button.disabled = working || changingMode;
    }
    el("open-rule-history").disabled = working || busy || !api;
    parameterEditor.status();
    if (home.unknown && el("reveal")) el("reveal").disabled = el("restore-visibility").disabled = true;
    const verified = !!current && !unknown;
    const currentName = verified ? current.name : unknown ? "当前计划未确认" :
      planStatus === "loading" ? "正在核对…" : "无法确认";
    const currentReason = verified ? reason() : "请刷新并核对系统状态";
    renderPowerStatus();
    const powerSide = home.powerStatus?.source === "battery" && home.powerStatus.battery_present === true ? "dc" :
      home.powerStatus?.source === "ac" ? "ac" : null;
    el("current").dataset.verified = String(verified);
    const statusChip = el("professional-header-plan");
    statusChip.textContent = verified ? current.name + " · 当前启用" : "当前计划待核对";
    statusChip.dataset.verified = String(verified);
    statusChip.title = statusChip.textContent;
    el("task-live-plan").textContent = verified ? current.name : "当前计划待核对";
    const editorPlan = planStatus === "ready" && find(selected);
    el("task-edit-plan").textContent = editorPlan ? "所选计划：" + editorPlan.name : "没有已核对的计划";
    el("task-edit-plan").title = el("task-edit-plan").textContent;
    el("overview-open-current").disabled = !verified || working || busy;
    for (const key of ["display", "sleep"]) {
      const row = verified ? current.timeouts?.[key] : null;
      const value = side => Number.isInteger(row?.[side]) && row[side] >= 0 ? duration(row[side]) : "未核对";
      el("overview-" + key).textContent = row ? "插电 " + value("ac") + " · 电池 " + value("dc") : "未核对";
    }
    el("current").querySelector(".status-title").textContent = verified ? "当前启用" : "待核对";
    el("active-plan").textContent = currentName;
    el("live-plan").setAttribute("aria-label", (verified ? "当前启用 · " : "电源计划 · ") + currentName + " · " + currentReason);
    el("reason").textContent = currentReason;
    el("verify").hidden = !unknown && !["failed", "partial"].includes(planStatus);
    el("verify").disabled = busy || working;
    el("refresh").hidden = !el("verify").hidden;
    el("live-plan").disabled = busy || working;
    const back = el("return-drafts");
    const drafts = parameters.dirtyPages();
    back.hidden = !drafts.length || (root.dataset.mode === "pro" && !drafts.some(p => p.deleted));
    back.disabled = busy || working || changingMode;
    back.textContent = drafts.length === 1 ? "继续编辑" + drafts[0].name + " · " + drafts[0].drafts.size + " 项" :
      "继续编辑 · " + drafts.length + " 个计划";
    back.title = back.textContent;
    for (const b of el("plans").querySelectorAll("[data-id]")) {
      const count = parameters.count(b.dataset.id);
      const tag = b.querySelector(".plan-drafts");
      tag.hidden = !count;
      tag.textContent = count ? count + " 项修改" : "";
    }
    const restore = el("restore-plan");
    const previous = home.previous;
    if (unknown) setPrevious(restore);
    else if (state.engaged && !state.overridden) {
      setPrevious(restore, find(state.restore), () => restoreRound(state.round), "现在恢复并跳过本轮");
    } else if (previous && current?.id === previous.from) {
      const target = find(previous.to);
      if (!target) {
        setPrevious(restore, current, async () => {
          await mode("pro", true, false);
          showDetail();
          el("filter-plans").focus();
        }, "原计划已不存在 · 查看计划");
        restore.textContent = restore.title = "原计划已不存在 · 查看计划";
      } else setPrevious(restore, target, () => runAction(async () => {
        if (!confirm("恢复上一个计划“" + target.name + "”？")) return;
        await api.restore_previous(previous.from, previous.to);
        await update();
        return active()?.id === previous.to ? "已恢复“" + target.name + "”。" : "恢复后未能核对，请刷新。";
      }), "恢复到");
    } else setPrevious(restore);
    const summary = home.summary || (api?.home_status ? "正在读取规则状态…" : "自动切换状态不可用");
    const target = state.enabled ? "→ " + (find(state.target)?.name || "待核对") : "";
    const configure = el("configure-rule");
    const off = state.enabled === false && !home.unknown && !state.paused && !state.issue;
    const waiting = state.enabled && !state.engaged && !state.paused && !state.issue && !home.unknown;
    const overview = root.dataset.mode === "pro" && screen === "overview";
    el("automation").hidden = root.dataset.mode === "pro" && !overview &&
      (off || !state.enabled && !state.paused && !state.issue);
    const ruleKnown = !home.unknown && !home.issue && !state.issue && typeof state.enabled === "boolean";
    el("overview-rule-label").textContent = !ruleKnown ? "待核对" : !state.enabled ? "关闭" : state.paused ? "暂停" : "已开启";
    el("task-live-rule").textContent = !ruleKnown ? "自动切换状态待核对" :
      !state.enabled ? "自动切换未启用" : state.paused ? "自动切换已暂停" : "自动切换已开启";
    el("overview-rule-summary").textContent = !ruleKnown ? (home.issue || "自动切换状态未确认，请刷新并核对。") :
      !state.enabled ? "需要时，可选择应用和要切换到的电源计划。" : summary;
    el("rule-summary").textContent = waiting && narrow.matches ? "等待应用" : summary;
    el("workspace-rule-state").textContent = ruleKnown && !state.enabled
      ? "开启后，指定的应用运行时可自动切换电源计划。"
      : target ? summary + " " + target : summary;
    const rulesPill = el("rules-status-pill");
    const ruleLabel = !ruleKnown ? "待核对" : !state.enabled ? "未开启" : state.paused ? "已暂停" : "监测中";
    if (rulesPill) {
      rulesPill.textContent = ruleLabel;
      rulesPill.dataset.state = !ruleKnown ? "unknown" : !state.enabled ? "off" : state.paused ? "paused" : "on";
    }
    const inlineToggle = el("rules-inline-toggle");
    if (inlineToggle) {
      inlineToggle.hidden = !state.enabled;
      inlineToggle.disabled = working || busy || (state.paused && home.unknown);
      inlineToggle.textContent = state.paused ? "继续监测" : "暂停监测";
    }
    if (root.dataset.mode === "pro" && screen === "rules") {
      renderInlineRulesHistory();
      refreshInlineRulesList();
    }
    const normPlan = el("normal-live-plan");
    if (normPlan) {
      normPlan.textContent = verified ? "当前启用：" + current.name : currentName;
      const normPill = el("normal-live-pill");
      if (normPill) normPill.dataset.verified = String(verified);
      const normMeta = el("normal-live-meta");
      const supplyText = el("current-supply")?.textContent || "";
      const timeout = (key, label) => {
        const seconds = verified && powerSide && current.timeouts?.[key]?.[powerSide];
        return Number.isInteger(seconds) && seconds >= 0 ? label + duration(seconds) : "";
      };
      const disp = timeout("display", "熄屏 ");
      const slp = timeout("sleep", "睡眠 ");
      if (normMeta) {
        normMeta.textContent = [supplyText, disp, slp].filter(Boolean).join(" · ") || "供电状态待核对";
      }
      const normRule = el("normal-live-rule");
      if (normRule) {
        const procCount = Array.isArray(home.settings?.AutoSwitch?.Processes) ? home.settings.AutoSwitch.Processes.length : 0;
        const matched = verified && state.switched && !state.overridden && state.engaged
          && state.target === current.id && state.process;
        normRule.disabled = busy || working || !api;
        normRule.textContent = !ruleKnown ? "自动切换：待核对" : !state.enabled ? "自动切换：未开启" :
          state.paused ? "自动切换：已暂停" :
          matched ? "自动切换：由 " + matched + " 触发" :
          procCount ? `自动切换：已开启（${procCount} 个应用）` : "自动切换：已开启";
      }
    }
    if (el("ov-kpi-plan")) {
      el("ov-kpi-plan").textContent = el("ov-kpi-plan").title = currentName;
      const supplyText = el("current-supply")?.textContent || "供电未读取";
      const seconds = verified && powerSide ? current.timeouts?.display?.[powerSide] : null;
      const disp = Number.isInteger(seconds) && seconds >= 0 ? "熄屏 " + duration(seconds) : "";
      el("ov-kpi-plan-sub").textContent = [supplyText, disp].filter(Boolean).join(" · ");
      el("ov-kpi-rule").textContent = ruleLabel;
      el("ov-kpi-rule-sub").textContent = el("ov-kpi-rule-sub").title = ruleKnown && !state.enabled
        ? "设置触发应用与计划" : summary;
    }
    el("rule-target").textContent = target;
    configure.dataset.waiting = String(!!waiting);
    if (el("rule-runtime")) el("rule-runtime").textContent = summary;
    configure.title = [summary, target, "自动切换"].filter(Boolean).join(" · ");
    configure.setAttribute("aria-label", (overview ? "设置自动切换" : "自动切换") + " · " + summary + " " + target);
    el("automation").dataset.enabled = String(ruleKnown && state.enabled);
    el("automation").dataset.warning = String(!!(home.unknown || state.paused || state.issue));
    el("control-rule").hidden = !state.enabled;
    el("control-rule").disabled = working || busy || (state.paused && home.unknown);
    el("control-rule").textContent = state.paused ? "继续监测" : "暂停";
    const canPreview = !busy && !working && !changingMode && !scenarioRecheck && verified
      && typeof api?.preview_scenario === "function";
    const apply = el("apply-preview");
    apply.hidden = !scenario?.showAction;
    apply.disabled = !scenario?.ready || busy || working || !verified;
    el("cancel-preview").disabled = busy || working;
    el("scenario-selection").hidden = !!scenario;
    const outcome = scenarioOutcome && (!scenarioOutcome.planId || verified && current.id === scenarioOutcome.planId);
    el("scenario-outcome").hidden = !!scenario || (!outcome && !scenarioRecheck);
    const message = outcome ? scenarioOutcome.message : "";
    if (el("scenario-outcome-message").textContent !== message) el("scenario-outcome-message").textContent = message;
    el("scenario-recheck").hidden = !scenarioRecheck;
    el("scenario-recheck").disabled = busy || working;
    for (const button of el("scenarios").children) {
      const key = button.dataset.preset;
      const pressed = presetSelection === button;
      const copies = Object.entries(home.copies || {}).filter(([id, info]) => info.preset === key && find(id));
      const now = verified ? copies.find(([id]) => current.id === id) : null;
      const badges = [];
      if (now) badges.push("使用中");
      if (now?.[1].custom || (!now && copies.some(([, v]) => v.custom))) badges.push(now ? "自定义" : "有自定义副本");
      if (pressed) badges.push("已选择");
      const badge = button.querySelector("small");
      badge.textContent = badge.title = badges.join(" · ");
      const noBattery = key === "battery" && home.powerStatus?.battery_present === false;
      const tag = button.querySelector(".sc-tags");
      if (key === "battery") {
        tag.textContent = noBattery ? "此设备没有可用电池" : "睡眠可能暂停后台任务";
      }
      button.setAttribute("aria-pressed", String(pressed));
      button.dataset.current = String(!!now);
      button.disabled = !canPreview || noBattery;
    }
    el("normal-view").dataset.preview = String(!!scenario);
    el("scenario-preview").hidden = !scenario;
    for (const name of ["normal", "pro"]) {
      const b = el("mode-" + name);
      b.disabled = working || busy || changingMode || !api;
      b.title = working ? "正在核对，完成后可切换模式" : "";
    }
  }

  async function sync() {
    if (!api?.home_status) return;
    const request = ++statusSequence;
    try {
      const data = await api.home_status();
      if (request !== statusSequence) return;
      home = data;
      if (home.issue) el("auto-message").textContent = home.issue;
      if (home.unknown || parameters.pending()) {
        planStatus = "partial";
        el("message").textContent = "写入结果未确认。请先刷新并核对，确认前已停止新的写入。";
        render();
      }
    } catch (error) {
      if (request !== statusSequence) return;
      home = {summary: "无法读取自动切换状态。请刷新核对。"};
      el("auto-message").textContent = text(error);
    }
    renderStatus();
  }

  function cancelPreview(focus = true) {
    const key = scenario?.key;
    if (!key) return;
    ++previewSequence;
    scenario = null;
    el("preview-impact").replaceChildren();
    renderStatus();
    if (focus) document.querySelector('[data-preset="' + key + '"]')?.focus();
  }

  function chooseScenario(button) {
    if (button.disabled || changingMode || root.dataset.mode !== "normal") return;
    scenarioOutcome = undefined;
    presetSelection = button;
    preview(button);
  }

  function impact(data) {
    const body = el("preview-impact");
    body.replaceChildren();
    const available = data.options.filter(o => o.stamp);
    const controls = element("div", "", "diff-controls-bar");
    const choices = [["", "请选择启用方式"]];
    const labels = {verified: "切换到已有计划", other: "使用旧版场景副本", custom: "使用我改过的设置",
      sameName: "查看已有计划", base: "使用已符合的计划", matching:"当前设置已符合"};
    for (const item of data.options) {
      if (item.stamp) choices.push([item.id, `${labels[item.kind]} · ${item.name}${item.active ? "（使用中）" : ""}`]);
      else body.append(element("p", `无法核对“${item.name}”，暂不能选用。`, "notice"));
    }
    const createLabels = {new: "新建一份，保留原设置", newCopy: "另建一份，保留原设置"};
    if (data.create) choices.push(["new", createLabels.new]);
    if (data.duplicate) choices.push(["newCopy", createLabels.newCopy]);
    let select;
    const showChoices = choices.length > 1 && (!data.default || !["new", "newCopy"].includes(data.default));
    if (showChoices) {
      // A matching active plan needs no further action. Alternative choices
      // remain available without taking focus from the normal path.
      const parent = data.default ? element("details", "", "diff-more") : body;
      if (data.default) {
        parent.append(element("summary", "其他可用计划"));
        body.append(parent);
      }
      parent.append(controls);
      select = selector(controls, "启用方式", choices, data.default);
      select.id = "scenario-choice";
      select.onchange = draw;
    }
    const note = element("div", "", "diff-content");
    // Put the actual impact before optional technical and plan choices.
    if (data.default) body.prepend(note);
    else body.append(note);

    const currentStatus = data.powerStatus || {};
    const side = currentStatus.source === "ac" ? "Ac" :
      currentStatus.source === "battery" && currentStatus.battery_present === true ? "Dc" : null;
    const sideLabel = side => side === "Ac" ? "插电" : "电池";
    const plainNames = {display_off:"熄屏时间", sleep_after:"自动睡眠", hibernate_after:"自动休眠", epp:"处理器偏好"};
    const labelValue = (row, value, current) => {
      if (value === null || value === undefined) return current ? "当前值未读取" : "目标值未读取";
      if (["display_off", "sleep_after", "hibernate_after"].includes(row.Kind)) return duration(value);
      return formatted(row, value);
    };

    function comparisonTable(rows) {
      const table = element("table", "", "diff-table");
      const thead = table.createTHead();
      const labels = thead.insertRow();
      for (const name of ["设置", "当前计划", "目标计划"]) labels.append(element("th", name));
      const tbody = table.createTBody();
      for (const row of rows) {
        const line = tbody.insertRow();
        const inherited = row.Inherited && row.Changed && ["new", "newCopy"].includes(scenario.choice);
        const name = (plainNames[row.Kind] || row.Name) + " · " + sideLabel(row.Side)
          + (inherited ? "（从基底继承）" : "");
        line.append(element("td", name), element("td", labelValue(row, row.Current, true)),
          element("td", labelValue(row, row.Target, false), "diff-new"));
      }
      return table;
    }
    function draw() {
      const choice = select?.value ?? data.default;
      const item = available.find(o => o.id === choice);
      const creating = choice === "new" || choice === "newCopy";
      scenario.choice = choice;
      const apply = el("apply-preview");
      const needsBase = creating && data.chooseBase;
      scenario.ready = (creating && !needsBase && !!(data.create || data.duplicate)) || (!!item && !item.active);
      scenario.showAction = scenario.ready;
      note.replaceChildren();
      el("tradeoff").textContent = item?.active ? "已在使用" : item ? "切换已有计划" :
        creating ? "新建并启用" : data.unavailable ? "暂不可用" : "待选择";
      note.append(element("p", "当前计划：" + data.previousName +
        (side ? " · " + (side === "Ac" ? "接通电源" : "使用电池") : " · 供电状态待核对"), "muted"));
      if (needsBase) {
        note.append(element("p", "本机没有平衡计划，请先指定新副本从哪个计划继承设置。", "notice"));
        const base = selector(note, "从此计划继承设置", [
          ["", "请选择一个计划"], ...data.baseOptions.map(p => [p.id, p.name])], "");
        base.onchange = () => { if (base.value) preview(scenario.button, base.value); };
      } else if (creating || item) {
        if (item?.active) {
          note.append(element("p", item.matchesRecipe ? "当前设置已符合这个场景，无需切换。"
            : "正在使用此计划，无需切换。"));
        } else {
          const comparison = (item ? item.impact : data.impact) || {rows: [], complete: false};
          const relevant = new Set(["display_off", "sleep_after", "hibernate_after", "epp", "proc_max", "boost"]);
          const changed = comparison.rows.filter(row => row.Changed);
          const unknown = row => row.Current == null || row.Target == null;
          const main = comparison.rows.filter(row => {
            const important = relevant.has(row.Kind) && (unknown(row)
              || (data.preset === "overnight" && ["display_off", "sleep_after", "hibernate_after"].includes(row.Kind)));
            return (side ? row.Side === side : relevant.has(row.Kind)) && (row.Changed || important);
          });
          const extra = comparison.rows.filter(row => !main.includes(row));
          if (!side && changed.length) {
            const count = key => changed.filter(row => row.Side === key).length;
            note.append(element("p", `已核对变化：插电 ${count("Ac")} 项，电池 ${count("Dc")} 项。供电方式未确认，无法判断哪一侧会立即生效。`, "notice"));
          }
          if (main.length) note.append(comparisonTable(main));
          if (main.length === 0 && changed.length === 0 && comparison.complete) {
            note.append(element("p", "没有可见的参数差异，仍会切换计划。"));
          }
          if (side && changed.some(row => row.Side !== side)) {
            note.append(element("p", "另一种供电方式也有变化，可在下方查看。", "notice"));
          }
          if (data.preset === "battery" && side === "Ac") {
            note.append(element("p", main.some(row => row.Changed)
              ? "省电配方用于电池；此处列出的插电参数也会随计划切换。"
              : "这个场景的省电设置用于使用电池时。", "muted"));
          }
          if (!comparison.complete) {
            note.append(element("p", "有些参数无法对照，不能确认全部变化。", "notice"));
          }
          const risk = {quiet:"较重的任务可能变慢。", performance:"高负载时可能更耗电或更吵。",
            overnight:"合盖、拔电或进入休眠仍可能中断下载。", battery:"进入睡眠会暂停部分后台任务。"};
          note.append(element("p", risk[data.preset], "muted"));
          if (creating) {
            note.append(element("p",
              `将从“${data.baseName}”复制并启用“${data.newName}”，保留原计划“${data.previousName}”。`));
          } else {
            note.append(element("p", `将切换到已有计划“${item.name}”，不会创建或改写副本。`));
          }
          if (home.status?.enabled && !home.status.paused) {
            note.append(element("p", "自动切换仍开启，匹配的应用以后可能再次切换计划。", "muted"));
          }
          if (extra.length) {
            const detail = element("details", "", "diff-more");
            detail.append(element("summary", "查看其他参数和供电方式"), comparisonTable(extra));
            note.append(detail);
          }
        }
      } else {
        note.append(element("p", data.unavailable || "先选一个可用计划或新建副本。", "notice"));
      }
      if (data.skipped?.length && !item) {
        const details = element("details", "", "diff-more");
        details.append(element("summary", "本机有 " + data.skipped.length + " 项不完全支持"));
        for (const row of data.skipped) details.append(element("p", row.name + " · " + row.reason));
        note.append(details);
      }
      apply.textContent = item ? "切换到已有计划" : "启用" + data.title;
      renderStatus();
    }
    draw();
  }

  function preview(button, base = null) {
    const key = button.dataset.preset;
    const request = ++previewSequence;
    scenario = {key, button, base};
    presetSelection = button;
    const title = button.querySelector("strong").textContent;
    el("preview-title").textContent = title;
    el("tradeoff").textContent = "正在核对设备与已有副本…";
    el("preview-impact").textContent = "正在核对设备和已有计划…";
    el("preview-copy").scrollTop = 0;
    el("apply-preview").textContent = "启用" + title;
    renderStatus();
    el("preview-title").focus({preventScroll:true});
    // Only one read can own the native operation guard. Drop superseded reads.
    previewQueue = previewQueue.then(async () => {
      if (request !== previewSequence) return;
      try {
        const data = await api.preview_scenario(key, base);
        if (request !== previewSequence) return;
        scenario.token = data.token;
        impact(data);
      } catch (error) {
        if (request === previewSequence) {
          el("tradeoff").textContent = "核对失败";
          el("preview-impact").textContent = "无法预览，请重新核对。" + text(error);
          scenario.expired = scenario.ready = scenario.showAction = true;
          el("apply-preview").textContent = "重新预览";
          renderStatus();
        }
      }
    });
  }

  async function recheckScenarioOutcome() {
    if (!scenarioRecheck || busy || working) return;
    await refreshPlans();
    if (active() && !home.unknown && !parameters.pending()) {
      scenarioRecheck = false;
      scenarioOutcome = {message: "已核对，当前正在使用“" + active().name + "”。", planId: active().id};
      renderStatus();
    }
  }

  function applyPreview() {
    if (!scenario?.ready || busy || working || !active() || home.unknown || parameters.pending()) return;
    const {key, token, choice, base, button, expired} = scenario;
    if (expired) return preview(button, base);
    let keepPreview = false;
    function outcome(message, planId) {
      scenarioOutcome = {message, planId};
      return "";
    }
    scenario.ready = false;
    el("apply-preview").disabled = true;
    el("preview-impact").textContent = "正在应用并核对，完成前请勿重复提交。";
    return runAction(async () => {
      try {
        const result = await api.apply_scenario(key, token, choice, base);
        parameters.invalidate();
        if (result.Unconfirmed) {
          scenarioRecheck = true;
          await sync();
          return outcome("暂时无法确认是否已切换。请刷新并核对，不要重复创建。");
        }
        await update();
        const observed = !home.unknown && active();
        if (!observed) {
          scenarioRecheck = true;
          return outcome("暂时无法确认是否已切换。请刷新并核对，不要重复创建。");
        }
        if (!result.Complete || !result.Activated) {
          const copy = find(result.PlanId);
          const fact = copy && observed.id !== copy.id
            ? `已创建“${copy.name}”，当前仍使用“${observed.name}”。`
            : `未完整应用。当前正在使用“${observed.name}”。`;
          return outcome([fact, result.Error,
            ...(result.Failed || []).map(f => f.Name + " · " + f.Side + " · " + f.Error)].filter(Boolean).join("\n"), observed.id);
        }
        if (observed.id !== result.PlanId) {
          scenarioRecheck = true;
          return outcome("读回的当前计划与目标不一致。请刷新并核对，不要重复提交。");
        }
        const label = result.AlreadyActive ? "正在使用此计划，无需切换。" :
          result.Notice ? "计划已启用，未能保存场景关联。" : "正在使用“" + observed.name + "”。";
        // The live status strip owns current supply and timeouts; don't freeze
        // those readings in a completed operation's message.
        return outcome(label, observed.id);
      } catch (error) {
        if (scenario && /请.*重新预览/.test(text(error))) {
          keepPreview = true;
          scenario.expired = scenario.ready = scenario.showAction = true;
          el("preview-impact").textContent = "电源设置已变化，请重新预览并确认。";
          el("apply-preview").textContent = "重新预览";
          await update(false, false);
          return "";
        }
        scenarioRecheck = true;
        await sync();
        return outcome("未能确认操作结果。请刷新并核对。" + text(error));
      } finally {
        if (!keepPreview) {
          cancelPreview(false);
          requestAnimationFrame(() => (scenarioRecheck ? el("scenario-recheck") : button).focus());
        } else renderStatus();
      }
    });
  }

  async function decision(action) {
    await sync();
    const state = home.status;
    if (!state) throw Error("无法读取本轮状态，请刷新后重试。");
    if (!state.engaged || state.overridden) return {choice: null, round: state.round};
    const dialog = el("finish-rule");
    el("finish-description").textContent = "即将" + action + "。按规则将恢复“" +
      (find(state.restore)?.name || "目标计划已不可用") + "”。" +
      (home.unknown ? "上次写入未确认，核对前只能保留现状。" : "已手动改换计划时将保留你的选择。");
    dialog.querySelector("[value=restore]").disabled = !!home.unknown || !find(state.restore);
    // Hidden WebView2 can defer the dialog's close event until the next paint.
    // Resolve the decision on submit/Escape so the operation lock is released.
    const choice = await new Promise(resolve => {
      const form = dialog.querySelector("form");
      form.onsubmit = dialog.oncancel = event => {
        event.preventDefault();
        form.onsubmit = dialog.oncancel = null;
        dialog.close();
        resolve(event.submitter?.value || "cancel");
      };
      dialog.showModal();
      syncMonitor();
    });
    syncMonitor();
    return {choice, round: state.round};
  }

  function restoreRound(round) {
    if (working || busy) return;
    return runAction(async () => {
      const result = await api.switch_control("restore", null, round);
      await update();
      return planStatus === "ready" ? result : "请刷新核对恢复结果。";
    });
  }

  function ruleControl() {
    return runAction(async () => {
      const resume = home.status?.paused;
      const answer = resume ? {} : await decision("暂停监测");
      if (answer.choice === "cancel") return;
      const message = await api.switch_control(resume ? "resume" : "pause", answer.choice, answer.round);
      if (answer.choice === "restore") await update();
      else await sync();
      return message;
    });
  }

  function statusPanel() {
    const body = openPanel("当前计划与自动切换");
    const refresh = element("button", "刷新并核对");
    refresh.onclick = () => { el("panel").close(); refreshPlans(); };
    body.append(refresh);
    const supply = element("p");
    supply.id = "detail-supply";
    const ruleSummary = typeof home.summary === "string" && home.summary.trim();
    body.append(element("h3", "当前启用 · " + (active()?.name || "尚未确认")), element("p", reason()),
      supply, element("p", ruleSummary || "自动切换状态待核对"));
    renderPowerStatus();
    const evidence = (planStatus === "ready" && !home.unknown) ? home.explanation :
      {basis: "state_not_verified", restore: "unknown"};
    const basis = {
      desktop_session_not_observed: "没有可核对的桌面运行状态。",
      state_not_verified: "当前状态未核对，不能据此判断为什么没有恢复。",
      monitoring_paused: "监测已暂停。",
      rule_disabled: "规则已关闭。",
      no_observed_round: "当前没有观察到生效中的规则轮次。",
      restored_early: "已提前恢复，本轮不再自动切换。",
      round_released: "本轮已让位。仅凭当前状态无法确认是谁或哪个程序触发了变化。",
      all_matches_exited: "最近一次检查时，触发应用已全部退出。",
      supply_condition_not_met: "最近一次检查时，供电不再满足所选条件。",
      waiting_for_supply: "检测到触发应用，但当前供电条件未满足。",
      app_switched_to_target: "本软件已切换到规则目标。",
      target_already_active: "检测到应用时，系统已经在规则目标上。",
    }[evidence?.basis];
    const follow = {
      unknown: "下一步：刷新并核对实际活动计划。",
      not_automatic: "不会自动恢复。",
      not_scheduled: "当前没有安排自动恢复。",
      keep_current: "本轮保留当前计划，不再自动回切。",
      recheck_after_cooldown: evidence?.remaining_seconds == null ? "冷却后会再次检查，不保证立即回切。" :
        "还有约 " + evidence.remaining_seconds + " 秒；冷却后再次检查。重新满足规则会取消本次恢复等待。",
      after_all_matches_exit: home.settings?.AutoSwitch?.Supply ? "全部触发应用退出或供电条件不再满足后，开始等待恢复。" :
        "所有触发应用退出后才开始等待恢复。",
    }[evidence?.restore];
    if (basis && follow) {
      body.append(element("h3", "本轮依据与恢复"), element("p", basis), element("p", follow));
      const matched = home.status?.matchedProcesses;
      if (evidence.state === "matched" && Array.isArray(matched) && matched.length) {
        body.append(element("p", "仍在等待：" + matched.join("、")));
      }
    }
    if (planStatus === "ready" && !home.unknown && home.planConflict?.status === "possible_conflict") {
      body.append(element("h3", "可能存在切换冲突"),
        element("p", "最近一分钟记录到两个计划来回变化，其中有一次来源未确认。无法据此判断是哪个程序操作；这条提示不会触发切换。"),
        element("p", "可回到主窗口暂停自动切换，再检查其他电源管理工具。"));
    }
    const rule = home.settings?.AutoSwitch;
    if (rule?.TargetPlan) {
      body.append(element("p", "规则目标 · " + (find(rule.TargetPlan)?.name || "待核对") +
        "。检测到 " + rule.Processes.join("、") +
        (rule.Supply === "ac" ? " 且插电" : rule.Supply === "battery" ? " 且使用电池" : "") +
        " 时切换。" + (rule.Supply ? "全部退出或不再满足供电条件 " : "全部退出 ") + rule.CooldownSeconds +
        " 秒后再次检查，" + (rule.Restore === "plan" ? "切换至“" + (find(rule.RestorePlan)?.name || "待核对") + "”" : "恢复本轮起始计划") + "。"));
    }
    if (home.history?.length) {
      body.append(element("h3", "本次运行记录"));
      const list = element("ol", "", "history");
      const pager = element("nav", "", "pager");
      pager.setAttribute("aria-label", "记录分页");
      displayPages(list, pager, home.history, event => element("li",
        event.time + "　" + event.message + (find(event.plan) ? " · " + find(event.plan).name : "")));
      const clear = actionButton("清空记录", async () => {
        await api.clear_history();
        await sync();
        statusPanel();
        return "已清空本次运行记录。";
      });
      body.append(list, pager, clear);
    }
    if (api?.preview_switch_timeline) {
      const preview = element("pre", "", "switch-timeline-preview");
      preview.hidden = true;
      let previewID;
      const save = actionButton("保存为本机 JSON", async () => {
        const saved = await api.save_switch_timeline(previewID);
        if (saved) {
          previewID = null;
          save.disabled = true;
        }
        return saved ? "已保存脱敏记录，没有上传。" : "未保存记录。";
      });
      save.hidden = true;
      const button = actionButton("预览脱敏记录", async () => {
        previewID = null;
        save.hidden = true;
        preview.hidden = true;
        preview.textContent = "";
        const result = await api.preview_switch_timeline();
        if (!result?.events?.length) return "本次运行尚无可预览的记录。";
        if (!body.isConnected || !el("panel").open) return "";
        const {preview_id, ...report} = result;
        previewID = preview_id;
        preview.textContent = JSON.stringify(report, null, 2);
        preview.hidden = false;
        save.hidden = !previewID || !api?.save_switch_timeline;
        save.disabled = false;
        return "只预览本次运行记录。计划以代号表示，没有发送数据。";
      });
      body.append(button, save, preview);
    }

  }

  // Coalesce native notifications that arrive during a confirmed operation.
  function needRefresh() {
    visibleRefresh = true;
    parameters.invalidate();
    if (working || busy || document.hidden || window.desktopVisible === false) return;
    visibleRefresh = false;
    if (planStatus === "ready" && !home.unknown) update(false, false);
    else sync();
  }

  async function checkOnReturn() {
    if (!api?.active_plan || checkingFocus || busy || working || !active() || home.unknown ||
        el("panel").open || document.hidden || window.desktopVisible === false) return;
    checkingFocus = true;
    const previous = active().id;
    try {
      const now = await api.active_plan();
      if (now && now !== previous && previous === active()?.id) needRefresh();
    } catch {
      if (!working && !busy && !scenario) needRefresh();
    } finally {
      checkingFocus = false;
    }
  }

  function afterAction() {
    renderStatus();
    if (visibleRefresh && !busy && !working) needRefresh();
    if (pendingTool && !busy && !working) {
      const action = pendingTool;
      pendingTool = null;
      openFromTray(action);
    }
  }

  function openFromTray(action) {
    // Restoring the window requests fresh plans before the menu event arrives.
    // Keep the last requested panel, never replay a plan activation or a save.
    if (document.querySelector("dialog[open]") || working) {
      el(el("panel").open ? "panel-message" : "message").textContent =
        "请先完成当前操作，再从托盘重试。";
      return;
    }
    if (busy) {
      pendingTool = action;
      return;
    }
    if (action === "pause" || action === "resume") {
      if (home.status?.enabled && !!home.status.paused === (action === "resume") && !home.unknown) {
        return ruleControl();
      }
      el("message").textContent = "自动切换状态已改变，请核对后重试。";
      return;
    }
    if (action === "behavior" || action === "settings") return tool(action);
  }

  let rulesListLoading = false;
  function renderInlineRulesHistory() {
    const box = el("rules-inline-history");
    if (!box) return;
    const history = Array.isArray(home.history) ? home.history : [];
    if (!history.length) {
      box.replaceChildren(element("p", "本次运行暂无切换记录。", "muted"));
      return;
    }
    box.replaceChildren(...history.slice(0, 6).map(item => {
      const row = element("div", "", "rules-hist-row");
      const t = element("time", item.time || "");
      const txt = element("span", item.text || item.message || "");
      row.append(t, txt);
      return row;
    }));
  }

  async function refreshInlineRulesList() {
    const box = el("rules-inline-list");
    if (!box || rulesListLoading) return;
    rulesListLoading = true;
    try {
      let rule = home.settings?.AutoSwitch;
      if (!rule && api?.preferences) {
        const prefs = await api.preferences();
        rule = prefs?.settings?.AutoSwitch || prefs?.AutoSwitch;
      }
      const apps = Array.isArray(rule?.Processes) ? rule.Processes : Array.isArray(rule?.Apps) ? rule.Apps : [];
      const cnt = el("rules-app-count");
      if (cnt) cnt.textContent = apps.length ? `共 ${apps.length} 个应用` : "尚未配置";
      if (!apps.length) {
        box.replaceChildren(element("p", "在「编辑自动切换规则」中添加应用。", "muted"));
        return;
      }
      const targetName = find(rule.TargetPlan)?.name || (rule.TargetPlan ? "目标计划待核对" : "未指定计划");
      const supplyKey = rule.Supply || rule.Power;
      const powerLabel = {ac: "仅接通电源", battery: "仅使用电池"}[supplyKey] || "不限供电";
      const cooldown = Number.isFinite(rule.CooldownSeconds) ? `冷却 ${rule.CooldownSeconds} 秒` : "";
      const restoreLabel = rule.Restore === "plan"
        ? `切换至“${find(rule.RestorePlan)?.name || "指定计划"}”` : "恢复原计划";
      const summary = element("div", "", "rules-app-summary");
      summary.append(element("b", "目标计划 · " + targetName),
        element("span", [powerLabel, cooldown, restoreLabel].filter(Boolean).join(" · ")));
      const list = element("ul", "", "rules-apps");
      list.append(...apps.map(name => element("li", name)));
      box.replaceChildren(summary, list);
    } catch {
      el("rules-app-count").textContent = "待核对";
      box.replaceChildren(element("p", "无法读取应用列表，请刷新后重试。", "muted"));
    } finally {
      rulesListLoading = false;
    }
  }

  function filterTasks() {
    const query = el("workspace-search").value.normalize("NFKC").toLocaleLowerCase().trim();
    const dir = el("overview-search-directory");
    const words = query ? query.split(/\s+/u) : [];
    let matches = 0;
    for (const task of el("workspace-overview-tasks").children) {
      const searchable = (task.textContent + " " + task.dataset.keywords).normalize("NFKC").toLocaleLowerCase().replace(/\s+/gu, "");
      task.hidden = words.some(word => !searchable.includes(word));
      if (!task.hidden) matches++;
    }
    dir.hidden = !query || !matches;
    el("workspace-search-result").textContent = !query ? "" : matches ? `找到 ${matches} 项功能。` : "未找到功能。参数名称或 GUID 请在高级设置中搜索。";
  }

  function init() {
    parameterEditor.init();
    preferences.init();
    layout();
    window.addEventListener("resize", scheduleIndicators);
    el("workspace-search").oninput = filterTasks;
    el("mode-normal").onclick = () => mode("normal");
    el("mode-pro").onclick = () => mode("pro");
    el("return-drafts").onclick = continueEditing;
    el("authorize-entry").onclick = async () => {
      if (working) return;
      el("entry-authorization").close();
      await runAction(async () => {
        try {
          parameterEditor.showGrant(await api.authorize_parameters());
          return "参数写入已授权。回到普通模式、锁屏或隐藏窗口将结束授权。";
        } catch (error) { return "尚未授权，草稿可继续编辑。" + text(error); }
      });
    };
    el("live-plan").onclick = statusPanel;
    el("overview-open-current").onclick = () => {
      const current = active();
      if (!current || home.unknown || parameters.pending() || working || busy) return;
      selected = current.id;
      render();
      openWorkspace("plans", el("overview-open-current"));
    };
    el("open-rule-history").onclick = statusPanel;
    if (el("rules-inline-toggle")) el("rules-inline-toggle").onclick = ruleControl;
    if (el("overview-sleep-wake")) {
      el("overview-sleep-wake").onclick = () => el("open-sleep-wake-timeline")?.click();
    }
    for (const btn of document.querySelectorAll("[data-quick-preset]")) {
      btn.onclick = async () => {
        const key = btn.dataset.quickPreset;
        await mode("normal");
        const targetBtn = document.querySelector(`#scenarios button[data-preset="${key}"]`);
        if (targetBtn && !targetBtn.disabled && root.dataset.mode === "normal") {
          chooseScenario(targetBtn);
        }
      };
    }
    el("control-rule").onclick = ruleControl;
    el("verify").onclick = refreshPlans;
    el("cancel-preview").onclick = () => cancelPreview();
    el("apply-preview").onclick = applyPreview;
    el("normal-live-rule").onclick = statusPanel;
    el("scenario-recheck").onclick = recheckScenarioOutcome;
    for (const button of el("scenarios").children) button.onclick = () => chooseScenario(button);
    el("browse-plans").onclick = () => {
      el("pro-view").dataset.pane = "plans";
      layout();
      el("back-to-plan").focus();
    };
    el("back-to-plan").onclick = () => showDetail();
    for (const button of document.querySelectorAll("[data-workspace]")) {
      button.onclick = () => openWorkspace(button.dataset.workspace, button);
    }
    el("show-monitor").onclick = () => openWorkspace("monitor", el("show-monitor"));
    el("back-monitor").onclick = backFromMonitor;
    for (const [id, dialog] of [["manage-plan", "management"], ["more-tools", "tools-menu"]]) {
      el(id).onclick = () => { el(dialog).showModal(); syncMonitor(); };
      el(dialog).addEventListener("close", syncMonitor);
    }
    document.addEventListener("keydown", e => {
      if (e.key !== "Escape" || working || e.defaultPrevented || document.querySelector("dialog[open]")) return;
      if (CSS.supports("selector(select:open)") && document.querySelector("select:open")) return;
      if (scenario) { e.preventDefault(); cancelPreview(); }
      else if (screen === "monitor") el("back-monitor").click();
      else if (screen === "plans" && el("pro-view").dataset.pane === "plans") showDetail();
    });
    // Native summary activation still opens/closes immediately. A restored or
    // redrawn open disclosure does not get an entrance of its own.
    document.addEventListener("click", e => {
      if (!e.isTrusted || e.defaultPrevented) return;
      const summary = e.target.closest?.("summary");
      const details = summary?.parentElement;
      if (details?.tagName !== "DETAILS") return;
      if (summary.contains(e.target.closest?.("a,button,input,select,textarea,label,[contenteditable]"))) return;
      details.classList.toggle("workspace-details-entering", !details.open && routeMotion.matches);
    });
    const finishDetailsEntrance = e => {
      if (e.animationName === "ppm-local-panel-enter" && e.target.matches?.("details.workspace-details-entering")) {
        e.target.classList.remove("workspace-details-entering");
      }
    };
    document.addEventListener("animationend", finishDetailsEntrance);
    document.addEventListener("animationcancel", finishDetailsEntrance);
    // Drop in-flight entrances without replaying them when effects are re-enabled.
    routeMotion.addEventListener("change", ({matches}) => {
      if (matches) return;
      visiblePage?.classList.remove("workspace-route-entering");
      for (const details of document.querySelectorAll(".workspace-details-entering")) {
        details.classList.remove("workspace-details-entering");
      }
    });
    narrow.addEventListener("change", () => { layout(); renderStatus(); });
    shortDaily.addEventListener("change", placeAssistant);
    window.addEventListener("focus", checkOnReturn);
  }

  return {init, mode, renderStatus, sync, afterAction, needRefresh, openFromTray, showDetail, monitorVisible, decision,
    restoreRound, showEditor, backFromEditor, cancelPreview, unknown: () => !!home.unknown || !!parameters.pending(),
    ruleState: () => ({summary: home.summary, paused: home.status?.paused})};
})();
