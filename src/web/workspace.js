// The two workspaces project the same plan list, rule status and editor session.
// No power operation is initiated by a layout change or selection.
window.workspace = (() => {
  const root = document.documentElement;
  const find = id => plans.find(plan => plan.id === id);
  const active = () => planStatus === "ready" ? plans.find(plan => plan.active) : null;
  const text = error => error?.message || String(error);
  const compact = matchMedia("(max-width: 719px), (max-height: 485px)");
  const narrow = matchMedia("(max-width: 639px), (max-height: 414px)");
  let home = {};
  let statusSequence = 0;
  let modeWrite = Promise.resolve();
  let parked;
  let lastEditorFocus;
  let scenario;
  let previewSequence = 0;
  let previewQueue = Promise.resolve();
  let monitorPane = false;
  let visibleRefresh = false;
  let pendingTool;
  let checkingFocus = false;

  function mode(value, persist = true) {
    if (working || (persist && busy)) return;
    cancelPreview(false);
    const next = value === "pro" ? "pro" : "normal";
    root.dataset.mode = next;
    if (next === "pro") renderArtwork(find(selected));
    for (const name of ["normal", "pro"]) {
      el("mode-" + name).setAttribute("aria-pressed", String(name === next));
    }
    if (next === "pro" && parked) resumeEditor();
    if (persist && api?.set_workspace) {
      modeWrite = modeWrite.then(() => api.set_workspace(next)).catch(error => {
        el("message").textContent = "未能记住界面模式。" + text(error);
      });
    }
    renderStatus();
    layout();
  }

  function editorTools(visible) {
    el("editor-normal").hidden = el("editor-appearance").hidden = !visible;
  }

  function parkEditor(appearanceOnly = false) {
    if (working || el("draft-review")?.open || !el("editor-normal") || parked) return;
    const contents = document.createDocumentFragment();
    const body = el("panel-body");
    parked = {
      contents, title: el("panel-title").textContent, message: el("panel-message").textContent,
      focus: lastEditorFocus,
      scroll: [...body.querySelectorAll("*")].filter(n => n.scrollTop).map(n => [n, n.scrollTop])
    };
    contents.append(...body.childNodes);
    editorTools(false);
    if (appearanceOnly) {
      returnToEditor = resumeEditor;
      appearancePanel();
      el("close-panel").textContent = "返回编辑";
      el("close-panel").focus();
    } else {
      el("panel").close();
      mode("normal");
      el("return-drafts").focus();
    }
  }

  function resumeEditor() {
    if (!parked) return;
    const saved = parked;
    parked = null;
    el("panel-body").replaceChildren(saved.contents);
    el("panel-title").textContent = saved.title;
    el("panel-message").textContent = saved.message;
    el("close-panel").textContent = "关闭";
    editorTools(true);
    if (!el("panel").open) el("panel").showModal();
    el("save-all").dispatchEvent(new Event("editor-resumed"));
    for (const [node, value] of saved.scroll) node.scrollTop = value;
    if (saved.focus?.getClientRects().length) saved.focus.focus({preventScroll: true});
    else el("search").focus();
    renderStatus();
  }

  function layout() {
    if (!compact.matches) monitorPane = false;
    if (!narrow.matches) el("pro-view").dataset.pane = "detail";
    el("pro-view").dataset.monitor = String(monitorPane);
    el("show-monitor").textContent = monitorPane ? "参数" : "监控";
    el("show-monitor").setAttribute("aria-pressed", String(monitorPane));
    syncMonitor();
  }

  function monitorVisible() {
    return root.dataset.mode === "pro" && !el("panel").open && !el("finish-rule").open &&
      !el("management").open && el("pro-view").dataset.pane === "detail" &&
      (!compact.matches || monitorPane);
  }

  function showDetail(focus = true) {
    el("pro-view").dataset.pane = "detail";
    layout();
    if (narrow.matches && focus) el("browse-plans").focus();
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

  function renderStatus() {
    const current = active();
    const state = home.status || {};
    el("refresh").disabled = working || busy || !api;
    const appearanceButton = document.querySelector("header [data-tool=appearance]");
    appearanceButton.disabled = working || busy || !api?.operation;
    if (home.unknown && el("save-all")) {
      el("save-all").disabled = true;
      el("save-setting").disabled = true;
    }
    if (home.unknown && el("reveal")) el("reveal").disabled = el("restore-visibility").disabled = true;
    el("current").dataset.verified = String(!!current);
    el("live-plan").setAttribute("aria-label", "当前启用 · " + (current?.name || "无法确认") + " · " + reason());
    el("reason").textContent = reason();
    el("verify").hidden = !["failed", "partial"].includes(planStatus);
    el("verify").disabled = busy || working;
    const back = el("return-drafts");
    back.hidden = !parked || root.dataset.mode !== "normal";
    back.textContent = (draftCount ? "有 " + draftCount + " 项待保存，" : "") + "返回编辑";
    const restore = el("restore-plan");
    const previous = home.previous;
    if (state.engaged && !state.overridden) {
      setPrevious(restore, find(state.restore), () => restoreRound(state.round), "现在恢复并跳过本轮");
    } else if (previous && current?.id === previous.from) {
      const target = find(previous.to);
      setPrevious(restore, target, () => runAction(async () => {
        if (!confirm("恢复上一个计划“" + target.name + "”？")) return;
        await api.restore_previous(previous.from, previous.to);
        await update();
        return active()?.id === previous.to ? "已恢复“" + target.name + "”。" : "恢复后未能核对，请刷新。";
      }), "恢复上一个计划");
    } else setPrevious(restore);
    const summary = home.summary || (api?.home_status ? "正在读取规则状态…" : "自动切换已关闭");
    const target = state.enabled ? "→ " + (find(state.target)?.name || "待核对") : "";
    const configure = el("configure-rule");
    const off = state.enabled === false && !home.unknown && !state.paused && !state.issue;
    const waiting = state.enabled && !state.engaged && !state.paused && !state.issue && !home.unknown;
    el("rule-summary").textContent = off ? "设置自动切换" : summary;
    el("rule-target").textContent = off ? "已关闭" : target;
    configure.dataset.waiting = String(!!waiting);
    if (el("rule-runtime")) el("rule-runtime").textContent = summary;
    configure.title = [summary, target, "自动切换与托盘"].filter(Boolean).join(" · ");
    configure.setAttribute("aria-label", "自动切换与托盘 · " + summary + " " + target);
    el("automation").dataset.warning = String(!!(home.unknown || state.paused || state.issue));
    el("control-rule").hidden = !state.enabled;
    el("control-rule").disabled = working || busy || (state.paused && home.unknown);
    el("control-rule").textContent = state.paused ? "继续监测" : "暂停";
    el("apply-preview").disabled = !scenario?.ready || busy || working || !current || !!home.unknown;
    for (const button of el("scenarios").children) {
      const key = button.dataset.preset;
      const pressed = scenario?.key === key;
      const copies = Object.entries(home.copies || {}).filter(([id, info]) => info.preset === key && find(id));
      const now = copies.find(([id]) => current?.id === id);
      const badges = [];
      if (pressed) badges.push("已选中");
      if (now) badges.push("当前启用");
      if (now?.[1].custom || (!now && copies.some(([, v]) => v.custom))) badges.push(now ? "自定义" : "有自定义副本");
      button.querySelector("small").textContent = badges.join(" · ");
      button.setAttribute("aria-pressed", String(pressed));
      button.dataset.current = String(!!now);
      button.disabled = busy || working || !current || !!home.unknown || !api?.preview_scenario;
    }
    el("normal-view").dataset.preview = String(!!scenario);
    el("scenario-preview").hidden = !scenario;
    for (const name of ["normal", "pro"]) el("mode-" + name).disabled = working || busy;
  }

  async function sync() {
    if (!api?.home_status) return;
    const request = ++statusSequence;
    try {
      const data = await api.home_status();
      if (request !== statusSequence) return;
      home = data;
      if (home.unknown) {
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
    if (focus) document.querySelector('[data-preset="' + key + '"]').focus();
  }

  function impact(data) {
    const body = el("preview-impact");
    body.replaceChildren();
    const available = data.options.filter(o => o.stamp);
    const choices = [["", "请选择处理方式"]];
    const labels = {verified: "复用已核对的副本", custom: "使用自定义副本", sameName: "使用同名计划", base: "使用已符合的计划"};
    data.options.forEach((item, i) => {
      const title = labels[item.kind] + " · " + item.name + (item.active ? "（当前启用）" : "");
      if (item.stamp) choices.push([item.id, (data.options.length > 1 ? (i + 1) + ". " : "") + title]);
      else body.append(element("p", item.name + " 的参数无法核对，不能直接复用。", "notice"));
    });
    if (data.create) choices.push(["new", "创建新副本 · " + data.newName]);
    let select;
    if (data.options.length && (choices.length > 2 || !data.default) && choices.length > 1) {
      body.append(element("p", "已有自定义、同名或多个候选计划。复用只切换计划，保留已有参数。"));
      select = selector(body, "选择要启用的计划", choices, data.default);
      select.id = "scenario-choice";
      select.onchange = draw;
    }
    const note = element("div");
    body.append(note);
    function draw() {
      const choice = select?.value ?? data.default;
      const item = available.find(o => o.id === choice);
      note.replaceChildren();
      scenario.choice = choice;
      scenario.ready = (choice === "new" && data.create) || (!!item && !item.active);
      if (choice === "new") {
        note.append(element("p", "将以“" + data.baseName + "”为基础，新建并启用“" + data.newName +
          "”。只修改副本中的 " + data.targets.length + " 项设置，核对通过后才启用。"));
        const details = element("details");
        details.append(element("summary", "查看将调整的设置"), element("p", data.targets.map(t =>
          t.Name + "（" + (t.Ac != null && t.Dc != null ? "接电和电池" : t.Ac != null ? "接电" : "电池") + "）").join("、")));
        note.append(details);
      } else if (item) {
        note.append(element("p", (item.active ? "当前已启用" : "将直接启用") + "“" + item.name + "”。不会重写参数或创建副本。"));
      } else if (choices.length === 1) {
        note.append(element("p", data.unavailable || "本机没有可安全应用的参数。可在专业模式查看设备支持情况。", "notice"));
      }
      if (choice && !item?.active) note.append(element("p", "应用后可恢复“" + data.previousName + "”。", "muted"));
      if (data.skipped.length) {
        const details = element("details");
        details.append(element("summary", "本机有 " + data.skipped.length + " 项不完全支持，跳过不可用部分"));
        for (const row of data.skipped) details.append(element("p", row.name + " · " + row.reason));
        note.append(details);
      }
      el("apply-preview").textContent = item?.active ? "当前已启用" : choice === "new" ? "创建并应用" : "确认应用";
      renderStatus();
    }
    draw();
  }

  function preview(button) {
    const key = button.dataset.preset;
    const request = ++previewSequence;
    scenario = {key};
    el("preview-title").textContent = button.querySelector("strong").textContent;
    el("tradeoff").textContent = button.querySelector("span span").textContent;
    el("preview-impact").textContent = "正在核对设备和已有计划…";
    el("preview-copy").scrollTop = 0;
    el("apply-preview").textContent = "确认应用";
    renderStatus();
    if (!button.getClientRects().length) el("cancel-preview").focus();
    // Only one read can own the native operation guard. Drop superseded reads.
    previewQueue = previewQueue.then(async () => {
      if (request !== previewSequence) return;
      try {
        const data = await api.preview_scenario(key);
        if (request !== previewSequence) return;
        scenario.token = data.token;
        impact(data);
      } catch (error) {
        if (request === previewSequence) el("preview-impact").textContent = "无法预览，请返回重试。" + text(error);
      }
    });
  }

  function applyPreview() {
    if (!scenario?.ready || busy || working) return;
    const {key, token, choice} = scenario;
    scenario.ready = false;
    el("apply-preview").disabled = true;
    el("preview-impact").textContent = "正在应用并核对，完成前请勿重复提交。";
    return runAction(async () => {
      try {
        const result = await api.apply_scenario(key, token, choice);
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
      } finally {
        cancelPreview(false);
        setTimeout(() => document.querySelector('[data-preset="' + key + '"]').focus(), 0);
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
    body.append(element("h3", "当前启用 · " + (active()?.name || "尚未确认")), element("p", reason()),
      element("p", home.summary || "自动切换已关闭"));
    const rule = home.settings?.AutoSwitch;
    if (rule?.TargetPlan) {
      body.append(element("p", "规则目标 · " + (find(rule.TargetPlan)?.name || "待核对") +
        "。检测到 " + rule.Processes.join("、") + " 时切换。全部退出 " + rule.CooldownSeconds +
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
  }

  // Coalesce native notifications that arrive during a confirmed operation.
  function needRefresh() {
    visibleRefresh = true;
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
    if (el("panel").open || working) {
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
    if (action === "behavior") return tool(action);
  }

  function init() {
    el("mode-normal").onclick = () => mode("normal");
    el("mode-pro").onclick = el("return-drafts").onclick = () => mode("pro");
    el("editor-normal").onclick = () => parkEditor();
    el("editor-appearance").onclick = () => parkEditor(true);
    el("live-plan").onclick = statusPanel;
    el("control-rule").onclick = ruleControl;
    el("verify").onclick = () => update();
    el("cancel-preview").onclick = () => cancelPreview();
    el("apply-preview").onclick = applyPreview;
    for (const button of el("scenarios").children) button.onclick = () => preview(button);
    el("browse-plans").onclick = () => {
      el("pro-view").dataset.pane = "plans";
      layout();
      el("back-to-plan").focus();
    };
    el("back-to-plan").onclick = () => showDetail();
    el("show-monitor").onclick = () => { monitorPane = !monitorPane; layout(); };
    el("manage-plan").onclick = () => {
      el("management").showModal();
      syncMonitor();
    };
    el("management").addEventListener("close", syncMonitor);
    document.addEventListener("focusin", e => {
      if (el("panel-body").contains(e.target) && el("search")) lastEditorFocus = e.target;
    });
    document.addEventListener("keydown", e => {
      if (e.key !== "Escape" || working || el("panel").open || el("finish-rule").open) return;
      if (scenario) { e.preventDefault(); cancelPreview(); }
      else if (el("pro-view").dataset.pane === "plans") showDetail();
    });
    compact.addEventListener("change", layout);
    narrow.addEventListener("change", layout);
    window.addEventListener("focus", checkOnReturn);
  }

  return {init, mode, renderStatus, sync, afterAction, needRefresh, openFromTray, showDetail, monitorVisible, decision,
    restoreRound, editorTools, isParked: () => !!parked, cancelPreview, unknown: () => !!home.unknown,
    ruleState: () => ({summary: home.summary, paused: home.status?.paused})};
})();
