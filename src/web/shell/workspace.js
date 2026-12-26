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
    editor:"editor-view", monitor:"monitor-view", rules:"pro-rules", processes:"pro-processes"};
  let visiblePage;
  let home = {};
  let statusSequence = 0;
  let screen = "overview";
  let changingMode = false;
  let scenario;
  let presetSelection;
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

  function syncModeThumb() {
    const sw = document.querySelector?.(".mode-switch");
    if (!sw) return;
    let thumb = sw.querySelector(".mode-thumb");
    if (!thumb) {
      thumb = document.createElement("span");
      thumb.className = "mode-thumb";
      thumb.setAttribute("aria-hidden", "true");
      sw.prepend(thumb);
      sw.classList.add("has-thumb");
    }
    const activeBtn = sw.querySelector('button[aria-pressed="true"]');
    if (!activeBtn || !activeBtn.offsetWidth) return;
    thumb.style.width = activeBtn.offsetWidth + "px";
    thumb.style.transform = `translateX(${activeBtn.offsetLeft}px)`;
  }

  function syncNavIndicator() {
    const nav = el("workspace-nav");
    if (!nav || nav.hidden) return;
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
    const title = {overview:"概览", tasks:"高级任务", plans:"电源计划", editor:"电源计划 / 高级设置", monitor:"硬件监控",
      rules:"应用规则", processes:"进程核心分配"}[screen];
    el("professional-breadcrumb").textContent = title ? "专业模式 / " + title : "";
    const wasNavHidden = el("workspace-nav").hidden;
    el("workspace-nav").hidden = !pro;
    if (pro && wasNavHidden && animateRoute && routeMotion.matches) {
      const nav = el("workspace-nav");
      nav.classList.remove("workspace-nav-entering");
      void nav.offsetWidth;
      nav.classList.add("workspace-nav-entering");
    }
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
        void nextPage.offsetWidth;
        nextPage.classList.add("workspace-route-entering");
      }
      visiblePage = nextPage;
    }
    syncModeThumb();
    requestAnimationFrame?.(() => {
      syncModeThumb();
      syncNavIndicator();
      if (route === "plans") window.syncPlansIndicator?.();
    });
    syncMonitor();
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
      // Keep the unified top header stationary so .mode-thumb glides smoothly;
      // only the workspace area below the header animates in.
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
    return !el("monitor-view").hidden && !document.querySelector("dialog[open]");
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
                monitor: "monitor-title"}[next];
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
    el("workspace-rule-state").textContent = target ? summary + " " + target : summary;
    const rulesPill = el("rules-status-pill");
    if (rulesPill) {
      rulesPill.textContent = !ruleKnown ? "待核对" : !state.enabled ? "未开启" : state.paused ? "已暂停" : "监测中";
      rulesPill.dataset.state = !ruleKnown ? "unknown" : !state.enabled ? "off" : state.paused ? "paused" : "on";
    }
    const inlineToggle = el("rules-inline-toggle");
    if (inlineToggle) {
      inlineToggle.hidden = !state.enabled;
      inlineToggle.disabled = working || busy || (state.paused && home.unknown);
      inlineToggle.textContent = state.paused ? "继续监测" : "暂停监测";
    }
    renderInlineRulesHistory();
    if (root.dataset.mode === "pro" && screen === "rules") refreshInlineRulesList();
    const normPlan = el("normal-live-plan");
    if (normPlan) {
      normPlan.textContent = verified ? "当前启用：" + current.name : currentName;
      const normPill = el("normal-live-pill");
      if (normPill) normPill.dataset.verified = String(verified);
      const normMeta = el("normal-live-meta");
      const supplyText = el("current-supply")?.textContent || "";
      const disp = verified && current.timeouts?.display ? "熄屏 " + duration(current.timeouts.display.ac) : "";
      const slp = verified && current.timeouts?.sleep ? "睡眠 " + duration(current.timeouts.sleep.ac) : "";
      if (normMeta) {
        normMeta.textContent = [supplyText, disp, slp].filter(Boolean).join(" · ") || "供电状态待核对";
      }
      const normRule = el("normal-live-rule");
      if (normRule) {
        const procCount = Array.isArray(home.settings?.AutoSwitch?.Processes) ? home.settings.AutoSwitch.Processes.length : 0;
        normRule.textContent = !ruleKnown ? "" : !state.enabled ? "自动切换：未开启" :
          state.paused ? "自动切换：已暂停" :
          procCount ? `自动切换：已开启（${procCount} 条规则）` : "自动切换：已开启";
      }
    }
    if (el("ov-kpi-plan")) {
      el("ov-kpi-plan").textContent = currentName;
      const supplyText = el("current-supply")?.textContent || "供电未读取";
      const disp = verified && current.timeouts?.display ? "熄屏 " + duration(current.timeouts.display.ac) : "";
      el("ov-kpi-plan-sub").textContent = [supplyText, disp].filter(Boolean).join(" · ");
      el("ov-kpi-rule").textContent = !ruleKnown ? "待核对" : !state.enabled ? "未开启" : state.paused ? "已暂停" : (find(state.target)?.name ? "→ " + find(state.target).name : "监测中");
      el("ov-kpi-rule-tag").textContent = !ruleKnown ? "待核对" : !state.enabled ? "关闭" : state.paused ? "暂停" : "运行中";
      el("ov-kpi-rule-tag").dataset.state = !ruleKnown ? "unknown" : !state.enabled ? "off" : state.paused ? "paused" : "on";
      el("ov-kpi-rule-sub").textContent = summary;
    }
    el("rule-target").textContent = target;
    configure.dataset.waiting = String(!!waiting);
    if (el("rule-runtime")) el("rule-runtime").textContent = summary;
    configure.title = [summary, target, "自动切换"].filter(Boolean).join(" · ");
    configure.setAttribute("aria-label", (overview ? "设置自动切换" : "自动切换") + " · " + summary + " " + target);
    el("automation").dataset.warning = String(!!(home.unknown || state.paused || state.issue));
    el("control-rule").hidden = !state.enabled;
    el("control-rule").disabled = working || busy || (state.paused && home.unknown);
    el("control-rule").textContent = state.paused ? "继续监测" : "暂停";
    const canPreview = !busy && !working && !changingMode && verified && typeof api?.preview_scenario === "function";
    el("apply-preview").disabled = !scenario?.ready || busy || working || !verified;
    el("preview-selected").disabled = !presetSelection || !canPreview || !!scenario;
    el("scenario-selection").hidden = !!scenario;
    el("scenario-selected-name").textContent = presetSelection?.querySelector("strong").textContent || "尚未选择";
    const currentScenario = verified && home.copies?.[current.id]?.preset;
    el("scenario-selected-note").textContent = !presetSelection ? "选好场景后再预览。" :
      currentScenario === presetSelection.dataset.preset ? "这是当前启用的场景。" : "当前只是选中，未切换。";
    for (const button of el("scenarios").children) {
      const key = button.dataset.preset;
      const pressed = presetSelection === button;
      const copies = Object.entries(home.copies || {}).filter(([id, info]) => info.preset === key && find(id));
      const now = verified ? copies.find(([id]) => current.id === id) : null;
      const badges = [];
      if (now) badges.push("当前启用");
      if (now?.[1].custom || (!now && copies.some(([, v]) => v.custom))) badges.push(now ? "自定义" : "有自定义副本");
      const badge = button.querySelector("small");
      badge.textContent = badge.title = badges.join(" · ");
      button.setAttribute("aria-pressed", String(pressed));
      button.dataset.current = String(!!now);
      button.disabled = !canPreview;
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
    presetSelection = null;
    el("preview-impact").replaceChildren();
    renderStatus();
    if (focus) document.querySelector('[data-preset="' + key + '"]')?.focus();
  }

  function chooseScenario(button) {
    if (button.disabled || changingMode || root.dataset.mode !== "normal") return;
    if (presetSelection === button && scenario) {
      cancelPreview(false);
      return;
    }
    cancelPreview(false);
    presetSelection = button;
    renderStatus();
    if (typeof api?.preview_scenario === "function") {
      preview(button);
    }
  }

  function impact(data) {
    const body = el("preview-impact");
    body.replaceChildren();
    const available = data.options.filter(o => o.stamp);
    const controlsBar = element("div", "", "diff-controls-bar");
    if (!data.unavailable && (data.create || data.duplicate || data.chooseBase)) {
      const options = data.baseOptions.map((p, i) => [p.id, (i + 1) + ". " + p.name]);
      if (data.chooseBase) options.unshift(["", "没有平衡计划，请选择基底"]);
      const base = selector(controlsBar, "新副本基底", options, data.chooseBase ? "" : data.base);
      base.onchange = () => preview(scenario.button, base.value || null);
    }
    const choices = [["", "请选择处理方式"]];
    const labels = {verified: "使用已有副本", other: "使用其他配方的副本", custom: "使用自定义副本", sameName: "使用同名计划", base: "使用已符合的计划"};
    data.options.forEach((item, i) => {
      const title = labels[item.kind] + " · " + item.name + (item.active ? "（当前启用）" : "");
      if (item.stamp) choices.push([item.id, (data.options.length > 1 ? (i + 1) + ". " : "") + title]);
      else body.append(element("p", item.name + " 的参数无法核对，不能直接复用。", "notice"));
    });
    if (data.duplicate) choices.push(["newCopy", "另建新副本 · " + data.newName]);
    if (data.create) choices.push(["new", "创建新副本 · " + data.newName]);
    let select;
    if (data.options.length && (choices.length > 2 || !data.default) && choices.length > 1) {
      select = selector(controlsBar, "启用方式", choices, data.default);
      select.id = "scenario-choice";
      select.onchange = draw;
    }
    if (controlsBar.children.length) body.append(controlsBar);
    const note = element("div", "", "diff-content");
    body.append(note);
    function buildDiffTable(rowsData, sideLabel, currentLabel) {
      const table = document.createElement("table");
      table.className = "diff-table";
      const thead = document.createElement("thead");
      const htr = document.createElement("tr");
      for (const h of ["关键项", currentLabel, sideLabel]) {
        const th = document.createElement("th");
        th.textContent = h;
        htr.append(th);
      }
      thead.append(htr);
      table.append(thead);
      const tbody = document.createElement("tbody");
      for (const [name, curVal, nextVal] of rowsData) {
        const tr = document.createElement("tr");
        const td1 = document.createElement("td"); td1.textContent = name;
        const td2 = document.createElement("td"); td2.textContent = curVal;
        const td3 = document.createElement("td"); td3.textContent = nextVal; td3.className = "diff-new";
        tr.append(td1, td2, td3);
        tbody.append(tr);
      }
      table.append(tbody);
      return table;
    }
    function draw() {
      const choice = select?.value ?? data.default;
      const item = available.find(o => o.id === choice);
      note.replaceChildren();
      scenario.choice = choice;
      const creating = choice === "new" || choice === "newCopy";
      const pillText = item?.active
        ? "当前已启用此场景"
        : item
        ? "将复用已有副本 · 应用后可一键恢复"
        : creating
        ? `基于“${data.baseName}”新建副本 · 应用后可一键恢复`
        : data.summary;
      el("tradeoff").textContent = pillText;
      scenario.ready = (creating && !data.chooseBase && !!(data.create || data.duplicate)) || (!!item && !item.active);
      if (creating && data.chooseBase) {
        note.append(element("p", "本机未找到平衡计划，请先指定基底。", "notice"));
      } else if (creating) {
        const changedRows = [];
        for (const row of data.items || []) {
          if (!row.Ac && !row.Dc) continue;
          const acChanged = row.Ac?.Changed;
          const dcChanged = row.Dc?.Changed;
          if (!acChanged && !dcChanged) continue;
          const curStr = acChanged && dcChanged
            ? `插电 ${formatted(row, row.Ac.Current)} / 电池 ${formatted(row, row.Dc.Current)}`
            : acChanged ? formatted(row, row.Ac.Current) : formatted(row, row.Dc.Current);
          const nextStr = acChanged && dcChanged
            ? `插电 ${formatted(row, row.Ac.Target)} / 电池 ${formatted(row, row.Dc.Target)}`
            : acChanged ? formatted(row, row.Ac.Target) : `${formatted(row, row.Dc.Target)}（电池）`;
          changedRows.push([row.Name, curStr, nextStr]);
        }
        if (changedRows.length) {
          note.append(buildDiffTable(changedRows.slice(0, 6), "应用后", `当前（${data.previousName}）`));
        } else {
          note.append(element("p", `将以“${data.baseName}”新建“${data.newName}”，调整 ${data.targets.length} 项设置。`, "muted"));
        }
        const metaParts = [];
        const adjusted = (data.items || []).filter(row => row.Status === "aligned").length;
        if (adjusted) metaParts.push(`按本机步长调整 ${adjusted} 项`);
        if (data.skipped?.length) metaParts.push(`跳过不完全支持 ${data.skipped.length} 项`);
        if (data.limited) metaParts.push("部分核心项受限");
        if (metaParts.length) note.append(element("p", metaParts.join(" · "), "diff-footnote muted"));
        if (changedRows.length > 6 || (data.principal && data.principal.length)) {
          const detail = element("details", "", "diff-more");
          detail.append(element("summary", "查看全部参数明细"));
          for (const row of data.items || []) {
            if (!row.Ac) continue;
            const value = side => {
              const part = row[side];
              return formatted(row, part.Current) + (part.Changed ? " → " + formatted(row, part.Target) : "") +
                (part.Note ? "（" + part.Note + "）" : part.Changed ? "" : "（已符合）");
            };
            detail.append(element("p", row.Name + "　插电 " + value("Ac") + " · 电池 " + value("Dc")));
          }
          note.append(detail);
        }
      } else if (item) {
        const principalRows = (data.principal || []).slice(0, 4).map(row => {
          const fmt = v => formatted({...row, SettingId: (row.Key || "").split("/")[1]}, v);
          return [row.Name, fmt(row.Ac), `${fmt(row.Ac)} / 电池 ${fmt(row.Dc)}`];
        });
        note.append(element("p", (item.active ? "当前已启用" : "将直接切换至已有计划") + `“${item.name}”，保留其实际参数，不创建重复副本。`, "diff-reuse-note"));
        if (principalRows.length) {
          note.append(buildDiffTable(principalRows, "目标计划参数", `当前（${data.previousName}）`));
        }
      } else if (choices.length === 1) {
        note.append(element("p", data.unavailable || "本机没有可安全应用的参数。可在专业模式查看设备支持情况。", "notice"));
      }
      if (data.skipped?.length && !creating) {
        const details = element("details", "", "diff-more");
        details.append(element("summary", "本机有 " + data.skipped.length + " 项不完全支持，跳过不可用部分"));
        for (const row of data.skipped) details.append(element("p", row.name + " · " + row.reason));
        note.append(details);
      }
      el("apply-preview").textContent = item?.active ? "当前已启用" : creating ? "确认应用此场景" : "确认应用此场景";
      renderStatus();
    }
    draw();
  }

  function preview(button, base = null) {
    const key = button.dataset.preset;
    const request = ++previewSequence;
    scenario = {key, button, base};
    const title = button.querySelector("strong").textContent;
    el("preview-title").textContent = "预览改动：" + title;
    el("tradeoff").textContent = "正在核对设备与已有副本…";
    el("preview-impact").textContent = "正在核对设备和已有计划…";
    el("preview-copy").scrollTop = 0;
    el("apply-preview").textContent = "确认应用此场景";
    renderStatus();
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
          el("preview-impact").textContent = "无法预览，请返回重试。" + text(error);
        }
      }
    });
  }

  function applyPreview() {
    if (!scenario?.ready || busy || working || !active() || home.unknown || parameters.pending()) return;
    const {key, token, choice, base, button, expired} = scenario;
    if (expired) return preview(button);
    let keepPreview = false;
    scenario.ready = false;
    el("apply-preview").disabled = true;
    el("preview-impact").textContent = "正在应用并核对，完成前请勿重复提交。";
    return runAction(async () => {
      try {
        const result = await api.apply_scenario(key, token, choice, base);
        parameters.invalidate();
        if (result.Unconfirmed) {
          await sync();
          return (result.Error || "结果未确认。") + " 请先刷新并核对副本，不能重复创建。";
        }
        await update();
        if (!result.Complete || !result.Activated) {
          return ["未完整应用，请在专业模式核对副本“" + result.Name + "”。", result.Error,
            ...(result.Failed || []).map(f => f.Name + " · " + f.Side + " · " + f.Error)].filter(Boolean).join("\n");
        }
        if (active()?.id !== result.PlanId) return "无法核对当前启用计划，请刷新检查。";
        return "已启用“" + result.Name + "”。" + (result.Notice || "");
      } catch (error) {
        if (scenario && /预览|已变化|已改变/.test(text(error))) {
          keepPreview = true;
          scenario.expired = scenario.ready = true;
          el("preview-impact").textContent = text(error);
          el("apply-preview").textContent = "重新预览";
          return "";
        }
        throw error;
      } finally {
        if (!keepPreview) {
          cancelPreview(false);
          requestAnimationFrame(() => button.focus());
        }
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
      box.replaceChildren(element("p", "本次运行还没有触发过自动切换记录。", "muted"));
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
        box.replaceChildren(element("p", "暂未添加触发进程。点击右上角「编辑自动切换规则」添加游戏或专业软件。", "muted"));
        return;
      }
      const targetName = find(rule.TargetPlan)?.name || "未指定计划";
      const supplyKey = rule.Supply || rule.Power;
      const powerLabel = {ac: "仅接通电源", battery: "仅使用电池"}[supplyKey] || "不限供电";
      const cooldown = Number.isFinite(rule.CooldownSeconds) ? `冷却 ${rule.CooldownSeconds} 秒` : "";
      const restoreLabel = rule.Restore === "plan"
        ? `退出后切回“${find(rule.RestorePlan)?.name || "指定计划"}”`
        : "退出后恢复原计划";
      const subText = [powerLabel, cooldown, restoreLabel].filter(Boolean).join(" · ");
      box.replaceChildren(...apps.map(appName => {
        const card = element("div", "", "rules-app-item");
        const left = element("div", "", "rules-app-main");
        left.append(element("b", appName), element("small", subText));
        const pill = element("span", "→ " + targetName, "rules-target-pill");
        card.append(left, pill);
        return card;
      }));
    } catch {
      if (box && !box.children.length) {
        box.replaceChildren(element("p", "请点击「编辑自动切换规则」查看或配置规则。", "muted"));
      }
    } finally {
      rulesListLoading = false;
    }
  }

  function filterTasks() {
    const query = el("workspace-search").value.normalize("NFKC").toLocaleLowerCase().trim();
    const dir = el("overview-search-directory");
    if (dir) dir.hidden = !query;
    const words = query ? query.split(/\s+/u) : [];
    let matches = 0;
    for (const task of el("workspace-overview-tasks").children) {
      const searchable = (task.textContent + " " + task.dataset.keywords).normalize("NFKC").toLocaleLowerCase().replace(/\s+/gu, "");
      task.hidden = words.some(word => !searchable.includes(word));
      if (!task.hidden) matches++;
    }
    el("workspace-search-result").textContent = !query ? "" : matches ? `找到 ${matches} 项功能。` : "未找到功能。参数名称或 GUID 请在高级设置中搜索。";
  }

  function init() {
    parameterEditor.init();
    preferences.init();
    layout();
    window.addEventListener?.("resize", () => { syncModeThumb(); syncNavIndicator(); window.syncPlansIndicator?.(); });
    requestAnimationFrame?.(() => { syncModeThumb(); syncNavIndicator(); window.syncPlansIndicator?.(); });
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
        if (targetBtn) chooseScenario(targetBtn);
      };
    }
    el("control-rule").onclick = ruleControl;
    el("verify").onclick = refreshPlans;
    el("cancel-preview").onclick = () => cancelPreview();
    el("apply-preview").onclick = applyPreview;
    el("preview-selected").onclick = () => {
      if (presetSelection && !changingMode && !el("preview-selected").disabled &&
          root.dataset.mode === "normal") preview(presetSelection);
    };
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
