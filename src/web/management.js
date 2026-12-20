// Dialogs keep the target plan fixed while an operation is in progress.
let working = false;
let dirty = false;
let draftCount = 0;
let returnToEditor;
let reviewBeforeClose;
function setDirty(value, count = value ? 1 : 0, review = null) {
  reviewBeforeClose = value ? review : null;
  draftCount = value ? Math.max(Number(count) || 0, 1) : 0;
  if (dirty === value) return;
  dirty = value;
  api?.mark_draft?.(value);
}
const modeQuery = matchMedia("(prefers-color-scheme: dark)");
const accents = {System: ["系统强调色", "AccentColor"], Ocean: ["海洋蓝", "#2563eb"],
  Forest: ["森林绿", "#16805d"], Iris: ["鸢尾紫", "#7953bf"], Amber: ["暖琥珀", "#aa630e"],
  Rose: ["玫瑰红", "#b54870"], Graphite: ["石墨灰", "#596579"]};
let appearance = {Mode: "System", Accent: "System"};

function applyTheme() {
  const root = document.documentElement;
  root.dataset.dark = appearance.Mode === "Dark" || (appearance.Mode === "System" && modeQuery.matches);
  root.style.setProperty("--accent", accents[appearance.Accent]?.[1] || "AccentColor");
}
modeQuery.addEventListener("change", applyTheme);

async function loadTheme() {
  try {
    appearance = (await api.operation("appearance", {})).value;
    const refreshAccent = async () => {
      if (appearance.Accent !== "System") return;
      accents.System[1] = await api.system_accent();
      applyTheme();
    };
    applyTheme();
    if (api.system_accent) await refreshAccent();
    window.addEventListener("focus", () => {
      if (!document.hidden && window.desktopVisible !== false) refreshAccent().catch(() => {});
    });
  } catch (error) { el("message").textContent = error.message; }
}

function option(value, label) { return new Option(label, value); }
function displayPages(list, controls, items, toNode = item => item, size = 8) {
  if (!controls || items.length <= size) {
    controls?.replaceChildren();
    list.start = 1;
    list.replaceChildren(...items.map(toNode));
    list.scrollTop = 0;
    return;
  }
  const previous = element("button", "上一页");
  const next = element("button", "下一页");
  const label = element("span");
  const total = Math.ceil(items.length / size);
  label.setAttribute("role", "status");
  previous.type = next.type = "button";
  controls.replaceChildren(previous, label, next);
  let current = 0;
  function draw(index) {
    current = index;
    const start = index * size;
    list.start = start + 1;
    list.replaceChildren(...items.slice(start, start + size).map(toNode));
    list.scrollTop = 0;
    label.textContent = (index + 1) + " / " + total;
    previous.disabled = index === 0;
    next.disabled = index === total - 1;
  }
  previous.onclick = () => { draw(current - 1); if (previous.disabled) next.focus(); };
  next.onclick = () => { draw(current + 1); if (next.disabled) previous.focus(); };
  draw(0);
}

function actionButton(label, action) {
  const button = document.createElement("button");
  button.textContent = label;
  button.onclick = () => runAction(action);
  return button;
}

async function runAction(action) {
  if (working) return;
  working = true;
  const dialog = el("panel");
  const body = el("panel-body");
  const main = document.querySelector("main");
  const status = dialog.open ? el("panel-message") : el("message");
  status.textContent = "正在处理，请稍候…";
  window.workspace?.renderStatus();
  body.setAttribute("aria-busy", "true");
  body.inert = true;
  main.inert = true;
  try {
    const message = await action();
    if (dialog.open || planStatus === "ready" || message) status.textContent = message || "";
  } catch (error) {
    status.textContent = error.message || String(error);
    await window.workspace?.sync();
  } finally {
    working = false;
    body.removeAttribute("aria-busy");
    body.inert = false;
    main.inert = false;
    window.workspace?.afterAction();
  }
}

function openPanel(title, template) {
  el("panel-title").textContent = title;
  const body = el("panel-body");
  body.replaceChildren();
  if (template) body.append(el(template).content.cloneNode(true));
  window.workspace?.editorTools(template === "editor-template");
  el("panel-message").textContent = "";
  if (!el("panel").open) el("panel").showModal();
  if (window.workspace) syncMonitor();
  return body;
}
function allowClose() {
  if (working) return false;
  if (!dirty || window.workspace?.isParked()) return true;
  return confirm("还有 " + draftCount + " 项待保存修改，放弃这些草稿？\n选择“取消”可返回继续编辑。");
}
function installCloseHandlers() {
  const panel = document.getElementById("panel");
  function close(e) {
    if (returnToEditor) {
      e.preventDefault();
      if (!working) { returnToEditor(); returnToEditor = null; }
    } else if (!working && reviewBeforeClose && !window.workspace?.isParked()) {
      e.preventDefault();
      reviewBeforeClose(true);
    } else if (!allowClose()) e.preventDefault();
  }
  panel.addEventListener("cancel", close);
  panel.querySelector("form").onsubmit = close;
  panel.addEventListener("close", () => {
    if (!panel.open && !window.workspace?.isParked()) setDirty(false);
    if (window.workspace) syncMonitor();
  });
  window.addEventListener("beforeunload", e => {
    if (dirty || working) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
}
installCloseHandlers();

function appearancePanel() {
  const body = openPanel("外观");
  let zone;
  if (api.set_window_size) {
    const field = document.createElement("div");
    field.textContent = "窗口尺寸（下次启动沿用）";
    const sizes = document.createElement("div");
    sizes.className = "actions window-sizes";
    sizes.setAttribute("role", "group");
    sizes.setAttribute("aria-label", "窗口尺寸");
    for (const [id, text] of [["Compact", "紧凑 800 × 560"], ["Standard", "标准 940 × 620"],
      ["Large", "宽敞 1200 × 800"]]) {
      const button = actionButton(text, async () => {
        await api.set_window_size(id);
        appearance.WindowSize = id;
        if (zone) zone.value = "none";
        for (const item of sizes.children) item.setAttribute("aria-pressed", String(item === button));
        return "已保存窗口尺寸，实际大小受屏幕可用区域限制。";
      });
      button.setAttribute("aria-pressed", String((appearance.WindowSize || "Standard") === id));
      sizes.append(button);
    }
    field.append(sizes);
    body.append(field);
  }
  if (api.set_window_zone) {
    zone = selector(body, "内置分区（按当前屏幕工作区排列）", [
      ["none", "退出分区，恢复预设窗口"], ["left", "左半屏"], ["right", "右半屏"],
      ["leftThird", "左侧三分之一"], ["middleThird", "中间三分之一"], ["rightThird", "右侧三分之一"],
      ["leftWide", "左侧三分之二"], ["rightWide", "右侧三分之二"],
      ["topLeft", "左上四分之一"], ["topRight", "右上四分之一"],
      ["bottomLeft", "左下四分之一"], ["bottomRight", "右下四分之一"]
    ]);
    zone.id = "window-zone";
    zone.disabled = true;
    api.window_zone().then(value => { zone.value = value; }).finally(() => { zone.disabled = false; });
    zone.onchange = () => runAction(async () => {
      try {
        const result = await api.set_window_zone(zone.value);
        return result === "none" ? "已恢复预设窗口。" : "已应用内置分区。本次运行有效。";
      } finally {
        zone.value = await api.window_zone();
      }
    });
    body.append(element("p", "内置分区仅调整本窗口。空间过小时请改用较大分区。", "muted"));
  }
  for (const [key, label, choices] of [
    ["Mode", "明暗模式", [["System","跟随系统"],["Light","浅色"],["Dark","深色"]]],
    ["Accent", "颜色组合", Object.entries(accents).map(([id, value]) => [id, value[0]])]
  ]) {
    const field = document.createElement("label");
    field.textContent = label;
    const select = document.createElement("select");
    select.replaceChildren(...choices.map(([id, text]) => option(id, text)));
    select.value = appearance[key];
    select.onchange = () => runAction(async () => {
      appearance[key] = select.value;
      applyTheme();
      await api.operation("setAppearance", {mode: appearance.Mode, accent: appearance.Accent});
      return "外观已保存";
    });
    field.append(select);
    body.append(field);
  }
}

async function planFile(action) {
  const result = await api.plan_file(action, selected);
  if (!result) return "";
  if (action === "export") return "已导出：" + result.value;
  selected = result.value.Id;
  await update();
  return "已创建新计划：" + result.value.Name;
}

async function tool(action) {
  if (working || busy) return;
  if (el("management")?.open) el("management").close();
  const plan = plans.find(p => p.id === selected);
  if (action === "appearance") return appearancePanel();
  if (action === "preset") return presetPanel();
  if (action === "compare") return comparePanel();
  if (action === "diagnostics") return diagnosticsPanel();
  if (action === "behavior") return behaviorPanel();
  if (action === "files") {
    const body = openPanel("备份与恢复");
    const path = document.createElement("p");
    path.textContent = "自动备份位置：%LOCALAPPDATA%\\PowerPlanManager\\Backups";
    body.append(path);
    for (const [id, label] of [["export","导出选中计划"],["import","导入计划文件"],["restore","从备份恢复为新计划"]]) {
      const button = actionButton(label, () => planFile(id));
      button.disabled = id === "export" && !plan;
      body.append(button);
    }
    body.append(actionButton("打开系统电源选项", () => api.control_panel()));
    return;
  }
  if (!plan) return;
  if (action === "technical") {
    const body = openPanel(plan.name + " · 技术详情");
    const pre = document.createElement("pre");
    body.append(pre);
    return runAction(async () => {
      const data = (await api.operation("snapshot", {id: plan.id})).value;
      pre.textContent = (data.Version ? "电源计划管理器 v" + data.Version + "\n\n" : "") + data.RawOutput;
      return data.SettingsError;
    });
  }
  if (["advanced", "display", "sleep"].includes(action)) return openEditor(plan, action);
  let name;
  if (action === "copy" || action === "rename") {
    name = prompt(action === "copy" ? "新计划名称" : "重命名计划（修改前自动备份）",
      action === "copy" ? plan.name + " - 副本" : plan.name);
    if (name === null) return;
  } else if (action === "delete" && !confirm("删除“" + plan.name + "”？\n" + plan.id + "\n备份成功后才会删除。")) return;
  await runAction(async () => {
    const result = await api.operation(action, {id: plan.id, expected: plan.name, name});
    if (result.value?.Id) selected = result.value.Id;
    await update();
    return result.backup ? "操作完成。备份：" + result.backup : "操作完成";
  });
}

function updateTools(plan) {
  for (const button of document.querySelectorAll("[data-tool]")) {
    const action = button.dataset.tool;
    const missingCommon = ["display", "sleep"].includes(action) &&
      (plan?.timeouts[action]?.ac == null && plan?.timeouts[action]?.dc == null);
    button.disabled = missingCommon || !api?.operation || busy ||
      (planStatus !== "ready" && !["appearance", "diagnostics", "behavior"].includes(action)) ||
      (!plan && !["files","appearance","diagnostics","behavior"].includes(action))
      || (action === "compare" && plans.length < 2)
      || (action === "delete" && (plan?.active || plans.length <= 1));
    if (!api?.operation) button.title = "请打开桌面版使用此功能";
    else button.removeAttribute("title");
    button.onclick = () => tool(action);
  }
}
