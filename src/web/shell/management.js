// Dialogs keep the target plan fixed while an operation is in progress.
let working = false;
let discardDraftPanel;
const modeQuery = matchMedia("(prefers-color-scheme: dark)");
const accents = {System: ["系统强调色", "AccentColor"], Ocean: ["海洋蓝", "#2563eb"],
  Forest: ["森林绿", "#16805d"], Iris: ["鸢尾紫", "#7953bf"], Amber: ["暖琥珀", "#aa630e"],
  Rose: ["玫瑰红", "#b54870"], Graphite: ["石墨灰", "#596579"]};
let appearanceWrite = Promise.resolve();
let pendingAppearance = 0;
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
  discardDraftPanel?.();
  discardDraftPanel = undefined;
  el("panel-title").textContent = title;
  const body = el("panel-body");
  body.replaceChildren();
  if (template) body.append(el(template).content.cloneNode(true));
  el("close-panel").textContent = "关闭";
  el("panel-message").textContent = "";
  if (!el("panel").open) el("panel").showModal();
  if (window.workspace) syncMonitor();
  return body;
}
function installCloseHandlers() {
  const panel = document.getElementById("panel");
  const preventBusy = e => {
    if (working) e.preventDefault();
    else discardDraftPanel?.();
  };
  panel.addEventListener("cancel", preventBusy);
  panel.querySelector("form").onsubmit = preventBusy;
  panel.addEventListener("close", () => {
    if (!panel.open) discardDraftPanel?.();
    if (window.workspace) syncMonitor();
  });
  // Keep a WebView reload from bypassing the per-plan native exit prompt.
  window.addEventListener("keydown", e => {
    if ((e.key === "F5" || e.ctrlKey && e.key.toLowerCase() === "r") &&
        (parameters.dirty() || working || pendingAppearance)) e.preventDefault();
  });
  window.addEventListener("beforeunload", e => {
    if (working || pendingAppearance) {
      e.preventDefault();
      e.returnValue = "";
    }
  });
}
installCloseHandlers();

function appearancePanel(body) {
  for (const [key, label, choices] of [
    ["Mode", "明暗模式", [["System","跟随系统"],["Light","浅色"],["Dark","深色"]]],
    ["Accent", "强调色", Object.entries(accents).map(([id, value]) => [id, value[0]])]
  ]) {
    const row = element("div", "", "preference");
    const title = element("strong", label);
    const group = element("div", "", key === "Mode" ? "theme-options" : "swatches");
    group.setAttribute("role", "radiogroup");
    group.setAttribute("aria-label", label);
    const note = element("span", "", "preference-note");
    note.setAttribute("role", "status");
    const colorName = element("span", "", "muted");
    if (key === "Accent") title.append(colorName);
    const inputs = new Map();
    function display(id) {
      inputs.get(id).checked = true;
      if (key === "Accent") colorName.textContent = accents[id][0];
    }
    for (const [id, name] of choices) {
      const choice = element("label");
      const input = element("input");
      Object.assign(input, {type: "radio", name: key, value: id});
      input.setAttribute("aria-label", name);
      inputs.set(id, input);
      const face = element("span", key === "Mode" ? name : "");
      if (key === "Accent") face.style.setProperty("--swatch", accents[id][1]);
      choice.title = name;
      choice.append(input, face);
      group.append(choice);
      input.onkeydown = event => {
        if (group.hasAttribute("aria-busy") && event.key !== "Tab") {
          event.preventDefault();
          return;
        }
        if (event.key === "Enter") {
          event.preventDefault();
          input.click();
        }
      };
      input.onchange = () => {
        display(id);
        note.textContent = "正在保存…";
        group.setAttribute("aria-busy", "true");
        pendingAppearance++;
        // Both preferences share one file. Compose each write from the last successful pair.
        appearanceWrite = appearanceWrite.then(async () => {
          const next = {...appearance, [key]: id};
          const previous = appearance;
          appearance = next;
          applyTheme();
          try {
            if (key === "Accent" && id === "System" && api.system_accent) {
              accents.System[1] = await api.system_accent();
            }
            await api.operation("setAppearance", {mode: next.Mode, accent: next.Accent});
            appearance = next;
            applyTheme();
            note.textContent = "";
          } catch (error) {
            appearance = previous;
            applyTheme();
            display(appearance[key]);
            note.textContent = "外观未保存，已恢复原值。" + (error.message || String(error));
          } finally {
            group.removeAttribute("aria-busy");
            pendingAppearance--;
          }
        });
      };
    }
    display(appearance[key]);
    row.append(title, group, note);
    body.append(row);
  }
}

async function planFile(action) {
  const result = await api.plan_file(action, selected);
  if (!result) return "";
  if (action === "export") return "已导出：" + result.value;
  selected = result.value.Id;
  parameters.invalidate();
  await update();
  return "已创建新计划：" + result.value.Name;
}

function describeDraftResult(output, result) {
  const base = plans.find(item => item.id === result.plan_id);
  output.append(element("h3", result.status === "preview_only" ? "草案可预览，未应用" : "草案需要修改"));
  output.append(element("p", "基底：" + (base?.name || "待核对") + " · " + (result.supply === "ac" ? "仅接通电源" : "仅使用电池")));
  const list = element("ul");
  output.append(list);
  return list;
}

function appendCopyPreflight(output, raw, beginCopyAction) {
  if (!api.review_draft_copy_locally) return;
  const details = element("details");
  details.append(element("summary", "核对副本条件"));
  const name = field(details, "拟用的副本名称", element("input"));
  name.type = "text";
  name.maxLength = 128;
  const answer = element("section");
  answer.setAttribute("aria-live", "polite");
  const check = actionButton("只核对，不创建", async () => {
    answer.replaceChildren();
    const result = await api.review_draft_copy_locally(raw, name.value);
    if (!details.isConnected) return "";
    answer.append(element("p", `已核对「${result.base_name}」作为基底，拟用名称「${result.copy_name}」。尚未创建副本。`));
    const list = element("ul");
    for (const row of result.changes) {
      list.append(element("li", row.name + "：" + row.before + " → " + row.after + (row.unit || "")));
    }
    answer.append(list);
    if (api.create_local_draft_copy && typeof result.review_id === "string") {
      const receipt = element("section");
      receipt.setAttribute("aria-live", "polite");
      async function showOutcome(outcome) {
        receipt.replaceChildren();
        if (!outcome || ["pending", "unknown"].includes(outcome.status)) {
          receipt.append(element("p", "结果尚未确认。请刷新核对计划，不要重复创建。"));
          if (outcome?.message) receipt.append(element("p", outcome.message));
          if (outcome?.status === "unknown") await window.workspace?.sync();
        } else if (outcome.status === "verified") {
          receipt.append(element("p", "已创建「" + outcome.copy_name + "」。创建完成时未启用，本程序没有修改基底。"));
          if (outcome.backup_path) receipt.append(element("p", "基底备份：" + outcome.backup_path));
          await update();
          if (outcome.activation === "verified") {
            receipt.append(element("p", "已单独确认并启用过此副本。关闭后可查看当前计划和恢复入口。"));
          } else if (outcome.activation) {
            receipt.append(element("p", "请查看刷新后的当前计划，不要重复提交启用。"));
          } else if (api.activate_local_draft_copy && planStatus === "ready" &&
                     plans.some(plan => plan.id === outcome.plan_id && !plan.active)) {
            const enable = actionButton("单独确认启用此副本", async () => {
              const finish = beginCopyAction?.();
              try {
                enable.disabled = true;
                let result;
                try {
                  result = await api.activate_local_draft_copy(resultId);
                } catch (error) {
                  receipt.append(element("p", error?.message || "启用未返回，请查询结果。"));
                  await window.workspace?.sync();
                  return "";
                }
                if (result?.status === "verified") {
                  await showOutcome({...outcome, activation: "verified"});
                } else if (result?.status === "cancelled") {
                  enable.disabled = false;
                  return "已取消，本程序没有切换计划。";
                }
                return "";
              } finally {
                finish?.();
              }
            });
            const resultId = result.review_id;
            receipt.append(enable);
          }
        } else {
          receipt.append(element("p", outcome.status === "partial" ?
            "副本未完整创建，本程序没有启用它。请在计划列表中核对。" : (outcome.message || "没有创建计划。")));
          if (outcome.status === "partial" && outcome.message) receipt.append(element("p", outcome.message));
        }
        if (outcome?.plan_id && ["partial", "unknown", "reconciled"].includes(outcome.status)) {
          receipt.append(element("p", "待核对的副本 GUID：" + outcome.plan_id));
        }
      }
      const readReceipt = actionButton("查询上次创建结果", async () => {
        await showOutcome(await api.local_draft_copy_result(result.review_id));
        return "";
      });
      readReceipt.hidden = true;
      const create = actionButton("请求创建副本（不启用）", async () => {
        const finish = beginCopyAction?.();
        try {
          create.disabled = true;
          readReceipt.hidden = !api.local_draft_copy_result;
          let outcome;
          try {
            outcome = await api.create_local_draft_copy(result.review_id);
          } catch {
            if (api.local_draft_copy_result) {
              try { outcome = await api.local_draft_copy_result(result.review_id); } catch {}
            }
          }
          await showOutcome(outcome);
          return "";
        } finally {
          finish?.();
        }
      });
      answer.append(create, readReceipt, receipt);
    }
    return "";
  });
  name.oninput = () => {
    check.disabled = !name.value.trim();
    answer.replaceChildren();
  };
  check.disabled = true;
  details.append(check, answer);
  output.append(details);
}

function appendAgentConfigCheck(setup, selectedConfig) {
  if (typeof api.check_agent_setup_config_locally !== "function") {
    setup.append(element("p", "当前版本无法离线核对粘贴的配置。仍可使用上面的配置预览。"));
    return {reset() {}, dispose() {}};
  }
  const section = element("details");
  section.append(element("summary", "离线核对已有配置"));
  const fileArea = element("div");
  const pick = element("button", "选择 Codex config.toml 并只读核对");
  pick.type = "button";
  fileArea.append(pick, element("p", "仅核对你选中的本机配置文件是否已有 PowerPlanManager 条目。不显示文件内容，不修改文件。"));
  if (typeof api.check_agent_setup_codex_file_locally === "function") section.append(fileArea);
  section.append(element("p", "也可只粘贴与本软件有关的配置，勿包含密钥。Codex 可粘贴对应 TOML 段；JSON 需保留 mcpServers 外层。"));
  const input = field(section, "粘贴已有配置（最多 128 KiB）", element("textarea"));
  input.className = "draft-assistant-json";
  input.rows = 4;
  input.spellcheck = false;
  input.setAttribute("autocomplete", "off");
  input.setAttribute("autocapitalize", "off");
  const check = element("button", "离线核对配置");
  check.type = "button";
  const status = element("p");
  status.setAttribute("role", "status");
  section.append(check, status);
  setup.append(section);

  const limit = 128 * 1024;
  const messages = new Map([
    ["entry_matches", "粘贴的配置项与预览一致。"],
    ["missing_entry", "粘贴的配置里未找到这一项。请核对所选客户端和配置层。"],
    ["snippet_only", "这是预览片段，不是带 mcpServers 外层的配置。请粘贴对应的条目和外层后重试。"],
    ["marked_disabled", "粘贴的条目标明已禁用。请在客户端核对是否需要启用。"],
    ["conflicting_entry", "粘贴的配置有同名项，但与预览不同。请先核对，不要覆盖。"],
    ["needs_review", "粘贴的配置有额外选项或结构不明确。请在客户端手动核对，不要覆盖。"],
    ["invalid_config", "无法解析粘贴的配置。请核对所选格式与重复项后重试。"],
    ["invalid_request", "无法核对。请先填写有效的本机路径，再粘贴配置。"],
    ["config_too_large", "配置超过 128 KiB。请只保留需要核对的部分后重试。"],
  ]);
  const fileMessages = new Map([
    ["entry_matches", "所选文件的 PowerPlanManager 条目与预览一致。"],
    ["missing_entry", "所选文件中没有 PowerPlanManager 条目；如需接入，可在客户端手动添加上方的预览项。"],
    ["marked_disabled", "所选文件中的同名条目已禁用，请在客户端核对。"],
    ["conflicting_entry", "所选文件有同名条目，但与预览不同；请在客户端核对，不要覆盖。"],
    ["needs_review", "同名条目有额外选项或结构不明确，请在客户端核对。"],
    ["invalid_config", "无法按 UTF-8 TOML 解析所选文件。"],
    ["unsupported_file", "请选一份位于本机固定 NTFS 磁盘上的普通 config.toml。"],
    ["config_too_large", "所选文件超过 128 KiB，未读取内容。"],
    ["cleanup_unknown", "无法确认文件已关闭；如需重新选择，请先关闭并重开软件。"],
    ["cancelled", "已取消选择。"],
  ]);
  const unavailable = "暂时无法核对。可重新粘贴后重试。";
  const tooLarge = () => input.value.length > limit || new TextEncoder().encode(input.value).length > limit;
  const hidden = () => document.hidden || window.desktopVisible === false;
  let generation = 0;
  let waiting = false;
  let disposed = false;
  const visible = () => !disposed && section.isConnected && section.open && setup.open &&
                        el("panel").open && !hidden();
  function refresh() {
    const selected = selectedConfig();
    check.disabled = waiting || !selected || !input.value.trim() || tooLarge();
    fileArea.hidden = !selected || selected[0] !== "codex";
    pick.disabled = waiting || fileArea.hidden;
  }
  function reset(clearText) {
    generation++;
    waiting = false;
    if (clearText) input.value = "";
    status.textContent = "";
    refresh();
  }
  input.oninput = () => {
    reset(false);
    if (tooLarge()) status.textContent = messages.get("config_too_large");
  };
  const lifecycle = new MutationObserver(changes => {
    if (changes.some(change => change.oldValue !== null)) reset(true);
  });
  for (const details of [section, setup])
    lifecycle.observe(details, {attributes: true, attributeFilter: ["open"], attributeOldValue: true});
  function resetAgentCheckIfHidden() {
    // Invalidate even if the bridge replies only after the window returns.
    if (hidden()) reset(true);
  }
  document.addEventListener("visibilitychange", resetAgentCheckIfHidden);
  window.addEventListener("ppm-desktop-visibility", resetAgentCheckIfHidden);
  check.onclick = async () => {
    // No background request or optimistic result: only this explicit button sends text.
    if (check.disabled || !visible() || !selectedConfig() || tooLarge()) return;
    const revision = ++generation;
    const selected = selectedConfig();
    const submitted = input.value;
    input.value = "";
    waiting = true;
    status.textContent = "正在本机核对…";
    refresh();
    const current = () => revision === generation && visible();
    try {
      const result = await api.check_agent_setup_config_locally(...selected, submitted);
      if (!current()) return;
      const message = result?.connection === "not_checked" && messages.get(result.status);
      status.textContent = (message || unavailable) + " 未验证客户端连通。";
    } catch {
      if (current()) status.textContent = unavailable + " 未验证客户端连通。";
    } finally {
      if (revision === generation) {
        waiting = false;
        refresh();
      }
    }
  };
  pick.onclick = async () => {
    const selected = selectedConfig();
    if (pick.disabled || !visible() || selected?.[0] !== "codex") return;
    const revision = ++generation;
    waiting = true;
    status.textContent = "请在本机选择 config.toml。";
    refresh();
    const current = () => revision === generation && visible();
    const finish = message => {
      status.textContent = message + " 未修改文件，也未验证客户端连通。";
    };
    const failed = "暂时无法安全核对所选文件。";
    try {
      const result = await api.check_agent_setup_codex_file_locally(selected[1], selected[2]);
      if (current()) finish((result?.connection === "not_checked" && fileMessages.get(result.status)) || failed);
    } catch {
      if (current()) finish(failed);
    } finally {
      if (revision === generation) {
        waiting = false;
        refresh();
      }
    }
  };
  refresh();
  return {
    reset: () => reset(true),
    dispose() {
      if (disposed) return;
      disposed = true;
      lifecycle.disconnect();
      document.removeEventListener("visibilitychange", resetAgentCheckIfHidden);
      window.removeEventListener("ppm-desktop-visibility", resetAgentCheckIfHidden);
      reset(true);
    },
  };
}

function appendAgentWorkspacePicker(area, setup, applyPaths) {
  if (typeof api.select_agent_setup_workspace_locally !== "function") return {reset() {}, dispose() {}};
  const choose = element("button", "从已有源码目录填写路径");
  choose.type = "button";
  const receipt = element("p");
  receipt.setAttribute("role", "status");
  area.append(choose, element("p", "选择含 requirements-agent.txt 的可信源码根目录。只查找其中的 .venv；其他位置请手动填写。"), receipt);
  let generation = 0;
  let disposed = false;
  const hidden = () => document.hidden || window.desktopVisible === false;
  const visible = () => !disposed && area.isConnected && setup.open && el("panel").open && !hidden();
  function reset() {
    generation++;
    choose.disabled = false;
    receipt.textContent = "";
  }
  const resetIfHidden = () => { if (hidden()) reset(); };
  const lifecycle = new MutationObserver(changes => {
    if (changes.some(change => change.oldValue !== null)) reset();
  });
  lifecycle.observe(setup, {attributes: true, attributeFilter: ["open"], attributeOldValue: true});
  document.addEventListener("visibilitychange", resetIfHidden);
  window.addEventListener("ppm-desktop-visibility", resetIfHidden);
  choose.onclick = async () => {
    if (choose.disabled || !visible()) return;
    const request = ++generation;
    const current = () => request === generation && visible();
    choose.disabled = true;
    receipt.textContent = "请在本机选择已有源码目录。";
    const unavailable = "本机无法核对所选目录，手填路径未改动。";
    try {
      const result = await api.select_agent_setup_workspace_locally();
      if (!current()) return;
      if (result?.connection === "not_checked" && result.status === "paths_found" &&
          applyPaths(result.command, result.script)) {
        receipt.textContent = "已填写路径，请核对下方配置。";
        return;
      }
      const messages = new Map([
        ["cancelled", "已取消选择，原路径保留。"],
        ["unsupported_path", "仅支持普通本机固定 NTFS 目录，不支持网络或重解析路径。原路径保留。"],
        ["layout_not_found", "没有找到约定的源码和 .venv 布局。可重新选目录或保留手填路径。"],
        ["cleanup_unconfirmed", "无法确认检查用的目录或文件已关闭。原路径保留；如需重新选择，请先关闭并重开软件。"],
        ["busy", "已有本机操作，原路径保留。"],
      ]);
      receipt.textContent = (result?.connection === "not_checked" && messages.get(result.status)) || unavailable;
    } catch {
      if (current()) receipt.textContent = unavailable;
    } finally {
      if (current()) choose.disabled = false;
    }
  };
  return {
    reset,
    dispose() {
      if (disposed) return;
      disposed = true;
      lifecycle.disconnect();
      document.removeEventListener("visibilitychange", resetIfHidden);
      window.removeEventListener("ppm-desktop-visibility", resetIfHidden);
      reset();
    },
  };
}

function appendAgentSetup(body) {
  const setup = element("details");
  setup.append(element("summary", "连接已有助手（可选）"),
    element("p", "不连接也可以在本机填写。连接需要源码目录和已安装 requirements-agent.txt 的独立 Python 环境；便携版不包含此环境。"));
  const client = selector(setup, "已有客户端", [["codex", "Codex（TOML）"], ["stdio", "其他 stdio 客户端（JSON）"]]);
  const workspaceAction = element("div");
  if (typeof api.select_agent_setup_workspace_locally === "function") setup.append(workspaceAction);
  const executable = field(setup, "独立 Python 环境的 python.exe", element("input"));
  const script = field(setup, "源码中的 query_mcp.py 路径", element("input"));
  executable.type = script.type = "text";
  executable.maxLength = script.maxLength = 520;
  executable.placeholder = "例如 C:\\PowerPlanManager\\.venv\\Scripts\\python.exe";
  script.placeholder = "例如 C:\\PowerPlanManager\\src\\query_mcp.py";
  const config = field(setup, "配置预览（只添加一项，不替换其他配置）", element("textarea"));
  config.className = "draft-assistant-json";
  config.rows = 6;
  config.readOnly = true;
  const notice = element("p");
  notice.setAttribute("role", "status");
  const steps = element("p");
  function isLocalPath(value, filename) {
    return typeof value === "string" && value.length <= 520 && /^[A-Za-z]:\\[^<>:"/|?*\u0000-\u001f]+$/.test(value) &&
      !/[\uD800-\uDFFF\u202A-\u202E\u2066-\u2069]/u.test(value) &&
      value.toLowerCase().endsWith("\\" + filename) &&
      value.slice(3).split("\\").every(part => part && !/[. ]$/.test(part));
  }
  const selectedConfig = () => {
    const python = executable.value.trim();
    const entry = script.value.trim();
    return isLocalPath(python, "python.exe") && isLocalPath(entry, "query_mcp.py") ?
      [client.value, python, entry] : null;
  };
  let configCheck;
  function refreshConfig(verifiedNotice) {
    configCheck?.reset();
    const python = executable.value.trim();
    const entry = script.value.trim();
    const codex = client.value === "codex";
    steps.textContent = codex ?
      "确认想接入的是哪个 Codex 配置，再手动追加这一段。不要替换整份 config.toml；如果已有同名段，请先核对，不要重复追加。" :
      "在支持 stdio 的客户端中新增 powerplanmanager：把 command 填作程序，args 的一项填作参数。使用 mcpServers 的 JSON 客户端只合并上面一项；如果已有同名项，不要覆盖。";
    if (!selectedConfig()) {
      config.value = "";
      notice.textContent = "请输入本机完整路径；不接受相对路径或网络路径。";
      return;
    }
    config.value = codex ?
      "[mcp_servers.powerplanmanager]\ncommand = " + JSON.stringify(python) +
      "\nargs = [" + JSON.stringify(entry) + "]" :
      JSON.stringify({powerplanmanager: {command: python, args: [entry]}}, null, 2);
    notice.textContent = verifiedNotice || "这是配置预览，未检查文件是否存在、未修改文件，也未连接助手。";
  }
  const workspace = appendAgentWorkspacePicker(workspaceAction, setup, (python, entry) => {
    if (!isLocalPath(python, "python.exe") || !isLocalPath(entry, "query_mcp.py")) return false;
    executable.value = python;
    script.value = entry;
    refreshConfig("只核对了文件位置，未验证文件内容、依赖或客户端连通。");
    return true;
  });
  executable.oninput = script.oninput = client.onchange = () => {
    workspace.reset();
    refreshConfig();
  };
  refreshConfig();
  setup.append(notice, steps,
    element("p", "在本软件“设置 → 权限”开启外部只读查询后，请在客户端调用 get_capabilities 自检。只有客户端返回有效结果才能确认连通。"),
    element("p", "客户端可读取计划标识、少量电源参数和基础监控，可能把结果发给它使用的模型；不能写系统。撤销时关闭外部只读开关，并在客户端只删除你添加的这一项。"),
    element("p", "对话示例：只改接通电源时的熄屏时间，先读本机允许值，再给我可粘贴的草案，不要应用。"));
  configCheck = appendAgentConfigCheck(setup, selectedConfig);
  body.append(setup);
  return () => { workspace.dispose(); configCheck.dispose(); };
}

function appendLastDraftCopyOutcome(body) {
  if (typeof api.latest_local_draft_copy_outcome !== "function") return;
  const area = element("section");
  const query = element("button", "查看本次会话的上次副本结果");
  query.type = "button";
  const status = element("p");
  status.setAttribute("role", "status");
  const messages = new Map([
    ["no_session_receipt", "本次会话没有可查询的记录，不代表未创建。请在计划列表中核对；不要直接重试。"],
    ["pending", "上次创建请求仍在等待本机确认或执行。请稍后查看，不要重复提交。"],
    ["verified", "上次已核对副本创建成功。创建步骤没有启用它；请在计划列表中核对现状。"],
    ["partial", "上次副本只完成了一部分，本程序未启用它。请在计划列表中核对。"],
    ["not_executed", "上次请求没有执行创建。"],
    ["unknown", "上次创建结果未确认。请在计划列表中核对，不要重复创建。"],
    ["reconciled", "上次结果曾刷新核对，但不能据此推定历史操作。请在计划列表中核对现状。"],
  ]);
  const activated = new Map([
    ["verified", "本次会话还曾单独确认并启用过副本。"],
    ["unconfirmed", "后续单独启用的结果未确认，不要重复提交。"],
    ["failed", "后续单独启用未成功。"],
  ]);
  const visible = () => area.isConnected && el("panel").open &&
                        !document.hidden && window.desktopVisible !== false;
  let generation = 0;
  query.onclick = async () => {
    if (!visible() || query.disabled) return;
    const read = ++generation;
    const current = () => read === generation && visible();
    status.textContent = "";
    query.disabled = true;
    try {
      const outcome = await api.latest_local_draft_copy_outcome();
      if (!current()) return;
      const message = messages.get(outcome?.status) || messages.get("unknown");
      const detail = outcome?.status === "verified" ? activated.get(outcome.activation) : null;
      status.textContent = detail ? message + " " + detail : message;
    } catch {
      if (current()) status.textContent = "暂时无法查询上次副本结果。此查询不会重试创建。";
    } finally {
      if (read === generation && area.isConnected) query.disabled = false;
    }
  };
  area.append(query, status);
  body.append(area);
  return () => {
    // A native action can replace or update the latest receipt even if it
    // cancels or its reply is lost. A previous lookup is no longer current.
    const action = ++generation;
    status.textContent = "";
    query.disabled = true;
    return () => {
      if (action === generation && area.isConnected) query.disabled = false;
    };
  };
}

function draftAdjustPanel(plan) {
  const body = openPanel("辅助定制");
  body.append(element("p", api.create_local_draft_copy ?
    "先预览差异。只有在本机单独确认后才创建副本，不会启用计划或上传。" :
    "只预览差异，不会保存或启用计划，也不会上传。"));
  const beginCopyAction = appendLastDraftCopyOutcome(body);
  const discardAgentConfig = appendAgentSetup(body);
  const mode = element("div", "", "actions");
  const content = element("section");
  const live = () => !working && content.isConnected && el("panel").open;
  let editorRevision = 0;
  const markEditorChanged = () => { editorRevision++; };
  content.addEventListener("input", markEditorChanged);
  content.addEventListener("change", markEditorChanged);
  const hasDraft = () => Array.from(content.querySelectorAll("[data-personal-preset-input]"))
    .some(field => field.value.trim() !== "");
  function loadPermit() {
    if (!live() || hasDraft()) return null;
    const revision = editorRevision;
    return () => revision === editorRevision && live() && !hasDraft();
  }

  let discardPersonalPresets;
  if (typeof appendPersonalPresetPicker === "function") {
    discardPersonalPresets = appendPersonalPresetPicker(body, draft => {
      if (!live()) return false;
      if (api.list_draft_parameters_locally) choose("paste", draft);
      else {
        markEditorChanged();
        content.replaceChildren();
        pastedDraftPanel(plan, content, beginCopyAction, draft, markEditorChanged);
      }
      return true;
    }, loadPermit);
  }
  body.append(mode, content);
  discardDraftPanel = () => {
    discardAgentConfig();
    discardPersonalPresets?.();
    content.replaceChildren();
  };
  if (!api.list_draft_parameters_locally) {
    return pastedDraftPanel(plan, content, beginCopyAction, "", markEditorChanged);
  }
  const local = element("button", "在本机填写");
  const paste = element("button", "粘贴助手草案");
  for (const button of [local, paste]) button.type = "button";
  mode.append(local, paste);
  function choose(view, initialDraft = "") {
    if (!live()) return;
    markEditorChanged();
    local.setAttribute("aria-pressed", String(view === "local"));
    paste.setAttribute("aria-pressed", String(view === "paste"));
    const revision = element("section");
    content.replaceChildren(revision);
    el("panel-message").textContent = "";
    if (view === "paste") {
      return pastedDraftPanel(plan, revision, beginCopyAction, initialDraft, markEditorChanged);
    }
    return guidedDraftPanel(plan, revision, beginCopyAction);
  }
  local.onclick = () => choose("local");
  paste.onclick = () => choose("paste");
  return choose("local");
}

function draftPreviewFlow(output) {
  let generation = 0;
  const reset = () => {
    generation++;
    output.replaceChildren();
  };
  async function request(submitted, stillMatching, render) {
    if (working || !output.isConnected || !el("panel").open) return;
    reset();
    const revision = generation;
    const current = () => revision === generation && output.isConnected && el("panel").open && stillMatching();
    output.append(element("p", "正在核对草案…"));
    try {
      const result = await api.preview_pasted_draft(submitted);
      if (!current()) return;
      output.replaceChildren();
      render(result, current);
    } catch {
      if (current()) output.replaceChildren(element("p", "无法核对草案。请检查 JSON 和基底后重试。"));
    }
  }
  return {reset, request};
}

function appendReviewedDraft(output, submitted, checked, beginCopyAction) {
  if (typeof appendPersonalDraftPreview === "function") {
    const save = typeof api.save_personal_preset_locally === "function" ?
      (payload, name) => api.save_personal_preset_locally(payload, name) : null;
    appendPersonalDraftPreview(output, submitted, checked, save);
  }
  appendCopyPreflight(output, submitted, beginCopyAction);
}

async function guidedDraftPanel(plan, content, beginCopyAction) {
  content.append(element("p", "基底：" + plan.name + "。每次可预览一个参数，不需要外部助手。"));
  const current = () => content.isConnected && el("panel").open;
  let result;
  try {
    result = await api.list_draft_parameters_locally(plan.id);
  } catch {
    if (current()) content.append(element("p", "暂时无法读取本机参数，请切换回来重试。"));
    return;
  }
  if (!current()) return;
  const rows = result?.plan_id === plan.id && ["available", "partial"].includes(result.status) ?
    result.settings.filter(row => row.value_status === "available" && row.allowed_values) : [];
  if (!rows.length) {
    content.append(element("p", "没有可以核对的参数。请先刷新电源计划；也可返回使用四种本地预设。"));
    return "";
  }
  const side = selector(content, "供电方式", [["", "请选择"], ["ac", "接通电源"], ["dc", "使用电池"]]);
  const parameter = selector(content, "要调整的参数",
    [["", "请选择"], ...rows.map((row, index) => [String(index), row.name])]);
  side.dataset.personalPresetInput = parameter.dataset.personalPresetInput = "guided";
  const targetArea = element("section");
  const output = element("section", "", "draft-assistant-result");
  output.setAttribute("aria-live", "polite");
  const flow = draftPreviewFlow(output);
  let target, shownRow;
  const preview = element("button", "核对并预览");
  preview.type = "button";
  preview.onclick = () => {
    if (!shownRow || !side.value || !target || !validValue(target)) return;
    const row = shownRow, supply = side.value, control = target, value = control.value;
    const submitted = JSON.stringify({schema_version: 1, plan_id: plan.id, supply, changes: [{
      group_id: row.group_id, setting_id: row.setting_id, value: Number(value), unit: row.unit
    }]});
    return flow.request(submitted,
      () => shownRow === row && side.value === supply && target === control && control.value === value,
      checked => {
        const list = describeDraftResult(output, checked);
        const domain = row.allowed_values;
        const label = value => domain.kind === "enum" ?
          (domain.choices.find(choice => choice.value === value)?.label ?? value) : value;
        for (const change of checked.changes) {
          list.append(element("li", change.name + "：" + label(change.before) + " → " + label(change.after) +
            (change.unit || "")));
        }
        for (const issue of checked.issues) list.append(element("li", issue));
        if (checked.status === "preview_only") appendReviewedDraft(output, submitted, checked, beginCopyAction);
      });
  };
  function validValue(control) {
    return /^[0-9]{1,10}$/.test(control.value) && Number(control.value) <= 4294967295 && control.checkValidity();
  }
  function refresh() {
    flow.reset();
    preview.disabled = !side.value || !target || !validValue(target);
  }
  function sync() {
    targetArea.replaceChildren();
    shownRow = parameter.value === "" ? null : rows[Number(parameter.value)];
    target = null;
    if (side.value && shownRow) {
      const current = shownRow[side.value + "_value"];
      const domain = shownRow.allowed_values;
      const unit = shownRow.unit || "";
      if (domain.kind === "enum") {
        targetArea.append(element("p", "当前值：" + (domain.choices.find(item => item.value === current)?.label ?? current)));
        target = selector(targetArea, "目标值", [["", "请选择"],
          ...domain.choices.map(item => [String(item.value), item.label])]);
      } else {
        targetArea.append(element("p", `当前值：${current}${unit}。本机范围：${domain.minimum} 至 ${domain.maximum}${unit}，步长 ${domain.step}。`));
        target = field(targetArea, "目标值（" + unit + "）", element("input"));
        target.type = "number";
        target.min = domain.minimum;
        target.max = domain.maximum;
        target.step = domain.step;
      }
      target.dataset.personalPresetInput = "guided";
      target.oninput = refresh;
      target.onchange = refresh;
    }
    refresh();
  }
  side.onchange = parameter.onchange = sync;
  content.append(targetArea, preview, output);
  sync();
  return "";
}

function pastedDraftPanel(plan, body, beginCopyAction, initialDraft = "", markEditorChanged = () => {}) {
  body.append(element("p", "粘贴助手生成或先前保留的 JSON 草案。本机会重新核对基底和参数。"));
  const example = element("details");
  const snippet = element("pre", JSON.stringify({schema_version: 1, plan_id: plan.id, supply: "ac", changes: [{
    group_id: "54533251-82be-4824-96c1-47b60b740d00", setting_id: "bc5038f7-23e0-4960-96da-33abaf5935ec",
    value: 99, unit: "%"
  }]}, null, 2));
  snippet.className = "draft-assistant-json";
  example.append(element("summary", "查看草案格式示例（不是调节建议）"), snippet);
  const input = field(body, "草案 JSON", element("textarea"));
  input.className = "draft-assistant-json";
  input.rows = 4;
  input.dataset.personalPresetInput = "pasted";
  input.placeholder = "粘贴以 { 开头的 JSON 对象";
  const output = element("section", "", "draft-assistant-result");
  output.setAttribute("aria-live", "polite");
  const flow = draftPreviewFlow(output);
  const refreshPreview = () => {
    const submitted = input.value;
    if (!submitted.trim() || submitted.length > 8192) return;
    return flow.request(submitted, () => input.value === submitted, (result, current) => {
      const list = describeDraftResult(output, result);
      for (const row of result.changes) {
        const item = element("li", row.name + "：" + row.before + " → " + row.after + (row.unit || ""));
        if (result.status === "preview_only" && Number.isInteger(row.input_index)) {
          const remove = element("button", "移除：" + row.name);
          remove.type = "button";
          remove.onclick = () => {
            if (working || !current()) return;
            const revision = JSON.parse(submitted);
            if (row.input_index < 0 || row.input_index >= revision.changes.length) return;
            revision.changes.splice(row.input_index, 1);
            input.value = revision.changes.length ? JSON.stringify(revision) : "";
            input.oninput();
            input.focus();
            if (revision.changes.length) return refreshPreview();
            output.append(element("p", "已移除最后一项。没有创建或启用电源计划。"));
          };
          item.append(" ", remove);
        }
        list.append(item);
      }
      for (const row of result.skipped || []) {
        if (row.reason === "unchanged") list.append(element("li", row.name + "：与当前值相同，不修改。"));
      }
      for (const issue of result.issues) list.append(element("li", issue));
      if (result.status === "preview_only") appendReviewedDraft(output, submitted, result, beginCopyAction);
    });
  };
  const preview = element("button", "核对并预览");
  preview.type = "button";
  preview.onclick = refreshPreview;
  preview.disabled = true;
  input.oninput = () => {
    markEditorChanged();
    flow.reset();
    const oversized = input.value.length > 8192;
    preview.disabled = oversized || !input.value.trim();
    if (oversized) output.append(element("p", "草案超过 8192 字符。没有截断或送去核对。"));
  };
  body.append(example, preview, output);
  if (initialDraft) {
    input.value = initialDraft;
    input.oninput();
    input.focus();
  }
}

async function tool(action) {
  if (working || (busy && action !== "settings")) return;
  if (el("management")?.open) el("management").close();
  if (el("tools-menu")?.open) el("tools-menu").close();
  const plan = plans.find(p => p.id === selected);
  if (action === "settings") return preferences.open();
  if (action === "preset") return presetPanel();
  if (action === "compare") return comparePanel();
  if (action === "diagnostics") return diagnosticsPanel();
  if (action === "behavior") return preferences.open("rules");
  if (action === "visibility" && plan) return openVisibility(plan);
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
  if (action === "review-plan" && api?.review_plan_locally) {
    const body = openPanel("检查当前配置 · " + plan.name);
    return runAction(async () => {
      const result = await api.review_plan_locally(plan.id);
      if (!body.isConnected || !el("panel").open) return "";
      body.append(element("p", "仅检查配置，不会写入或启用任何计划。"));
      if (!result || result.plan_id !== plan.id || !["available", "partial"].includes(result.status)) {
        body.append(element("p", "暂时无法核对这份计划。请刷新后重试。"));
        return "";
      }
      for (const [label, items, fallback] of [
        ["已确认的配置冲突", result.conflicts, "在可核对的参数里未发现冲突。"],
        ["可能的取舍", result.tradeoffs, "在可核对的参数里未发现已知取舍。"],
        ["缺少的证据", result.limitations, "没有额外的实测数据。"],
      ]) {
        body.append(element("h3", label));
        const list = element("ul");
        for (const item of items?.length ? items : [fallback]) {
          const message = typeof item === "string" ? item : item.message;
          const numbers = item?.values;
          const detail = !numbers ? "" : numbers.unit === "%" ? `（${numbers.minimum}% / ${numbers.maximum}%）` :
            `（熄屏 ${numbers.display} 秒 / 睡眠 ${numbers.sleep} 秒）`;
          list.append(element("li", message + detail));
        }
        body.append(list);
      }
      return "";
    });
  }
  if (action === "explain-settings" && api?.list_setting_explanations_locally) {
    const body = openPanel("解释参数");
    return runAction(async () => {
      const entries = await api.list_setting_explanations_locally();
      if (!body.isConnected || !el("panel").open) return "";
      body.append(element("p", "以下是通用说明，不代表本机支持的范围，也不是实测效果。"));
      for (const item of entries) {
        const detail = element("details");
        detail.append(element("summary", item.name), element("p", item.meaning),
          element("p", "取舍：" + item.tradeoff), element("p", "怎么选：" + item.guidance));
        body.append(detail);
      }
      return "";
    });
  }
  if (action === "draft-assistant" && api?.preview_pasted_draft) return draftAdjustPanel(plan);
  if (action === "technical") {
    const body = openPanel(plan.name + " · 技术详情");
    const pre = document.createElement("pre");
    body.append(pre);
    return runAction(async () => {
      const data = await parameters.snapshot(plan.id, false);
      pre.textContent = (data.Version ? "电源计划管理器 v" + data.Version + "\n\n" : "") + data.RawOutput;
      return data.SettingsError;
    });
  }
  if (["advanced", "display", "sleep"].includes(action)) return parameterEditor.open(plan, action);
  let name;
  if (action === "copy" || action === "rename") {
    name = prompt(action === "copy" ? "新计划名称" : "重命名计划（修改前自动备份）",
      action === "copy" ? plan.name + " - 副本" : plan.name);
    if (name === null) return;
  } else if (action === "delete" && !confirm("删除“" + plan.name + "”？\n" + plan.id + "\n备份成功后才会删除。")) return;
  await runAction(async () => {
    const result = await api.operation(action, {id: plan.id, expected: plan.name, name});
    parameters.invalidate(plan.id);
    if (result.value?.Id) selected = result.value.Id;
    await refreshAfterPlanCreation(action === "copy" ? result.value?.Id : undefined);
    return result.backup ? "操作完成。备份：" + result.backup : "操作完成";
  });
}

function updateTools(plan) {
  for (const button of document.querySelectorAll("[data-tool], [data-task-tool]")) {
    const action = button.dataset.tool || button.dataset.taskTool;
    if (action === "draft-assistant") button.hidden = !api?.preview_pasted_draft;
    const missingCommon = ["display", "sleep"].includes(action) &&
      (plan?.timeouts?.[action]?.ac == null && plan?.timeouts?.[action]?.dc == null);
    button.disabled = missingCommon || !api?.operation || busy ||
      (planStatus !== "ready" && !["settings", "diagnostics", "behavior"].includes(action)) ||
      (!plan && !["files","settings","diagnostics","behavior"].includes(action))
      || (action === "compare" && plans.length < 2)
      || (action === "review-plan" && !api?.review_plan_locally)
      || (action === "explain-settings" && !api?.list_setting_explanations_locally)
      || (action === "delete" && (plan?.active || plans.length <= 1));
    if (!api?.operation) button.title = "请打开桌面版使用此功能";
    else button.removeAttribute("title");
    button.onclick = () => tool(action);
  }
}
