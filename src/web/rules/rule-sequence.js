// Local-only simulation of the EXE names selected for hypothetical observations.
function appendRuleSequence(library, bridge, currentPlans) {
  const maxSteps = 12, maxSeconds = 600, maxRunning = 32;
  const unavailable = "当前桌面连接不支持启动与退出顺序预演。";
  if (typeof bridge.preview_saved_auto_rule_sequence !== "function") {
    library.append(element("p", unavailable, "muted"));
    return;
  }
  const title = "启动与退出顺序预演";
  const messages = new Map([
    ["write_unconfirmed", "上次写入结果未确认，请先刷新核对。"],
    ["drafts_unverified", "无法核对已存草稿，可重新打开预演后再试。"],
    ["drafts_changed", "已存草稿已变化，请关闭预演并重新打开。"],
    ["no_saved_drafts", "没有已存的独立草稿，请先另存一份。"],
    ["inventory_unverified", "无法完整核对电源计划，请刷新后再试。"],
    ["snapshot_changed", "读取期间计划已变化，请重新预演。"],
    ["higher_priority_unverified", "优先规则的匹配无法核对，不能改用后续规则。"],
    ["target_missing", "匹配规则的目标计划不可用，本步未按规则切换。"],
    ["restore_missing", "本轮恢复目标不可用，无法预演此步切换。"],
  ]);
  const unknown = "无法核对这次预演。请重新打开后再试。";
  const guid = value => typeof value === "string" &&
    /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/i.test(value);
  const safeLabel = (value, fallback) => typeof value === "string" && value.trim() &&
    !/[a-z]:[\\/]|\\\\|(?:^|\s)\/[^/\s]/i.test(value) ? value.trim() : fallback;
  const validTime = value => /^\d+$/.test(value) && Number(value) <= maxSeconds;
  const heading = element("h4", title);
  heading.id = "rule-sequence-title";
  heading.tabIndex = -1;
  const region = element("section", "", "rule-sequence");
  region.id = "rule-sequence";
  region.setAttribute("aria-labelledby", heading.id);
  region.hidden = true;
  const notice = element("p", "", "muted");
  notice.setAttribute("role", "status");
  const form = element("div");
  const result = element("section");
  result.setAttribute("aria-label", "顺序预演结果");
  const control = (label, action) => {
    const button = element("button", label);
    button.type = "button";
    button.onclick = action;
    return button;
  };
  const close = control("关闭顺序预演", () => dismiss());
  const tools = element("div", "", "rule-sequence-tools");
  tools.append(close);
  region.append(heading, element("p", "自己选择各时间点正在运行的应用。只做假设推演，不扫描实际进程、不保存、不启用规则，也不切换计划。"),
    tools, form, notice, result);
  const open = control(title, begin);
  open.setAttribute("aria-controls", region.id);
  open.setAttribute("aria-expanded", "false");
  library.append(open, region);
  let epoch = 0, draftRev, busy = false, locked = false;
  const otherWindow = "@other";
  const supplies = new Map([
    ["ac", ["接通电源", {source:"ac", battery_present:null}]],
    ["ac_no_battery", ["接通电源（无电池）", {source:"ac", battery_present:false}]],
    ["battery", ["使用电池", {source:"battery", battery_present:true}]],
    ["no_battery", ["设备无电池，供电来源未核对", {source:null, battery_present:false}]],
  ]);
  let rules = new Map(), candidates = [], steps, index;
  let conditional = false, conditions, pickedRule, conditionsOpen = false;
  let stepPicker, add, remove, run;

  const current = serial => serial === epoch && region.isConnected && !region.hidden && library.open &&
    !!region.closest("dialog[open]");
  function dismiss(focus = true) {
    ++epoch;
    draftRev = undefined;
    busy = locked = false;
    region.hidden = true;
    open.setAttribute("aria-expanded", "false");
    form.replaceChildren();
    result.replaceChildren();
    notice.textContent = "";
    if (focus && library.open && open.isConnected) open.focus();
  }
  library.addEventListener("toggle", () => { if (!library.open && !region.hidden) dismiss(false); });
  region.onkeydown = event => {
    if (event.key !== "Escape" || event.defaultPrevented) return;
    if (CSS.supports("selector(select:open)") && region.querySelector("select:open")) return;
    event.preventDefault();
    event.stopPropagation();
    dismiss();
  };

  function stale(message = messages.get("drafts_changed")) {
    ++epoch;
    busy = false;
    locked = true;
    form.hidden = true;
    result.replaceChildren();
    notice.textContent = message;
    heading.focus();
  }

  async function begin() {
    if (!region.hidden) { dismiss(); return; }
    region.hidden = false;
    form.hidden = true;
    open.setAttribute("aria-expanded", "true");
    heading.focus();
    notice.textContent = "正在读取已存草稿…";
    const serial = ++epoch;
    let book;
    try { book = await bridge.list_auto_rule_drafts(); }
    catch { if (current(serial)) notice.textContent = messages.get("drafts_unverified"); return; }
    if (current(serial)) populateDrafts(book);
  }

  function populateDrafts(book) {
    if (!Array.isArray(book?.rules)) { notice.textContent = unknown; return; }
    if (!book.rules.length) { notice.textContent = messages.get("no_saved_drafts"); return; }
    if (!/^[0-9a-f]{64}$/.test(book.revision)) { notice.textContent = messages.get("drafts_unverified"); return; }
    draftRev = book.revision;
    rules = new Map(book.rules.map(rule => [rule.id, rule]));
    // The existing two-argument sequence method predates these conditions.
    // Only a positive flag on the already-read draft snapshot opts in.
    conditional = book.condition_preview_available === true;
    conditions = new Map(conditional ? book.rules.filter(rule =>
      ["running", "foreground"].includes(rule.condition?.app_match) &&
      ["any", "ac", "battery"].includes(rule.condition?.power)).map(rule =>
      [rule.id, {rule_id: rule.id, app_match: rule.condition.app_match, power: rule.condition.power}]) : []);
    pickedRule = book.rules[0].id;
    conditionsOpen = false;
    // A path-based draft can contribute its EXE name, never its path. The
    // simulator still treats that match as unverified without path evidence.
    const names = new Set();
    for (const rule of book.rules) for (const match of rule.matches || []) {
      if (typeof match?.value !== "string") continue;
      const name = match.kind === "path" ? match.value.split("\\").at(-1) :
        match.kind === "name" ? match.value : "";
      if (/^[\p{L}\p{N}_ .()\[\]+&-]{1,100}\.exe$/iu.test(name)) names.add(name.toLowerCase());
    }
    candidates = [...names];
    steps = [{time: "0", running: new Set(), manual: "", foreground: "", supply: ""}];
    index = 0;
    form.hidden = false;
    draw();
    notice.textContent = "";
  }

  function submitState() {
    const times = steps.map(step => step.time);
    const valid = times[0] === "0" && times.every((value, i) =>
      validTime(value) && (!i || Number(value) > Number(times[i-1])));
    if (run) run.setAttribute("aria-disabled", String(!valid || busy || locked));
    if (add) add.disabled = steps.length >= maxSteps || !valid || Number(times.at(-1)) >= maxSeconds;
    if (remove) remove.disabled = index === 0;
    return valid;
  }
  function labelStep(item, i) {
    return "第 " + (i + 1) + " 步 · " + (validTime(item.time) ? Number(item.time) + " 秒" : "时间待填写");
  }
  function draw() {
    form.replaceChildren();
    const bar = element("div", "", "rule-sequence-tools");
    stepPicker = selector(form, "选择要编辑的步骤", steps.map((item, i) => [i, labelStep(item, i)]), index);
    stepPicker.onchange = () => { index = Number(stepPicker.value); draw(); stepPicker.focus(); };
    add = control("在末尾添加步骤", () => {
      if (add.disabled) return;
      const previous = steps.at(-1);
      steps.push({time: String(Math.min(maxSeconds, Number(previous.time) + 5)),
        running: new Set(previous.running), manual: "", foreground: previous.foreground, supply: previous.supply});
      index = steps.length - 1;
      changed();
      draw();
      stepPicker.focus();
    });
    remove = control("删除所选步骤", () => {
      if (remove.disabled) return;
      steps.splice(index, 1);
      index = Math.min(index, steps.length - 1);
      changed();
      draw();
      stepPicker.focus();
    });
    bar.append(add, remove);
    form.append(bar);
    const edit = element("fieldset");
    const step = steps[index];
    edit.append(element("legend", "第 " + (index + 1) + " 步"));
    let refreshSituation = () => {};
    const fields = conditional ? element("div", "", "rule-sequence-situation") : null;
    if (conditional) drawConditions(form, () => refreshSituation());
    if (index === 0) edit.append(element("p", "从 0 秒开始。"));
    else {
      const time = field(edit, "时间（整数秒）", element("input"));
      Object.assign(time, {type: "number", value: step.time, min: 1, max: maxSeconds, step: 1, required: true});
      time.oninput = () => {
        step.time = time.value;
        stepPicker.options[index].textContent = labelStep(step, index);
        changed();
      };
    }
    const list = element("div", "", "rule-sequence-apps");
    const pager = element("nav", "", "pager");
    pager.setAttribute("aria-label", "模拟应用分页");
    const picked = element("p");
    picked.setAttribute("role", "status");
    const count = () => { picked.textContent = "假设此刻运行：已选 " + step.running.size + " 个应用。"; };
    const drawApps = filter => {
      const filtered = candidates.filter(name => name.includes(filter));
      displayPages(list, pager, filtered, name => {
        const pick = checkbox(document.createDocumentFragment(), name, step.running.has(name));
        pick.onchange = () => {
          if (pick.checked && step.running.size >= maxRunning) {
            pick.checked = false;
            notice.textContent = "每步最多选择 " + maxRunning + " 个模拟应用。";
            return;
          }
          if (pick.checked) step.running.add(name);
          else {
            step.running.delete(name);
            if (step.foreground === name) step.foreground = "";
          }
          count();
          refreshSituation();
          changed();
        };
        return pick.parentElement;
      });
      if (!filtered.length) list.append(element("p", candidates.length ? "没有符合搜索的应用。" : "已存草稿中没有可选择的应用文件名。"));
    };
    if (candidates.length > 8) {
      const filter = field(edit, "搜索模拟应用", element("input"));
      filter.type = "search";
      filter.oninput = () => drawApps(filter.value.trim().toLowerCase());
    }
    edit.append(picked, list, pager);
    count();
    drawApps("");
    if (fields) {
      const foreground = selector(fields, "模拟前台窗口", [["", "前台无法核对"], [otherWindow, "其他窗口"]], step.foreground);
      const power = selector(fields, "模拟供电", [["", "供电无法核对"],
        ...[...supplies].map(([key, [label]]) => [key, label])], step.supply);
      foreground.setAttribute("aria-label", "模拟前台窗口");
      power.setAttribute("aria-label", "模拟供电");
      foreground.onchange = () => { step.foreground = foreground.value; changed(); };
      power.onchange = () => { step.supply = power.value; changed(); };
      refreshSituation = () => {
        const values = [...conditions.values()];
        foreground.parentElement.hidden = !values.some(row => row.app_match === "foreground");
        power.parentElement.hidden = !values.some(row => row.power !== "any");
        foreground.replaceChildren(option("", "前台无法核对"), option(otherWindow, "其他窗口"),
          ...[...step.running].map(name => option(name, name)));
        foreground.value = step.foreground;
      };
      edit.append(fields);
      refreshSituation();
    }
    const planChoices = currentPlans().filter(([id]) => guid(id)).map(([id, name], i) =>
      [id, safeLabel(name, "电源计划 " + (i + 1))]);
    if (step.manual && !planChoices.some(([id]) => id === step.manual)) {
      planChoices.push([step.manual, "上次选择的计划（待核对）"]);
    }
    if (planChoices.length) {
      const manual = selector(edit, "模拟手动选择电源计划（可选）", [["", "不手动选择"], ...planChoices], step.manual);
      manual.onchange = () => { step.manual = manual.value; changed(); };
    }
    form.append(edit);
    run = control("开始顺序预演", preview);
    form.append(run);
    submitState();
  }

  function drawConditions(parent, updateSteps) {
    const choices = element("details");
    const caption = element("summary");
    choices.append(caption, element("p", "预演从已存条件开始，也可临时修改。应用和供电条件都满足才匹配；这里不读取实际前台或供电，不改写草稿。"));
    const rule = selector(choices, "要设条件的草稿", [...rules.values()].sort((a,b) => a.order - b.order)
      .map(item => [item.id, ruleLabel(item.id)]), pickedRule);
    const app = selector(choices, "应用条件", [["running", "应用在运行"], ["foreground", "应用在前台"]]);
    const power = selector(choices, "供电条件", [["any", "不限供电"], ["ac", "接通电源才匹配"], ["battery", "使用电池才匹配"]]);
    function title() {
      caption.textContent = "加入前台与供电条件（仅预演）" + (conditions.size ? " · 已设 " + conditions.size + " 条" : "");
    }
    function drawRule() {
      const value = conditions.get(pickedRule);
      app.value = value?.app_match || "running";
      power.value = value?.power || "any";
      title();
    }
    function apply() {
      if (app.value === "running" && power.value === "any" && !rules.get(pickedRule)?.condition) conditions.delete(pickedRule);
      else conditions.set(pickedRule, {rule_id: pickedRule, app_match: app.value, power: power.value});
      title();
      updateSteps();
      changed();
    }
    choices.open = conditionsOpen;
    choices.ontoggle = () => { conditionsOpen = choices.open; };
    rule.onchange = () => { pickedRule = rule.value; drawRule(); };
    app.onchange = power.onchange = apply;
    drawRule();
    parent.append(choices);
  }

  function changed() {
    ++epoch;
    busy = false;
    result.replaceChildren();
    notice.textContent = submitState() ? "" : "从 0 秒开始，后续时间须严格递增，最多 " + maxSeconds + " 秒。";
  }

  const ruleLabel = id => {
    const match = rules.get(id);
    return match ? "优先级 " + match.order + " · " + safeLabel(match.name, "规则名称不可用") : null;
  };
  function drawResult(view, request, conditionsSent) {
    if (view?.hypothetical !== true || view.read_only !== true) { notice.textContent = unknown; return; }
    if (view.status === "blocked") {
      if (view.reason === "drafts_changed") { stale(); return; }
      notice.textContent = messages.get(view.reason) || unknown;
      return;
    }
    if (view.status !== "preview_ready" || !Array.isArray(view.steps) || view.steps.length !== request.length ||
        !view.steps.every((row, i) => row?.at_seconds === request[i].at_seconds &&
          row.manual_plan === (request[i].manual_plan ?? null))) { notice.textContent = unknown; return; }
    const findingsMatch = row => {
      const got = row.condition_findings;
      if (!Array.isArray(got) || got.length !== conditionsSent.length) return false;
      const byRule = new Map(got.map(f => [f?.rule_id, f]));
      if (!conditionsSent.every(rule => {
        const f = byRule.get(rule.rule_id);
        if (!f) return false;
        if (f.app_match !== rule.app_match || f.power !== rule.power ||
            !["matched", "not_matched", "unverified"].includes(f.app_state) ||
            !(rule.power === "any" ? f.power_state === "not_required" :
              ["met", "not_met", "unverified"].includes(f.power_state))) return false;
        const state = f.app_state === "not_matched" || f.power_state === "not_met" ? "not_matched" :
          f.app_state === "unverified" || f.power_state === "unverified" ? "unverified" : "matched";
        return f.state === state;
      })) return false;
      // Historical winners and restore rules can be inactive now. Only
      // labels about the current decision assert current condition evidence.
      const hasState = (id, state) => !byRule.has(id) || byRule.get(id).state === state;
      return ((row.status !== "switch" && row.status !== "keep") || hasState(row.winner, "matched")) &&
        (!Array.isArray(row.waiting) || row.waiting.every(id => hasState(id, "matched"))) &&
        hasState(row.unverified_rule, "unverified");
    };
    if (conditionsSent.length && !view.steps.every(findingsMatch)) {
      notice.textContent = "未收到可核对的前台与供电条件结果，没有展示这一轮计划变化。";
      return;
    }
    const labels = Object.entries(view.plan_names || {}).filter(([id]) => guid(id));
    const planName = id => {
      const label = labels.find(([key]) => key === id)?.[1];
      const display = safeLabel(label, "计划名称待核对");
      const same = labels.filter(([, name]) => name === label);
      return same.length > 1 ? display + " · 同名 " + (same.findIndex(([key]) => key === id) + 1) : display;
    };
    if (![view.initial_plan,...view.steps.flatMap(row => [row.active_before,row.active_after])]
        .every(id => labels.some(([key]) => key === id))) { notice.textContent = unknown; return; }
    const timeline = element("ol", "", "rule-sequence-results");
    for (const row of view.steps) {
      const item = element("li");
      const addLine = text => item.append(element("p", text));
      item.append(element("strong", row.at_seconds + " 秒"));
      addLine("模拟计划：「" + planName(row.active_before) + "」→「" + planName(row.active_after) + "」");
      if (row.manual_plan) addLine("模拟手动选择：「" + planName(row.manual_plan) + "」。");
      const winner = ruleLabel(row.winner), previous = ruleLabel(row.previous_winner);
      if ((row.status === "switch" || row.status === "keep") && winner) {
        const reason = row.explanation === "same_winner" ? "继续采用" :
          row.explanation === "first_winner" ? "本轮首次采用" :
          row.explanation === "handoff" && previous && row.previous_winner !== row.winner ? "从「" + previous + "」交接给" :
          "本步采用";
        addLine(reason + "「" + winner + "」。");
      } else if (row.status === "blocked") {
        addLine(messages.get(row.reason) || "根据当前证据无法预演本步。");
      } else if (row.status === "held") {
        addLine(row.reason === "manual_override" ? "本轮由手动选择接管，规则没有覆盖当前模拟计划。" :
          row.reason === "external_override" ? "本步观察到模拟计划被外部改动，规则没有覆盖。" : "本步保留模拟计划，原因待核对。");
      } else if (row.status === "cooldown") {
        addLine(row.reason === "conditions_not_met" ? "条件不再满足，仍在等待冷却。"
          : row.reason === "all_apps_exited" ? "匹配应用已退出，仍在等待冷却。" : "仍在等待冷却，原因待核对。");
      } else if (row.status === "switch" && row.reason === "restore") {
        addLine("冷却结束，本步模拟恢复。");
      } else if (row.status === "released") {
        addLine(row.reason === "manual_override" ? "本轮结束，保留手动选择的模拟计划。" :
          row.reason === "already_restored" ? "本轮结束，当前已是恢复计划。" : "本轮结束，原因待核对。");
      } else if (row.status === "idle" && row.reason === "no_match") {
        addLine("本步没有匹配的规则。");
      } else addLine("本步未确认采用的规则。");
      if (ruleLabel(row.unverified_rule)) addLine("匹配待核对：「" + ruleLabel(row.unverified_rule) + "」。");
      const waiting = Array.isArray(row.waiting) ? [...new Set(row.waiting)]
        .filter(id => id !== row.winner && rules.has(id)).sort((a,b) => rules.get(a).order - rules.get(b).order) : [];
      if (waiting.length) addLine("本步已匹配但未采用：" + waiting.map(ruleLabel).join("、") + "。");
      if (conditionsSent.length) for (const f of row.condition_findings) {
        const app = {matched:"满足", not_matched:"不满足", unverified:"待核对"}[f.app_state];
        const power = {met:"满足", not_met:"不满足", unverified:"待核对"}[f.power_state];
        const state = {matched:"满足条件", not_matched:"不满足条件", unverified:"条件待核对"}[f.state];
        addLine("「" + ruleLabel(f.rule_id) + "」" + state + "（" +
          (f.app_match === "foreground" ? "前台" : "应用运行") + "：" + app +
          (f.power === "any" ? "" : "；" + (f.power === "ac" ? "接通电源" : "使用电池") + "：" + power) + "）。");
      }
      const restore = ruleLabel(row.restore_rule);
      if (restore && labels.some(([id]) => id === row.restore_target) && Number.isInteger(row.cooldown_seconds)) {
        const basis = row.restore_basis === "explicit" ? "首个规则指定的计划" :
          row.restore_basis === "previous" ? "本轮开始前的计划" : "依据待核对";
        const policy = row.status === "held" || row.status === "blocked" || row.status === "released" ?
          "记录的恢复策略（本步不据此恢复）" : "首个采用规则的恢复策略";
        addLine(policy + "：「" + restore + "」；目标「" + planName(row.restore_target) +
          "」（" + basis + "）；冷却 " + row.cooldown_seconds + " 秒。");
      }
      timeline.append(item);
    }
    const resultTitle = element("h5", "模拟时间线");
    resultTitle.tabIndex = -1;
    result.append(resultTitle, element("p", "初始计划：「" + planName(view.initial_plan) +
      "」。只核对你填写的时间点，不预测两步之间的实际运行。"), timeline);
    notice.textContent = "预演完成，没有保存、启用或切换实际计划。";
    if (document.activeElement === run) resultTitle.focus();
  }

  async function preview() {
    if (busy || locked || !draftRev || !submitState()) return;
    const serial = ++epoch, revision = draftRev;
    const conditionsSent = conditional ? [...conditions.values()] : [];
    const foregroundNeeded = conditionsSent.some(rule => rule.app_match === "foreground");
    const supplyNeeded = conditionsSent.some(rule => rule.power !== "any");
    const request = steps.map(step => ({at_seconds: Number(step.time), running: [...step.running],
      ...(step.manual ? {manual_plan: step.manual} : {}),
      ...(foregroundNeeded ? {foreground: step.foreground === otherWindow ? {status: "other"} :
        step.running.has(step.foreground) ? {status: "app", name: step.foreground} : null} : {}),
      ...(supplyNeeded ? {power: supplies.get(step.supply)?.[1] ?? null} : {})}));
    busy = true;
    submitState();
    result.replaceChildren();
    notice.textContent = "正在预演…";
    try {
      const view = conditionsSent.length ? await bridge.preview_saved_auto_rule_sequence(request, revision, conditionsSent) :
        await bridge.preview_saved_auto_rule_sequence(request, revision);
      if (current(serial) && revision === draftRev) drawResult(view, request, conditionsSent);
    } catch { if (current(serial)) notice.textContent = unknown; }
    finally {
      if (current(serial)) {
        busy = false;
        submitState();
      }
    }
  }

  return {
    beforeDraftEdit() { if (!region.hidden) dismiss(false); },
    observeDrafts(book) {
      if (region.hidden || locked || !current(epoch)) return;
      if (!draftRev) {
        // A newer draft-list observation may finish while the initial read
        // is still pending. Supersede that read even at the same revision:
        // verification of the write state can change without draft edits.
        ++epoch;
        populateDrafts(book);
        return;
      }
      if (draftRev !== book?.revision) stale();
      else if (conditional && book?.condition_preview_available !== true) {
        stale("当前无法核对条件预演能力，请关闭预演并重新打开。");
      }
    },
  };
}
