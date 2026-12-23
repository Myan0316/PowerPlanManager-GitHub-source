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
    const source = side === "Ac" ? "接通电源" : "使用电池";
    const title = source + " · " + formatted(item, item[side].Current) + " →";
    if (item[side].Note === "保持基底" || item[side].Unsupported) {
      row.append(element("p", source + " · " + formatted(item, item[side].Current) +
        "（" + item[side].Note + "）", "muted"));
      continue;
    }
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
    if (item[side].Note) input.after(element("small", item[side].Note));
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
    return "Ac" in result || "Dc" in result ? result : null;
  };
}

function inheritedDetails(items) {
  const detail = element("details");
  detail.append(element("summary", "基底的处理器和空闲设置"));
  for (const row of items || []) {
    const format = v => formatted({...row, SettingId: row.Key.split("/")[1]}, v);
    detail.append(element("p", row.Name + "　插电 " + format(row.Ac) + " · 电池 " + format(row.Dc)));
  }
  return detail;
}

function presetPanel(back = null) {
  const body = openPanel("从预设创建电源计划");
  if (back) {
    el("close-panel").textContent = "返回规则";
  }
  return runAction(async () => {
    const presets = (await api.operation("presets", {})).value;
    const scroll = element("div", "", "recipe-list");
    const fields = element("div", "", "fields");
    const names = {performance: "高性能", quiet: "清凉静音", battery: "离电长续航", overnight: "夜间挂机"};
    const mode = selector(fields, "场景", presets.map(p => [p.Id, names[p.Id]]));
    const recipe = selector(fields, "配方", [["classic-v1", "当前默认"], ["focused-v1", "精简候选 · 待实测"]]);
    const balanced = "381b4222-f694-41f0-9685-ff5bb260df2e";
    const base = selector(fields, "基底计划", [["", "请选择基底计划"], ...planOptions()]);
    const name = field(fields, "新计划名称", element("input"));
    name.maxLength = 128;
    const summary = element("p");
    const list = element("div");
    const actions = element("div", "", "actions sticky-actions");
    const activate = back ? null : checkbox(actions, "创建后立即启用");
    if (back) actions.append(element("span", "只创建副本，不立即启用", "muted"));
    let readers = [], previewActive, token;
    const create = actionButton("创建独立计划", async () => {
      const items = readers.map(read => read()).filter(Boolean);
      if (!items.length) throw Error("没有有效变更。可以直接使用已有的计划。");
      let result;
      try {
        result = (await api.operation("createPreset", {
          id: base.value, name: name.value.trim(), items, activate: !!activate?.checked, preset: mode.value,
          expectedActive: previewActive, version: recipe.value, token
        })).value;
      } catch (error) {
        if (String(error.message).includes("预览")) create.disabled = true;
        throw error;
      }
      parameters.invalidate();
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
        await refreshAfterPlanCreation(result.Complete ? result.PlanId : undefined);
        if (back && result.Complete && planStatus === "ready" && plans.some(p => p.id === result.PlanId)) {
          el("panel").close();
          back(result.PlanId);
          return "已创建并选中“" + result.Name + "”。取消规则设置仍会保留副本。" + (result.Notice || "");
        }
        if (back) report.push("未自动选择新副本。请返回规则并核对现有计划。");
      }
      return report.filter(Boolean).join("\n");
    });
    create.className = "primary";
    actions.append(actionButton("重新预览", async () => { await update(false, false); await preview(false); }), create);
    scroll.append(fields, summary, list);
    body.append(scroll, actions);
    async function preview(reset) {
      create.disabled = true;
      previewActive = plans.find(p => p.active)?.id;
      list.replaceChildren();
      const preset = presets.find(p => p.Id === mode.value);
      if (reset) {
        base.value = plans.some(p => p.id === balanced) ? balanced : "";
        name.value = names[preset.Id] + (recipe.value === "focused-v1" ? " · 精简" : "");
      }
      summary.textContent = preset.Scene + "。 " + preset.Summary;
      if (!base.value) {
        summary.textContent = "未选择基底。建议使用本机平衡计划，不可用时请手动选择其他计划。";
        return;
      }
      const data = (await api.operation("previewPreset", {
        preset: mode.value, id: base.value, version: recipe.value
      })).value;
      token = data.Token;
      summary.textContent = data.Unavailable || (data.Summary +
        (data.Limited ? " 部分核心项不受支持，场景效果有限。" : ""));
      list.append(inheritedDetails(data.Principal));
      readers = data.Items.map(item => recipeRow(list, item));
      create.disabled = !!data.Unavailable || !data.Items.some(row => row.Ac);
    }
    mode.onchange = () => runAction(() => preview(true));
    recipe.onchange = base.onchange = () => runAction(() => preview(false));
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
      const data = await parameters.snapshot(select.value, true, {fresh: true});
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
      const [left, right] = await Promise.all([read(a), read(b)]);
      rows = differences(left, right).filter(row => row.diff);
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

let hardwareExpiry;
function expireHardware() {
  window.monitorCpuHistory?.expire();
  el("sample-time").textContent = "读数已过期";
  el("monitor").textContent = "上一批读数已隐藏，正在等待读取。";
  el("monitor").hidden = false;
}

function showHardware(data) {
  clearTimeout(hardwareExpiry);
  hardwareExpiry = undefined;
  const panel = el("monitor");
  const snapshot = data.sensorSnapshot;
  const now = Date.now();
  const observed = snapshot?.observed_at_ms;
  if (snapshot?.status === "stale" || (Number.isFinite(data.expiresAt) && data.expiresAt <= now)) {
    expireHardware();
    return;
  }
  if (!Number.isFinite(observed) || observed > now ||
      !Number.isFinite(data.expiresAt) || !Array.isArray(snapshot.metrics)) {
    el("sample-time").textContent = "无法核对读数时间";
    panel.textContent = "当前没有可确认的硬件读数。";
    panel.hidden = false;
    return;
  }
  const generation = monitorGeneration;
  const expiry = setTimeout(() => {
    if (hardwareExpiry === expiry && generation === monitorGeneration && monitorVisible()) expireHardware();
  }, data.expiresAt - now);
  hardwareExpiry = expiry;
  const lines = [];
  function line(title, readings, className = "") {
    const available = readings.filter(([, value]) => value != null);
    if (!available.length) return;
    const row = element("div", "", className);
    row.append(element("strong", title));
    for (const [label, value, unit = "", decimals = 0, noteClass = "", source] of available) {
      const text = typeof value === "number" ? value.toFixed(decimals) : value;
      const reading = element("span", label + text + unit,
        noteClass || (value === data.thermalNote ? "thermal-note" : ""));
      if (source) reading.append(element("small", " · " + source, "hardware-source"));
      row.append(reading);
    }
    lines.push(row);
  }
  const missing = "— · 当前设备未提供";
  const metric = (target, kind) => snapshot.metrics.find(row => row.target === target && row.metric === kind);
  const value = (target, kind) => {
    const row = metric(target, kind);
    return row?.status === "available" ? row.value : null;
  };
  const cpu = value("cpu.total", "utilization");
  const power = value("system.power", "power_source");
  line("供电", [["", {ac: "接通电源", battery: "使用电池"}[power] || missing],
    ["电量 ", value("battery", "charge"), "%"],
    ["", data.batteryNote], [data.rate > 0 ? "充电 " : "放电 ", data.rate == null ? null : Math.abs(data.rate), " W", 1]]);
  line("CPU", [["占用 ", cpu ?? (data.cold ? "正在采集" : missing), cpu == null ? "" : "%"],
    ["平均 ", value("cpu.total", "mean_frequency"), " GHz", 2],
    ["最高 ", value("cpu.total", "peak_frequency"), " GHz", 2], ["基准 ", data.base, " GHz", 2]]);
  const nvidia = "nvidia.nvml", pdh = "windows.pdh_gpu_engine";
  const gpuFields = [
    ["usage", "占用 ", "%", "%", 0, 100, [
      ["kernel_utilization", nvidia, "NVIDIA NVML（内核执行时段）"],
      ["busiest_engine_utilization", pdh, "Windows PDH（最忙引擎）"],
    ]],
    ["clock", "频率 ", " MHz", "MHz", 0, 100000, [["graphics_clock", nvidia, "NVIDIA NVML"]]],
    ["temperature", "温度 ", " ℃", "°C", 0, 150, [["temperature", nvidia, "NVIDIA NVML"]]],
    ["watts", "功耗 ", " W", "W", 1, 10000, [["power", nvidia, "NVIDIA NVML"]]],
  ];
  const gpus = Array.isArray(data.gpu) ? data.gpu : [];
  const memoryRows = snapshot.gpu_memory;
  const memoryContract = data.gpuMemoryContractVersion === 1 &&
    (snapshot.status === "available" || snapshot.status === "unavailable") && Array.isArray(data.gpu) &&
    gpus.length <= 32 && Number.isSafeInteger(observed) && observed >= 0 && data.expiresAt === observed + 5000;
  const unknownMemory = ["显存 ", "— · 读数不可用，来源未核实"];
  const unverifiedMemory = ["显存 ", "— · 无法核对读数"];
  const noMemory = memoryContract &&
    (memoryRows === undefined || Array.isArray(memoryRows) && memoryRows.length === 0)
    ? ["显存 ", "— · 当前没有 NVIDIA NVML 显存读数"] : unknownMemory;
  const memoryErrors = new Map([
    ["unsupported", "当前设备或驱动未提供显存读数"],
    ["permission_denied", "当前权限无法读取显存"],
    ["read_failed", "本次显存读取失败"],
    ["ambiguous_device", "无法核对 GPU 身份"],
    ["invalid_memory_info", "无法核对读数"],
  ]);
  function gpuMemory(gpu, slot) {
    if (!memoryContract) return unknownMemory;
    const raw = gpu.vram;
    const evidence = Array.isArray(memoryRows) && memoryRows.length <= 32
      ? memoryRows.filter(row => row?.target === "gpu.observation." + slot) : [];
    if (raw === undefined && gpu.sources?.vram === undefined && !evidence.length) return noMemory;
    if (raw === null && !evidence.length) return unknownMemory;
    const row = evidence.length === 1 ? evidence[0] : null;
    const rawDuplicate = gpu.possibleDuplicate;
    if (!row || !raw || typeof raw !== "object" || Array.isArray(raw) ||
        (rawDuplicate !== undefined && typeof rawDuplicate !== "boolean") ||
        // Native slots omit the flag when false. The per-slot projection
        // must always state the same boolean; absence is not evidence.
        row.possible_duplicate !== (rawDuplicate === true) ||
        (row.reason === "ambiguous_device" && rawDuplicate !== true) ||
        gpu.sources?.vram !== nvidia || row.source !== nvidia || row.unit !== "B" ||
        row.memory_scope !== "device_framebuffer" || row.used_includes_reserved !== true ||
        row.free_is_application_budget !== false || row.observed_at_ms !== observed ||
        row.time_basis !== "snapshot_read_start" || row.identity_scope !== "snapshot_only" ||
        row.status !== raw.status || row.reason !== raw.reason) return unverifiedMemory;
    if (row.status === "unavailable" && [row.total_bytes, row.used_bytes, row.free_bytes,
        raw.total_bytes, raw.used_bytes, raw.free_bytes].every(value => value === null)) {
      const reason = memoryErrors.get(row.reason);
      return reason ? ["显存 ", "— · " + reason, "", 0, "", "NVIDIA NVML"] : unverifiedMemory;
    }
    const {total_bytes: total, used_bytes: used, free_bytes: free} = row;
    if (snapshot.status !== "available" || row.status !== "available" || row.reason !== null ||
        ![total, used, free].every(value => Number.isSafeInteger(value) && value >= 0) ||
        total <= 0 || free !== total - used || total !== raw.total_bytes ||
        used !== raw.used_bytes || free !== raw.free_bytes) return unverifiedMemory;
    const inGiB = total >= 2 ** 30;
    const unit = inGiB ? " GiB" : " MiB";
    const scale = inGiB ? 2 ** 30 : 2 ** 20;
    const size = bytes => bytes > 0 && bytes / scale < 0.01
      ? "< 0.01" + unit : (bytes / scale).toFixed(2) + unit;
    return ["显存 ", "已用 " + size(used) + " / 总计 " + size(total) + " · 可用 " + size(free), "", 0, "",
      "NVIDIA NVML（已用含保留；可用不是应用配额）"];
  }
  gpus.forEach((gpu, i) => {
    if (!gpu || typeof gpu !== "object") return;
    // The target is a slot in this sample only, not a stable hardware ID.
    const group = snapshot.metrics.filter(row => row?.target === "gpu.observation." + (i + 1));
    const legacy = gpu.sources === undefined && !group.length;
    const readings = gpuFields.map(([key, label, displayUnit, unit, decimals, maximum, allowed]) => {
      const raw = gpu[key];
      if (raw == null) return [label, key === "temperature" ? missing : null];
      const unverified = [label, "— · 无法核对读数"];
      if (!Number.isFinite(raw) || raw < 0 || raw > maximum) return unverified;
      if (legacy) return [label, raw, displayUnit, decimals, "", "来源未标明"];
      const matching = group.filter(row => allowed.some(([kind]) => row.metric === kind));
      const checked = matching.length === 1 ? matching[0] : null;
      const provider = checked && allowed.find(([kind, source]) => checked.metric === kind && checked.source === source);
      if (!provider || checked.status !== "available" || checked.observed_at_ms !== observed ||
          checked.unit !== unit || checked.value !== raw ||
          (gpu.sources !== undefined && checked.source !== gpu.sources?.[key])) return unverified;
      return [label, checked.value, displayUnit, decimals, "", provider[2]];
    });
    const duplicate = gpu.possibleDuplicate === true || group.some(row => row.possible_duplicate === true);
    const note = gpu.note || (duplicate ? "此批 GPU 读数可能重复" : null);
    line(gpu.name || "GPU " + i, [...readings, gpuMemory(gpu, i + 1),
      ["", note, "", 0, "hardware-note"]], "hardware-gpu");
  });
  if (!gpus.length || data.gpuNote) line("GPU", [["", data.gpuNote || missing],
    ...(!gpus.length ? [noMemory] : [])]);
  const zone = value("system.thermal_zone", "temperature");
  const cpuTemperature = value("cpu.package", "temperature");
  line("系统热区", [["", zone, " ℃", 1], ["", zone == null ? data.thermalNote || missing : "Windows 系统热区"]]);
  line("CPU 封装温度", [["", cpuTemperature, " ℃", 1], ["", cpuTemperature == null ? "— · 暂无可信封装温度" : null]]);
  if (Number.isFinite(data.sampleMs)) {
    if (data.cold) sessionTimings.monitorStart = data.sampleMs;
    sessionTimings.monitorLatest = data.sampleMs;
  }
  el("sample-time").textContent = "采样开始于 " + new Date(observed).toLocaleTimeString();
  el("sample-time").title = (data.cold ? "初始化及首轮采样 " : "本轮采样 ") + data.sampleMs + " ms";
  panel.replaceChildren(...(lines.length ? lines : [element("span", "当前设备未提供可用读数。")]));
  panel.hidden = false;
  return snapshot.status === "available";
}

let monitorTimer;
let monitorSession;
let monitorStart;
let monitorGeneration = 0;
let monitorRunning;
let samplingGeneration;
function monitorVisible() {
  return window.desktopVisible !== false && !document.hidden && document.hasFocus?.() !== false &&
    api?.hardware_status &&
    (!window.workspace || window.workspace.monitorVisible());
}

async function sampleHardware(generation = monitorGeneration) {
  if (monitorSession == null || generation !== monitorGeneration ||
      samplingGeneration === generation || !monitorVisible()) return;
  samplingGeneration = generation;
  const session = monitorSession;
  const comparisonToken = window.monitorComparison?.sampleToken();
  const historyTicket = window.monitorCpuHistory?.sampleTicket(generation, session);
  try {
    const data = await api.hardware_status(generation, session);
    if (generation === monitorGeneration && session === monitorSession && monitorVisible()) {
      if (data) {
        const fresh = showHardware(data) === true;
        window.monitorComparison?.observe(generation, session, comparisonToken, data, fresh);
      }
      window.monitorCpuHistory?.observe(historyTicket, data);
    }
  } catch {
    if (generation === monitorGeneration && session === monitorSession && monitorVisible()) {
      window.monitorCpuHistory?.observe(historyTicket, null);
      clearTimeout(hardwareExpiry);
      hardwareExpiry = undefined;
      el("sample-time").textContent = "更新失败";
      el("monitor").textContent = "硬件读数暂时不可用，将在下一轮重新读取。";
      el("monitor").hidden = false;
    }
  } finally {
    if (samplingGeneration === generation) samplingGeneration = undefined;
    if (generation === monitorGeneration && monitorVisible()) {
      monitorTimer = setTimeout(() => sampleHardware(generation), 2000);
    }
  }
}

function syncMonitor() {
  const visible = !!monitorVisible();
  if (monitorSession == null && visible) return startMonitor();
  if (monitorSession == null || visible === monitorRunning) return;
  monitorRunning = visible;
  monitorGeneration++;
  window.monitorComparison?.lifetime(visible ? monitorGeneration : null, visible ? monitorSession : null);
  window.monitorCpuHistory?.lifetime(visible ? monitorGeneration : null, visible ? monitorSession : null);
  clearTimeout(monitorTimer);
  clearTimeout(hardwareExpiry);
  hardwareExpiry = undefined;
  if (visible) {
    el("sample-time").textContent = "正在更新…";
    el("monitor").textContent = "正在读取当前设备…";
    sampleHardware(monitorGeneration);
  } else {
    const stamp = el("sample-time");
    stamp.textContent = "已暂停";
    stamp.title = "";
    // The visible window may only have lost focus. With polling and the
    // expiry timer suspended, don't leave the last numbers on screen.
    el("monitor").textContent = "监控已暂停，继续查看时会读取新数据。";
    api?.pause_hardware?.(monitorGeneration, monitorSession).catch(() => {});
  }
}

function startMonitor() {
  if (monitorStart) return monitorStart;
  if (!monitorVisible()) return;
  el("sample-time").textContent = "正在更新…";
  el("monitor").textContent = "正在读取当前设备…";
  const task = Promise.resolve(api.begin_hardware()).then(session => {
    if (task !== monitorStart || session == null) {
      if (session != null) api.pause_hardware(monitorGeneration, session).catch(() => {});
      if (task === monitorStart) monitorStart = null;
      return;
    }
    monitorSession = session;
    syncMonitor();
  }).catch(() => {
    if (task === monitorStart) {
      el("monitor").textContent = "无法初始化基础监控，请重新进入此页。";
      el("sample-time").textContent = "不可用";
      monitorStart = null;
    }
  });
  monitorStart = task;
  return task;
}

document.addEventListener("visibilitychange", syncMonitor);
window.addEventListener("focus", syncMonitor);
window.addEventListener("blur", syncMonitor);
window.desktopEvent = async event => {
  if (event.type === "batch-progress") return parameterEditor.progress(event);
  if (event.type === "wake") {
    window.monitorCpuHistory?.reset();
    parameters.invalidate();
    window.workspace?.needRefresh();
    return;
  }
  if (event.type === "tray-error" || event.type === "close-busy") {
    el("auto-message").textContent = event.message;
    return;
  }
  if (event.type === "visibility") {
    const wasHidden = window.desktopVisible === false;
    window.desktopVisible = event.visible;
    window.dispatchEvent?.(new Event("ppm-desktop-visibility"));
    syncMonitor();
    if (!event.visible) {
      monitorStart = monitorSession = null;
      monitorRunning = false;
    } else if (wasHidden) {
      window.workspace?.needRefresh();
      if (window.workspace && parameterEditor.visible()) parameterEditor.authorization();
    }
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
    await update(true, false, event.expected, event.plan);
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
