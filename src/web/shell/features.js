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
    if (!back) appendOnlinePresetSamples(scroll);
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
    const acUnknown = a?.AcValue === null || b?.AcValue === null;
    const dcUnknown = a?.DcValue === null || b?.DcValue === null;
    const acDiff = only || !acUnknown && a.AcValue !== b.AcValue;
    const dcDiff = only || !dcUnknown && a.DcValue !== b.DcValue;
    return {setting, a, b, only, ac: acDiff || acUnknown, dc: dcDiff || dcUnknown,
      diff: acDiff || dcDiff, unknown: acUnknown || dcUnknown};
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
      // A real snapshot can retain one unavailable AC/DC index in a
      // read-only row. Compare its known side without treating null as a value.
      const validIndex = value => value === null ||
        (Number.isInteger(value) && value >= 0 && value <= 0xffffffff);
      if (!Array.isArray(data.Settings) || !data.Settings.length || data.PlanId !== select.value ||
          data.Settings.some(s => !s?.GroupId || !s.SettingId || !validIndex(s.AcValue) || !validIndex(s.DcValue))) {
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
      rows = differences(left, right).filter(row => row.diff || row.unknown);
    } catch (error) {
      results.append(element("p", error.message, "notice"), actionButton("重试", compare));
      return;
    }
    if (!rows.length) {
      count.textContent = "未发现不同的设置";
      return;
    }
    const confirmed = rows.filter(row => row.diff).length;
    const unknown = rows.filter(row => row.unknown).length;
    count.textContent = unknown ? "共 " + confirmed + " 项已确认差异；" + unknown + " 项含无法核对的值" :
      "共 " + confirmed + " 项差异";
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
            element("b", !setting ? "未提供" : setting[side + "Value"] === null ? "无法核对" :
              formatted(setting, setting[side + "Value"])));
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
  const missing = "— · 当前设备未提供";
  const metric = (target, kind) => snapshot.metrics.find(row => row.target === target && row.metric === kind);
  const value = (target, kind) => {
    const row = metric(target, kind);
    return row?.status === "available" ? row.value : null;
  };
  function makeBar(pct, tone = "") {
    const bar = element("span", "", "hw-bar" + (tone ? " " + tone : ""));
    bar.setAttribute?.("aria-hidden", "true");
    const fill = element("i");
    const clamped = pct == null || !Number.isFinite(pct) ? 0 : Math.max(0, Math.min(100, pct));
    if (fill.style) fill.style.width = clamped.toFixed(0) + "%";
    bar.append(fill);
    return bar;
  }
  function makeKpiCard({title, badge = "", valueNodes = [], pct = null, barTone = "", subLeft = "", subRight = "", note = "", className = ""}) {
    const card = element("div", "", ("kpi-card " + className).trim());
    const top = element("div", "", "kpi-top");
    top.append(element("span", title), element("span", badge, "kpi-badge"));
    if (badge) top.title = badge;
    const val = element("div", "", "kpi-val");
    for (const part of valueNodes) {
      val.append(typeof part === "string" ? document.createTextNode(part) : part);
    }
    val.title = val.textContent;
    card.append(top, val, makeBar(pct, barTone));
    if (subLeft || subRight) {
      const sub = element("div", "", "kpi-sub");
      sub.append(element("span", subLeft), element("span", subRight));
      sub.title = [subLeft, subRight].filter(Boolean).join(" · ");
      card.append(sub);
    }
    if (note) card.append(element("div", note, "hardware-note"));
    lines.push(card);
  }

  // 1. CPU 占用 / 频率
  const cpu = value("cpu.total", "utilization");
  const cpuMean = value("cpu.total", "mean_frequency");
  const cpuPeak = value("cpu.total", "peak_frequency");
  const cpuValNodes = [];
  if (cpu != null) {
    cpuValNodes.push(element("b", cpu.toFixed(0)), element("small", "%"));
  } else {
    cpuValNodes.push(element("span", data.cold ? "正在采集" : "—", "kpi-na"));
  }
  if (cpuMean != null) {
    cpuValNodes.push(element("span", " · ", "kpi-sep"), element("b", cpuMean.toFixed(2)), element("small", " GHz"));
  }
  makeKpiCard({
    title: "CPU 占用 / 频率",
    badge: data.base != null ? "基准 " + Number(data.base).toFixed(2) + " GHz" : "处理器",
    valueNodes: cpuValNodes,
    pct: cpu ?? 0,
    subLeft: cpuMean != null ? "平均 " + cpuMean.toFixed(2) + " GHz" : (data.cold ? "等待首轮采样" : "频率未提供"),
    subRight: cpuPeak != null ? "峰值 " + cpuPeak.toFixed(2) + " GHz" : "",
    className: "hardware-cpu",
  });

  // Keep each observation and its provider separate, even when adapters may overlap.
  const nvidia = "nvidia.nvml", pdh = "windows.pdh_gpu_engine";
  const gpuFields = [
    ["usage", "%", "%", 0, 100, [
      ["kernel_utilization", nvidia, "NVIDIA NVML"],
      ["busiest_engine_utilization", pdh, "Windows PDH"],
    ]],
    ["clock", " MHz", "MHz", 0, 100000, [["graphics_clock", nvidia, "NVIDIA NVML"]]],
    ["temperature", " ℃", "°C", 0, 150, [["temperature", nvidia, "NVIDIA NVML"]]],
    ["watts", " W", "W", 1, 10000, [["power", nvidia, "NVIDIA NVML"]]],
  ];
  const gpus = Array.isArray(data.gpu) ? data.gpu : [];
  const parsedGpus = [];
  gpus.forEach((gpu, i) => {
    if (!gpu || typeof gpu !== "object") return;
    const group = snapshot.metrics.filter(row => row?.target === "gpu.observation." + (i + 1));
    const legacy = gpu.sources === undefined && !group.length;
    const parsed = {name: gpu.name || "GPU " + (i + 1), fields: {}, sources: new Set(), duplicate: false, note: ""};
    for (const [key, displayUnit, unit, decimals, maximum, allowed] of gpuFields) {
      const raw = gpu[key];
      if (raw == null) continue;
      if (!Number.isFinite(raw) || raw < 0 || raw > maximum) {
        parsed.fields[key] = {unverified: true};
        continue;
      }
      if (legacy) {
        parsed.fields[key] = {value: raw, displayUnit, decimals, source: "来源未标明"};
        parsed.sources.add("来源未标明");
        continue;
      }
      const matching = group.filter(row => allowed.some(([kind]) => row.metric === kind));
      const checked = matching.length === 1 ? matching[0] : null;
      const provider = checked && allowed.find(([kind, source]) => checked.metric === kind && checked.source === source);
      if (!provider || checked.status !== "available" || checked.observed_at_ms !== observed ||
          checked.unit !== unit || checked.value !== raw ||
          (gpu.sources !== undefined && checked.source !== gpu.sources?.[key])) {
        parsed.fields[key] = {unverified: true};
        continue;
      }
      parsed.fields[key] = {value: checked.value, displayUnit, decimals, source: provider[2]};
      parsed.sources.add(provider[2]);
    }
    parsed.duplicate = gpu.possibleDuplicate === true || group.some(row => row.possible_duplicate === true);
    parsed.note = gpu.note || "";
    parsed.hasRichTelemetry = !!(parsed.fields.temperature?.value != null || parsed.fields.clock?.value != null || parsed.fields.watts?.value != null);
    parsed.isNvml = parsed.sources.has("NVIDIA NVML");
    parsedGpus.push(parsed);
  });

  if (parsedGpus.length) {
    const primary = parsedGpus.find(g => g.isNvml) || parsedGpus.find(g => g.hasRichTelemetry) || parsedGpus[0];

    const u = primary.fields.usage;
    const t = primary.fields.temperature;
    const c = primary.fields.clock;
    const w = primary.fields.watts;
    const gpuValNodes = [];
    if (u && !u.unverified) {
      gpuValNodes.push(element("b", u.value.toFixed(u.decimals)), element("small", u.displayUnit));
    }
    if (t && !t.unverified) {
      if (gpuValNodes.length) gpuValNodes.push(element("span", " · ", "kpi-sep"));
      gpuValNodes.push(element("b", t.value.toFixed(t.decimals)), element("small", t.displayUnit));
    }
    if (!gpuValNodes.length) {
      gpuValNodes.push(element("span", data.gpuNote || "设备未提供", "kpi-na"));
    }
    const leftParts = [];
    if (c && !c.unverified) leftParts.push(c.value.toFixed(0) + " MHz");
    if (w && !w.unverified) leftParts.push(w.value.toFixed(1) + " W");
    const srcLabel = [...primary.sources].join(" / ");
    const shortName = primary.name.replace(/^NVIDIA\s+GeForce\s+/i, "").replace(/^AMD\s+Radeon(?:\(TM\))?\s+/i, "");
    makeKpiCard({
      title: "GPU 状态",
      badge: shortName,
      valueNodes: gpuValNodes,
      pct: u?.value,
      barTone: "ok",
      subLeft: leftParts.length ? leftParts.join(" · ") : (t?.unverified ? "温度无法核对" : "频率/功耗未提供"),
      subRight: srcLabel,
      className: parsedGpus.length > 1 ? "gpu-summary" : "hardware-gpu",
      note: parsedGpus.length === 1 && primary.duplicate ? primary.note || "可能重复" : "",
    });
  } else {
    makeKpiCard({
      title: "GPU 状态",
      badge: "显卡",
      valueNodes: [element("span", data.gpuNote || "未检测到读数", "kpi-na")],
      pct: 0,
      barTone: "ok",
      subLeft: missing,
      subRight: "",
      className: "hardware-gpu",
    });
  }

  // 3. 温度传感（合并系统热区与 CPU 封装温度为一张紧凑卡片）
  const zone = value("system.thermal_zone", "temperature");
  const cpuTemperature = value("cpu.package", "temperature");
  const tempValNodes = [];
  let tempPct = 0;
  let tempSubLeft = "";
  let tempSubRight = "";
  if (cpuTemperature != null) {
    tempValNodes.push(element("b", cpuTemperature.toFixed(1)), element("small", " ℃"));
    tempPct = cpuTemperature;
    tempSubLeft = "处理器封装";
    tempSubRight = zone != null ? "热区 " + zone.toFixed(1) + " ℃" : "可信传感器";
  } else if (zone != null) {
    tempValNodes.push(element("b", zone.toFixed(1)), element("small", " ℃"));
    tempPct = zone;
    tempSubLeft = "CPU 封装温度";
    tempSubRight = "暂无可信封装温度";
  } else {
    tempValNodes.push(element("span", "设备未提供", "kpi-na"));
    tempSubLeft = data.thermalNote || "ACPI 热区未提供";
    tempSubRight = "暂无可信封装温度";
  }
  makeKpiCard({
    title: cpuTemperature != null ? "CPU 封装温度" : zone != null ? "系统热区" : "温度传感",
    badge: cpuTemperature != null ? "处理器" : zone != null ? "ACPI" : "未读取",
    valueNodes: tempValNodes,
    pct: tempPct,
    barTone: "warn",
    subLeft: tempSubLeft,
    subRight: tempSubRight,
    className: "hardware-thermal",
  });

  // 4. 供电与方案
  const power = value("system.power", "power_source");
  const charge = value("battery", "charge");
  const powerLabel = {ac: "接通电源 (AC)", battery: "使用电池 (DC)"}[power] || missing;
  const activePlan = typeof plans !== "undefined" && Array.isArray(plans) ? plans.find(p => p.active)?.name : null;
  const pwrValNodes = [element("b", activePlan || (power === "ac" ? "接通电源" : power === "battery" ? "使用电池" : "待核对"), "kpi-plan-name")];
  const batRight = charge != null
    ? ("电量 " + charge.toFixed(0) + "%" + (data.rate != null ? " · " + (data.rate > 0 ? "充 " : "放 ") + Math.abs(data.rate).toFixed(1) + " W" : ""))
    : (data.batteryNote || "电池信息未提供");
  makeKpiCard({
    title: "供电与方案",
    badge: power === "ac" ? "插电" : power === "battery" ? "电池供电" : "电源",
    valueNodes: pwrValNodes,
    pct: charge,
    barTone: "ok",
    subLeft: powerLabel,
    subRight: batRight,
    className: "hardware-power",
  });
  if (parsedGpus.length > 1) {
    const labels = {usage:"占用", clock:"频率", temperature:"温度", watts:"功耗"};
    for (const gpu of parsedGpus) {
      const row = element("div", "", "hardware-gpu gpu-observation");
      const name = element("b", gpu.name);
      name.title = gpu.name;
      row.append(name);
      for (const [key, label] of Object.entries(labels)) {
        const field = gpu.fields[key];
        const cell = element("span", label + " —" + (field?.unverified ? " · 无法核对读数" : ""));
        if (field && !field.unverified) {
          cell.textContent = label + " " + field.value.toFixed(field.decimals) + field.displayUnit;
          const kind = key !== "usage" ? "" : field.source === "NVIDIA NVML" ? "（内核执行时段）" :
            field.source === "Windows PDH" ? "（最忙引擎）" : "";
          cell.append(element("small", " · " + field.source + kind, "hardware-source"));
        }
        row.append(cell);
      }
      if (gpu.duplicate || gpu.note) row.append(element("span", gpu.note || "可能重复", "hardware-note"));
      lines.push(row);
    }
  }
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
let monitorSessionInvalid = false;
let samplingGeneration;
let monitorFocused = document.hasFocus?.() !== false;
let comparisonFocused = false;
let comparisonRevision = 0;
function monitorVisible() {
  return window.desktopVisible !== false && !document.hidden && api?.hardware_status &&
    (!window.workspace || window.workspace.monitorVisible());
}

async function sampleHardware(generation = monitorGeneration) {
  if (monitorSession == null || generation !== monitorGeneration ||
      samplingGeneration === generation || !monitorVisible()) return;
  samplingGeneration = generation;
  const session = monitorSession;
  const revision = comparisonRevision;
  const focused = comparisonFocused;
  const comparisonToken = window.monitorComparison?.sampleToken();
  const historyTicket = window.monitorCpuHistory?.sampleTicket(generation, session);
  try {
    const data = await api.hardware_status(generation, session, revision, focused);
    if (generation === monitorGeneration && session === monitorSession && monitorVisible()) {
      if (data) {
        const fresh = showHardware(data) === true;
        if (focused && comparisonFocused && revision === comparisonRevision) {
          window.monitorComparison?.observe(generation, session, comparisonToken, data, fresh);
        }
      }
      window.monitorCpuHistory?.observe(historyTicket, data);
      if (!data) {
        // A native lock/suspend can revoke a session without a visible JS
        // hide event. Never keep polling the retired token or arm comparisons.
        monitorSessionInvalid = true;
        syncComparisonLifetime(true);
        clearTimeout(hardwareExpiry);
        hardwareExpiry = undefined;
        el("sample-time").textContent = "采样会话已结束";
        el("monitor").textContent = "正在重新连接实时监控…";
        api?.pause_hardware?.(generation, session)?.catch(() => {});
      }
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
      monitorTimer = setTimeout(() => {
        if (generation !== monitorGeneration || !monitorVisible()) return;
        if (monitorSessionInvalid) renewMonitor(generation, session);
        else sampleHardware(generation);
      }, 2000);
    }
  }
}

function renewMonitor(generation, session) {
  if (generation !== monitorGeneration || session !== monitorSession || !monitorVisible()) return;
  monitorStart = monitorSession = null;
  monitorRunning = false;
  startMonitor();
}

function retryMonitorStart() {
  clearTimeout(monitorTimer);
  if (monitorVisible() && monitorSession == null) {
    monitorTimer = setTimeout(() => {
      if (monitorVisible() && monitorSession == null) startMonitor();
    }, 2000);
  }
}

function syncMonitor(preserveDisclosure = false) {
  const visible = !!monitorVisible();
  if (monitorSession == null && visible) return startMonitor();
  if (monitorSession == null) return;
  if (visible === monitorRunning) return syncComparisonLifetime();
  monitorRunning = visible;
  monitorGeneration++;
  const recover = visible && preserveDisclosure === true;
  syncComparisonLifetime(true);
  window.monitorCpuHistory?.lifetime(visible ? monitorGeneration : null, visible ? monitorSession : null, recover);
  clearTimeout(monitorTimer);
  clearTimeout(hardwareExpiry);
  hardwareExpiry = undefined;
  if (visible) {
    el("sample-time").textContent = "正在更新…";
    el("monitor").textContent = "正在读取当前设备…";
    if (monitorSessionInvalid) renewMonitor(monitorGeneration, monitorSession);
    else sampleHardware(monitorGeneration);
  } else {
    const stamp = el("sample-time");
    stamp.textContent = "后台采样中";
    stamp.title = "";
    el("monitor").textContent = "重新打开实时监控后将显示最新读数。";
    api?.pause_hardware?.(monitorGeneration, monitorSession).catch(() => {});
  }
}

function startMonitor() {
  if (monitorStart) return monitorStart;
  if (!monitorVisible()) return;
  el("sample-time").textContent = "正在更新…";
  el("monitor").textContent = "正在读取当前设备…";
  const task = Promise.resolve(api.begin_hardware()).then(session => {
    if (task !== monitorStart || !Number.isSafeInteger(session) || session <= 0) {
      if (Number.isSafeInteger(session) && session > 0) api.pause_hardware(monitorGeneration, session).catch(() => {});
      if (task === monitorStart) {
        monitorStart = null;
        retryMonitorStart();
      }
      return;
    }
    const recovered = monitorSessionInvalid;
    monitorSession = session;
    monitorSessionInvalid = false;
    syncMonitor(recovered);
  }).catch(() => {
    if (task === monitorStart) {
      el("monitor").textContent = "无法初始化基础监控，请重新进入此页。";
      el("sample-time").textContent = "不可用";
      monitorStart = null;
      retryMonitorStart();
    }
  });
  monitorStart = task;
  return task;
}

function syncComparisonLifetime(viewChanged = false) {
  // A modal may suspend the opt-in comparison, but the passive view and
  // its history stay live while that WebView remains visible.
  const active = monitorRunning && !monitorSessionInvalid && monitorFocused && !document.querySelector?.("dialog[open]");
  if (!viewChanged && active === comparisonFocused) return;
  comparisonFocused = active;
  ++comparisonRevision;
  window.monitorComparison?.lifetime(active ? monitorGeneration : null,
                                     active ? monitorSession : null, comparisonRevision);
  if (monitorRunning && !active) {
    api?.suspend_monitor_comparison?.(monitorGeneration, monitorSession, comparisonRevision)
      ?.catch(() => {});
  }
}

function setMonitorFocus(focused) {
  if (focused === monitorFocused) return;
  monitorFocused = focused;
  if (monitorRunning) syncComparisonLifetime();
}

document.addEventListener("visibilitychange", syncMonitor);
window.addEventListener("focus", () => setMonitorFocus(true));
window.addEventListener("blur", () => setMonitorFocus(false));
window.desktopEvent = async event => {
  if (event.type === "batch-progress") return parameterEditor.progress(event);
  if (event.type === "wake") {
    window.dispatchEvent?.(new Event("ppm-desktop-wake"));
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
      monitorSessionInvalid = false;
      clearTimeout(monitorTimer);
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
