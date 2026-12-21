function element(tag, text = "", className = "") {
  const node = document.createElement(tag);
  node.textContent = text;
  node.className = className;
  return node;
}

function field(parent, title, control) {
  const label = element("label", title);
  label.append(control);
  parent.append(label);
  return control;
}

function checkbox(parent, title, checked = false) {
  const label = element("label");
  const box = element("input");
  box.type = "checkbox";
  box.checked = checked;
  label.append(box, " " + title);
  parent.append(label);
  return box;
}

function selector(parent, title, entries, current) {
  const select = field(parent, title, element("select"));
  select.append(...entries.map(([id, text]) => option(id, text)));
  if (current != null) select.value = current;
  return select;
}

function planOptions() {
  return plans.map(p => {
    const same = plans.filter(q => q.name === p.name);
    const note = same.length < 2 ? "" : " · 同名 " + (same.indexOf(p) + 1) +
      (p.active ? "（当前启用）" : "");
    return [p.id, p.name + note];
  });
}

function formatted(setting, value) {
  if (value == null) return "—";
  const choice = setting.Choices?.find(c => c.Value === value);
  if (choice?.Name) return choice.Name + " (" + value + ")";
  if (isTimeSetting(setting) || /^(秒|seconds?)$/i.test(setting.Unit)) {
    const time = value === 0 && !isTimeSetting(setting) ? "0 秒" : duration(value);
    return time + " (" + value + ")";
  }
  return String(value) + (setting.Unit || "");
}

function recipeRow(parent, item) {
  const row = element("section", "", "recipe-row");
  const info = element("div");
  const check = checkbox(info, item.Category + " · " + item.Name, item.Selected);
  info.append(element("small", item.Description), element("p", item.Note || "可正常应用", "muted"));
  row.append(info);
  parent.append(row);
  if (!item.Ac || !item.Dc) {
    check.disabled = true;
    return () => null;
  }
  const controls = {};
  for (const side of ["Ac", "Dc"]) {
    const title = (side === "Ac" ? "接通电源" : "使用电池") + " · " +
      formatted(item, item[side].Current) + " →";
    let input;
    if (item.Choices.length) {
      input = selector(row, title, item.Choices.map(c => [c.Value, formatted(item, c.Value)]),
        item[side].Target);
    } else {
      input = field(row, title, element("input"));
      Object.assign(input, {type: "number", required: true, min: item.Min, max: item.Max,
        step: item.Increment, value: item[side].Target});
      input.after(element("small", item.Min + "–" + item.Max + (item.Unit || "") + " · 步长 " + item.Increment));
    }
    if (item[side].Note === "保持基底") input.after(element("small", "默认保持基底"));
    input.oninput = () => { check.checked = true; };
    controls[side] = input;
  }
  return () => {
    if (!check.checked) return null;
    const result = {GroupId: item.GroupId, SettingId: item.SettingId, Name: item.Name};
    for (const [side, input] of Object.entries(controls)) {
      if (!input.checkValidity()) throw Error(item.Name + " 的目标值不符合本机范围或步长。");
      const value = Number(input.value);
      if (value !== item[side].Current) result[side] = value;
    }
    return result;
  };
}

function presetPanel(back = null) {
  const body = openPanel("从预设创建电源计划");
  if (back) {
    returnToEditor = back;
    el("close-panel").textContent = "返回规则";
  }
  return runAction(async () => {
    const presets = (await api.operation("presets", {})).value;
    const scroll = element("div", "", "recipe-list");
    const fields = element("div", "", "fields");
    const mode = selector(fields, "场景", presets.map(p => [p.Id, p.Name]));
    const base = selector(fields, "基底计划", planOptions());
    const name = field(fields, "新计划名称", element("input"));
    name.maxLength = 128;
    const summary = element("p");
    const list = element("div");
    const actions = element("div", "", "actions sticky-actions");
    const activate = back ? null : checkbox(actions, "创建后立即启用");
    if (back) actions.append(element("span", "只创建副本，不立即启用", "muted"));
    let readers, previewActive;
    const create = actionButton("创建独立计划", async () => {
      const items = readers.map(read => read()).filter(Boolean);
      const result = (await api.operation("createPreset", {
        id: base.value, name: name.value.trim(), items, activate: !!activate?.checked, preset: mode.value,
        expectedActive: activate?.checked ? previewActive : null
      })).value;
      create.disabled = true;
      if (!back) selected = result.PlanId;
      const report = [result.Complete ? (result.Activated ? "已创建并启用" : "已创建") : "创建未完整完成",
        "计划 GUID · " + result.PlanId, result.Error, ...result.Failed.map(f =>
          f.Name + " " + f.Side + " · " + f.Error)];
      if (result.Notice) report.push(result.Notice);
      if (result.Unconfirmed) {
        report.push("结果未确认，请关闭面板并刷新核对。");
        await window.workspace?.sync();
      } else {
        await update();
        if (back && result.Complete && planStatus === "ready" && plans.some(p => p.id === result.PlanId)) {
          back(result.PlanId);
          return "已创建并选中“" + result.Name + "”。取消规则设置仍会保留副本。" + (result.Notice || "");
        }
        if (back) report.push("未自动选择新副本。请返回规则并核对现有计划。");
      }
      return report.filter(Boolean).join("\n");
    });
    create.className = "primary";
    actions.append(create);
    scroll.append(fields, summary, list);
    body.append(scroll, actions);
    async function preview(reset) {
      create.disabled = true;
      previewActive = plans.find(p => p.active)?.id;
      list.replaceChildren();
      const preset = presets.find(p => p.Id === mode.value);
      if (reset) {
        base.value = preset.BaseId;
        name.value = preset.Name;
      }
      summary.textContent = preset.Scene + "。 " + preset.Summary;
      const data = (await api.operation("previewPreset", {preset: mode.value, id: base.value})).value;
      readers = data.Items.map(item => recipeRow(list, item));
      create.disabled = false;
    }
    mode.onchange = () => runAction(() => preview(true));
    base.onchange = () => runAction(() => preview(false));
    await preview(true);
  });
}

function differences(left, right) {
  const rows = new Map();
  for (const [side, settings] of [["a", left], ["b", right]]) {
    for (const s of settings) {
      const key = settingKey(s).toLowerCase();
      if (!rows.has(key)) rows.set(key, {setting: s});
      rows.get(key)[side] = s;
    }
  }
  return [...rows.values()].map(({setting, a, b}) => {
    const only = !a || !b;
    const ac = only || a.AcValue !== b.AcValue;
    const dc = only || a.DcValue !== b.DcValue;
    return {setting, a, b, only, ac, dc, diff: ac || dc};
  });
}

function comparePanel() {
  const body = openPanel("电源计划对比");
  const fields = element("div", "", "fields");
  const a = selector(fields, "计划 A", planOptions(), selected);
  const b = selector(fields, "计划 B", planOptions(), plans.find(p => p.id !== selected).id);
  const count = element("p", "", "compare-count");
  count.setAttribute("role", "status");
  const results = element("div", "", "compare-results");
  results.tabIndex = 0;
  const pages = element("nav", "", "pager");
  pages.setAttribute("aria-label", "对比结果分页");
  fields.className = "compare-plans";
  body.append(fields, count, results, pages);

  async function read(select) {
    try {
      const data = (await api.operation("snapshot", {id: select.value, hidden: true})).value;
      if (data.SettingsError) throw Error(data.SettingsError);
      if (!data.Settings?.length || (data.PlanId && data.PlanId !== select.value) ||
          data.Settings.some(s => !s.GroupId || !s.SettingId || s.AcValue == null || s.DcValue == null)) {
        throw Error("设置快照不完整。");
      }
      return data.Settings;
    } catch (error) {
      throw Error("无法读取“" + select.selectedOptions[0].text + "”。" + (error.message || String(error)));
    }
  }

  async function compare() {
    results.replaceChildren();
    pages.replaceChildren();
    count.textContent = "";
    if (a.value === b.value) {
      count.textContent = "请选择两个不同的计划";
      return;
    }
    let rows;
    try {
      // Desktop operations are exclusive. Never overlap the two snapshot requests.
      rows = differences(await read(a), await read(b)).filter(row => row.diff);
    } catch (error) {
      results.append(element("p", error.message, "notice"), actionButton("重试", compare));
      return;
    }
    if (!rows.length) {
      count.textContent = "未发现不同的设置";
      return;
    }
    count.textContent = "共 " + rows.length + " 项差异";
    const groups = new Map();
    for (const row of rows) {
      const id = row.setting.GroupId.toLowerCase();
      if (!groups.has(id)) groups.set(id, []);
      row.firstInGroup = !groups.get(id).length;
      groups.get(id).push(row);
    }
    const sorted = [...groups.values()].flat();
    displayPages(results, pages, sorted, (row, index) => {
      const item = element("section", "", "comparison");
      if (!index || row.firstInGroup) {
        item.append(element("h3", row.setting.GroupName || "未命名分类"));
      }
      item.append(element("strong", row.setting.Name || "未命名设置"));
      for (const side of ["Ac", "Dc"]) {
        if (!row[side.toLowerCase()]) continue;
        const line = element("div", "", "compare-side");
        line.append(element("span", side === "Ac" ? "插电" : "电池", "muted"));
        for (const [select, setting] of [[a, row.a], [b, row.b]]) {
          const value = element("div");
          value.append(element("span", select.selectedOptions[0].text, "muted"),
            element("b", setting ? formatted(setting, setting[side + "Value"]) : "未提供"));
          line.append(value);
        }
        item.append(line);
      }
      return item;
    });
  }
  a.onchange = b.onchange = () => runAction(compare);
  return runAction(compare);
}

function diagnosticsPanel() {
  const body = openPanel("睡眠问题诊断");
  const titles = {requests: "可能阻止睡眠的程序", lastwake: "上次唤醒来源",
    waketimers: "计划唤醒时间", a: "设备支持的睡眠状态"};
  function draw(reports) {
    body.replaceChildren();
    const content = element("div", "", "diagnostics-content");
    content.tabIndex = 0;
    content.append(element("p", "排查无法睡眠或自动唤醒。以下记录仅供排查，不能单独确定原因。", "muted"));
    const raw = element("details");
    raw.append(element("summary", "原始命令输出"));
    for (const [command, title] of Object.entries(titles)) {
      const report = reports[command];
      content.append(element("h3", title), ...report.lines.map(line => element("div", line)));
      if (report.admin) content.append(actionButton("授权查询" + title, async () => {
        reports[command] = (await api.operation("adminReport", {command})).value;
        draw(reports);
      }));
      raw.append(element("pre", "powercfg /" + command + "\n" + report.raw));
    }
    const actions = element("div", "", "actions sticky-actions");
    actions.append(actionButton("复制全部原文", async () => {
      const content = [...raw.querySelectorAll("pre")].map(pre => pre.textContent).join("\n\n");
      await navigator.clipboard.writeText(content);
      return "已复制原始输出。";
    }));
    content.append(raw);
    actions.append(actionButton("重新诊断", load));
    body.append(content, actions);
  }
  async function load() { draw((await api.operation("diagnostics", {})).value); }
  return runAction(load);
}

function behaviorPanel() {
  const title = "自动切换与托盘";
  const body = openPanel(title);
  return runAction(async () => {
    const {settings, apps, appsError} = await api.behavior();
    await window.workspace.sync();
    let auto = settings.AutoSwitch;
    const form = element("div", "", "rule-form");
    const runtime = element("p", window.workspace.ruleState().summary, "muted");
    runtime.id = "rule-runtime";
    form.append(runtime);
    const actions = element("div", "", "actions sticky-actions");
    const section = name => {
      const group = element("fieldset");
      group.append(element("legend", name));
      form.append(group);
      return group;
    };
    const appSection = section("1　选择游戏或应用");
    if (appsError) appSection.append(element("p", appsError, "notice"));
    appSection.append(element("p", "同名进程均会匹配。请选择应用本体，常驻启动器会推迟恢复。", "muted"));
    const names = field(appSection, "触发进程名（用逗号分隔）", element("input"));
    names.id = "rule-names";
    names.placeholder = "game.exe, Premiere.exe";
    names.value = auto.Processes.join(", ");
    const parse = () => new Set(names.value.split(/[,，]/).map(n => n.trim().toLowerCase()).filter(Boolean));
    const details = element("details");
    details.append(element("summary", "从正在运行的桌面应用添加"));
    const list = element("div", "", "app-list");
    const boxes = new Map();
    for (const app of apps) {
      const key = app.name.toLowerCase();
      if (boxes.has(key)) continue;
      const box = checkbox(list, app.name + " · " + app.title, auto.Processes.includes(key));
      boxes.set(key, box);
      box.onchange = () => {
        const items = parse();
        if (box.checked) items.add(key);
        else items.delete(key);
        names.value = [...items].join(", ");
        updateNames();
      };
    }
    if (!apps.length) list.append(emptyState("未发现可添加的应用，请手填进程文件名。"));
    details.append(list);
    appSection.append(details);
    const trial = element("p", "", "muted");
    trial.setAttribute("role", "status");
    const check = actionButton("仅检查匹配", async () => {
      const found = await api.check_processes([...parse()]);
      trial.textContent = found.length ? "当前命中 " + found.length + " 个名称 · " + found.join("、") :
        "当前未命中。请打开应用并核对文件名和 .exe 后缀。";
    });
    check.id = "check-processes";
    appSection.append(check, trial);

    const planSection = section("2　选择计划和恢复方式");
    const grid = element("div", "", "fields");
    const options = () => [["", "请选择计划"], ...planOptions()];
    const target = selector(grid, "进程启动时启用", options(), auto.TargetPlan);
    target.id = "rule-target-plan";
    const restore = selector(grid, "全部退出后", [["previous", "恢复触发前的计划"],
      ["plan", "切换至指定计划"]], auto.Restore);
    const fallback = selector(grid, "指定恢复计划", options(), auto.RestorePlan);
    fallback.id = "rule-fallback";
    const cooldown = field(grid, "回切冷却时间（秒）", element("input"));
    Object.assign(cooldown, {type: "number", min: 3, max: 120, value: auto.CooldownSeconds});
    const interval = selector(grid, "检查间隔（秒）", [3, 4, 5].map(n => [n, n]), auto.IntervalSeconds);
    const close = selector(grid, "点击主窗口关闭按钮时",
      [["exit", "直接退出程序"], ["tray", "最小化到系统托盘"]], settings.CloseAction);
    for (const control of [restore, cooldown, interval, close]) control.className = "short-value";
    const create = element("button", "从预设创建副本");
    create.id = "rule-create";
    create.onclick = () => {
      const scrollTop = form.scrollTop;
      presetPanel(id => {
        returnToEditor = null;
        body.replaceChildren(form, actions);
        el("close-panel").textContent = "关闭";
        el("panel-title").textContent = title;
        el("panel-message").textContent = "";
        for (const select of [target, fallback]) {
          const chosen = select === target && id ? id : select.value;
          select.replaceChildren(...options().map(([key, name]) => option(key, name)));
          select.value = chosen;
        }
        describe();
        form.scrollTop = scrollTop;
        (id ? target : create).focus();
      });
    };
    planSection.append(grid, create);
    const confirmSection = section("3　确认执行条件");
    const summary = element("p", "", "rule-summary");
    summary.id = "rule-preview";
    confirmSection.append(summary, element("p", "只改变活动电源计划。应用已运行时，保存并启用后可能在下一轮检查立即切换。", "muted"));
    const enabled = checkbox(actions, "启用进程自动切换", auto.Enabled);
    enabled.id = "rule-enabled";
    const save = actionButton("保存设置", async () => {
      const config = {Enabled: enabled.checked, TargetPlan: target.value || null, Processes: [...parse()],
        Restore: restore.value, RestorePlan: fallback.value || null, CooldownSeconds: Number(cooldown.value),
        IntervalSeconds: Number(interval.value)};
      const changed = Object.keys(config).some(key => JSON.stringify(config[key]) !== JSON.stringify(auto[key]));
      const decision = changed ? await window.workspace.decision(enabled.checked ? "替换当前规则" : "关闭自动切换") : {};
      if (decision.choice === "cancel") return "已取消。原规则仍然有效。";
      const saved = await api.save_behavior({CloseAction: close.value, AutoSwitch: config}, decision.choice, decision.round);
      auto = saved.AutoSwitch;
      names.value = auto.Processes.join(", ");
      el("auto-message").textContent = "";
      if (decision.choice === "restore") await update();
      else await window.workspace.sync();
      updateNames();
      return "设置已保存。";
    });
    save.className = "primary";
    save.id = "rule-save";
    actions.append(save);
    body.append(form, actions);

    function updateNames() {
      const items = parse();
      for (const [name, box] of boxes) box.checked = items.has(name);
      trial.textContent = "";
      describe();
    }
    function describe() {
      const fixed = restore.value === "plan";
      fallback.parentElement.hidden = !fixed;
      const process = [...parse()].join("、");
      const findName = select => plans.some(p => p.id === select.value) ? select.selectedOptions[0]?.text : null;
      const fallbackText = fixed ? "切换至“" + (findName(fallback) || "待选择") + "”" : "恢复本轮触发前的计划";
      const missing = !findName(target) || (fixed && !findName(fallback));
      const invalid = planStatus !== "ready" || missing || !process || !cooldown.value || !cooldown.checkValidity();
      summary.textContent = "每 " + interval.value + " 秒检查一次，检测到 " + (process || "待选应用") +
        " 时切换到“" + (findName(target) || "待选择") + "”。最后一个匹配进程退出后等待 " +
        (cooldown.value || "待填写") + " 秒，在下一次检查时" + fallbackText + "。" +
        (close.value === "tray" ? "关闭窗口后驻留托盘，继续监测。" : "关闭窗口将退出并结束监测。") +
        (enabled.checked && invalid ? " 请核对进程名、计划和冷却时间（3 至 120 秒）。" : "");
      save.disabled = enabled.checked && invalid;
      create.disabled = planStatus !== "ready";
      check.disabled = !process;
      save.textContent = enabled.checked ? "保存并启用" : "保存设置";
      if (window.workspace.ruleState().paused && enabled.checked && auto.Enabled) {
        summary.textContent += " 已暂停的原规则需在首页选择“继续监测”。";
        save.textContent = "保存设置";
      }
    }
    names.oninput = updateNames;
    form.addEventListener("input", describe);
    form.addEventListener("change", describe);
    enabled.onchange = () => {
      describe();
      confirmSection.scrollIntoView({block: "nearest"});
    };
    describe();
  });
}

function showHardware(data) {
  const panel = el("monitor");
  const lines = [];
  function line(title, readings, className = "") {
    const available = readings.filter(([, value]) => value != null);
    if (!available.length) return;
    const row = element("div", "", className);
    row.append(element("strong", title));
    for (const [label, value, unit = "", decimals = 0, noteClass = ""] of available) {
      const text = typeof value === "number" ? value.toFixed(decimals) : value;
      row.append(element("span", label + text + unit,
        noteClass || (value === data.thermalNote ? "thermal-note" : "")));
    }
    lines.push(row);
  }
  line("CPU", [["占用 ", data.cpu, "%"], ["平均 ", data.mean, " GHz", 2],
    ["最高 ", data.peak, " GHz", 2], ["基准 ", data.base, " GHz", 2]]);
  data.gpu.forEach((gpu, i) => line(gpu.name || "GPU " + i, [["占用 ", gpu.usage, "%"],
    ["", gpu.clock, " MHz"], ["", gpu.temperature, " ℃"], ["", gpu.watts, " W", 1],
    ["", gpu.note, "", 0, "hardware-note"]], "hardware-gpu"));
  line("供电", [["", data.power], ["电量 ", data.battery, "%"],
    [data.rate > 0 ? "充电 " : "放电 ", data.rate == null ? null : Math.abs(data.rate), " W", 1],
    ["热区 ", data.thermal, " ℃", 1], ["", data.thermalNote]]);
  panel.replaceChildren(...(lines.length ? lines : [element("span", "当前设备未提供可用读数。")]));
  panel.hidden = false;
}

let monitorTimer;
let monitorSession;
let monitorStart;
let monitorGeneration = 0;
let monitorRunning;
let samplingGeneration;
function monitorVisible() {
  return window.desktopVisible !== false && !document.hidden && api?.hardware_status &&
    (!window.workspace || window.workspace.monitorVisible());
}

async function sampleHardware(generation = monitorGeneration) {
  if (monitorSession == null || generation !== monitorGeneration ||
      samplingGeneration === generation || !monitorVisible()) return;
  samplingGeneration = generation;
  try {
    const data = await api.hardware_status(generation, monitorSession);
    if (data && generation === monitorGeneration && monitorVisible()) showHardware(data);
  } catch {
    if (generation === monitorGeneration && monitorVisible()) {
      el("monitor").textContent = "硬件读数暂时不可用。";
      el("monitor").hidden = false;
    }
  } finally {
    if (samplingGeneration === generation) samplingGeneration = undefined;
    if (generation === monitorGeneration && monitorVisible()) {
      monitorTimer = setTimeout(() => sampleHardware(generation), 1800);
    }
  }
}

function syncMonitor() {
  if (monitorSession == null) return;
  const visible = !!monitorVisible();
  if (visible === monitorRunning) return;
  monitorRunning = visible;
  monitorGeneration++;
  clearTimeout(monitorTimer);
  if (visible) sampleHardware(monitorGeneration);
  else api?.pause_hardware?.(monitorGeneration, monitorSession).catch(() => {});
}

function startMonitor() {
  if (monitorStart) return monitorStart;
  document.addEventListener("visibilitychange", syncMonitor);
  monitorStart = (async () => {
    try {
      monitorSession = await api.begin_hardware();
      if (monitorSession != null) syncMonitor();
    } catch {
      el("monitor").hidden = true;
    }
  })();
  return monitorStart;
}

window.desktopEvent = async event => {
  if (event.type === "visibility") {
    window.desktopVisible = event.visible;
    syncMonitor();
    if (event.visible) window.workspace?.needRefresh();
    return;
  }
  if (event.type === "restore-round") return window.workspace?.restoreRound(event.round);
  if (event.type === "open") {
    return window.workspace?.openFromTray(event.tool);
  }
  if (event.type === "activate") {
    if (working || busy || planStatus !== "ready") {
      el("auto-message").textContent = working || busy
        ? "正在操作，请稍后从托盘重试。"
        : "计划状态未确认，请在主窗口刷新后重试。";
      return;
    }
    selected = event.plan;
    await update(true, false, event.expected);
    return;
  }
  if (window.workspace && event.type !== "close-busy") {
    if (event.unconfirmed) {
      planStatus = "partial";
      render();
    }
    if ((event.plan || event.type === "unavailable" || event.type === "available") && !event.unconfirmed) {
      window.workspace.needRefresh();
    } else await window.workspace.sync();
    return;
  }
  el("auto-message").textContent = event.message;
  if (event.unconfirmed) {
    planStatus = "partial";
    el("message").textContent = "自动切换结果未确认，电源写入已暂停。请点击“刷新”核对。";
    render();
  } else if (event.plan && !busy && planStatus === "ready") {
    if (!plans.some(plan => plan.id === event.plan)) return update();
    for (const plan of plans) plan.active = plan.id === event.plan;
    render();
  }
};
