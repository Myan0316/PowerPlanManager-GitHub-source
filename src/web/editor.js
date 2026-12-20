const commonIds = {
  display: "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
  sleep: "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
};

function settingKey(s) { return s.GroupId + "/" + s.SettingId; }
function settingName(s) { return s.Name || s.SettingId; }
function categoryName(s) { return String(s.GroupName || "").trim() || s.GroupId; }
function isTimeSetting(s) { return !!s && Object.values(commonIds).includes(s.SettingId); }

function comparable(value) {
  const number = Number(value);
  return value !== "" && value != null && Number.isFinite(number) ? String(number) : String(value);
}
function sameValue(left, right) { return comparable(left) === comparable(right); }
function draftChanged(draft) {
  return !!draft && (!sameValue(draft.ac, draft.baseline.AcValue) ||
    !sameValue(draft.dc, draft.baseline.DcValue));
}
function changedDrafts(drafts) { return [...drafts.values()].filter(draftChanged).length; }

function matchesSetting(s, term) {
  if (!term) return true;
  return [s.Name, s.GroupName, s.GroupId, s.SettingId, settingKey(s)]
    .join(" ").toLowerCase().includes(term);
}
function categoryGroups(settings) {
  const groups = new Map();
  for (const setting of settings) {
    if (!groups.has(setting.GroupId)) {
      groups.set(setting.GroupId, {id: setting.GroupId, name: categoryName(setting), count: 0});
    }
    groups.get(setting.GroupId).count++;
  }
  return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
}
function emptyState(text) {
  const empty = document.createElement("p");
  empty.className = "empty-state";
  empty.textContent = text;
  return empty;
}
function countBadge(count) {
  const badge = document.createElement("small");
  badge.textContent = String(count);
  return badge;
}

function drawCategoryNav(container, groups, selected, onSelect, total) {
  const buttons = new Map();
  function choice(id, label, count) {
    const button = document.createElement("button");
    button.type = "button";
    button.className = "category-choice";
    button.dataset.category = id;
    button.setAttribute("aria-pressed", String(id === selected));
    button.append(document.createTextNode(label), countBadge(count));
    button.onclick = () => onSelect(id);
    buttons.set(id, button);
    return button;
  }
  container.replaceChildren(choice("", "全部分类", total),
    ...groups.map(group => choice(group.id, group.name, group.count)));
  return buttons;
}
function updateCategorySelection(buttons, selected) {
  for (const [id, button] of buttons) button.setAttribute("aria-pressed", String(id === selected));
}

function drawSettingList(container, entries, selectedKey, onSelect, showGroups, drafts) {
  const buttons = new Map();
  if (!entries.length) {
    container.replaceChildren(emptyState("没有匹配的设置。请调整搜索或分类。"));
    return buttons;
  }
  const parts = [];
  let lastGroup;
  for (const setting of entries) {
    if (showGroups && setting.GroupId !== lastGroup) {
      const heading = document.createElement("h3");
      heading.textContent = categoryName(setting);
      parts.push(heading);
      lastGroup = setting.GroupId;
    }
    const key = settingKey(setting);
    const button = document.createElement("button");
    button.type = "button";
    button.className = "setting-choice";
    button.dataset.key = key;
    button.setAttribute("aria-pressed", String(key === selectedKey));
    button.append(document.createTextNode(settingName(setting)));
    if (setting.ReadOnlyReason) {
      const readOnly = document.createElement("small");
      readOnly.className = "tag";
      readOnly.textContent = "只读";
      button.append(readOnly);
    }
    const draftTag = document.createElement("small");
    draftTag.className = "tag draft-tag";
    draftTag.textContent = draftChanged(drafts.get(key)) ? "待保存" : "";
    button.append(draftTag);
    button.onclick = () => onSelect(key);
    buttons.set(key, button);
    parts.push(button);
  }
  container.replaceChildren(...parts);
  return buttons;
}
function updateSettingSelection(buttons, selectedKey) {
  for (const [key, button] of buttons) button.setAttribute("aria-pressed", String(key === selectedKey));
}
function updateDraftTag(buttons, key, drafts) {
  const button = buttons.get(key);
  const tag = button?.querySelector(".draft-tag");
  if (tag) tag.textContent = draftChanged(drafts.get(key)) ? "待保存" : "";
}

function valueText(setting, value) {
  if (value === null || value === undefined || value === "") return "无法读取";
  if (isTimeSetting(setting)) return duration(Number(value));
  const choice = (setting.Choices || []).find(item => Number(item.Value) === Number(value));
  return choice ? choice.Name : String(value) + (setting.Unit ? " " + setting.Unit : "");
}

function editorSteps(prefix, target) {
  const stepBack = el(prefix + "step-back");
  const steps = stepBack && matchMedia("(max-width: 760px), (max-height: 505px)");
  const grid = stepBack && el("panel-body").querySelector(".editor-grid");
  function showStep(next, focus = true) {
    if (!grid) return;
    grid.dataset.step = next;
    stepBack.hidden = next === "categories";
    stepBack.textContent = next === "settings" ? "返回分类" : "返回设置";
    el(prefix + "step-name").textContent = {categories: "1　选择分类", settings: "2　选择设置",
      detail: prefix ? "3　查看影响" : "3　调整参数"}[next];
    if (!focus || !steps.matches) return;
    const button = target(next);
    if (button && !button.disabled) button.focus();
    else (stepBack.hidden ? el(prefix + "search") : stepBack).focus();
  }
  if (stepBack) stepBack.onclick = () => showStep(grid.dataset.step === "detail" ? "settings" : "categories");
  return {stepBack, steps, showStep};
}

function openEditor(plan, target) {
  returnToEditor = null;
  openPanel(plan.name + " · 高级设置", "editor-template");
  el("close-panel").textContent = "关闭";
  const drafts = new Map();
  let settings = [];
  let current;
  let currentKey;
  let preferred = commonIds[target];
  let categoryId = "";
  let categoryButtons = new Map();
  let settingButtons = new Map();
  let matchCount = 0;
  const {stepBack, steps, showStep} = editorSteps("", next =>
    next === "categories" ? categoryButtons.get(categoryId) :
      next === "settings" ? settingButtons.get(currentKey) || settingButtons.values().next().value :
        el("ac-field").firstChild);

  function updateSaveState() {
    const key = current && settingKey(current);
    const draft = key ? drafts.get(key) : null;
    const changed = draftChanged(draft);
    const count = changedDrafts(drafts);
    const readOnly = !current || !!current.ReadOnlyReason;
    const locked = !!window.workspace?.unknown();
    el("save-setting").disabled = locked || readOnly || !changed;
    el("save-all").disabled = locked || !count;
    el("draft-status").textContent = count ? count + " 项待保存" : "无待保存修改";
    el("draft-status").dataset.count = String(count);
    const others = Math.max(0, count - (changed ? 1 : 0));
    el("save-scope").textContent = current
      ? (changed ? "仅保存当前项" : "当前项没有待保存的数值修改") +
        (others ? "；其他 " + others + " 项草稿会保留。" : "；不会保存其他草稿。")
      : "请选择一个设置；已有草稿会保留。";
    setDirty(count > 0, count, reviewDrafts);
  }

  function updateDraftMarkers() {
    for (const key of drafts.keys()) updateDraftTag(settingButtons, key, drafts);
    updateDraftTag(settingButtons, currentKey, drafts);
  }

  function remember() {
    if (!current) return;
    const ac = el("ac-field").firstChild;
    const dc = el("dc-field").firstChild;
    if (!ac || !dc) return;
    const key = settingKey(current);
    const old = drafts.get(key);
    drafts.set(key, {
      ac: ac.value,
      dc: dc.value,
      raw: el("raw").checked,
      baseline: old?.baseline ?? current
    });
    updateDraftMarkers();
    updateSaveState();
  }

  function drawInputs() {
    const s = current;
    const readOnly = !s || !!s.ReadOnlyReason;
    const draft = s && drafts.get(settingKey(s));
    const time = isTimeSetting(s);
    el("raw-label").hidden = readOnly || !time;
    el("raw").checked = draft?.raw ?? false;
    el("setting-info").textContent = !s
      ? (matchCount ? "请选择一个设置查看和编辑。" : "没有匹配的设置。请调整搜索或分类。")
      : (s.ReadOnlyReason || (s.Choices?.length
        ? settingName(s) + "。按名称选择设置值。"
        : settingName(s) + "。" + (time ? "无人操作时的等待时间。" : "") +
          " 范围 " + s.Min + " 至 " + s.Max + "，步长 " + s.Increment +
          (s.Unit ? " " + s.Unit : "") + "。"));
    el("setting-guid").textContent = s ? "分类 GUID " + s.GroupId + " · 设置 GUID " + s.SettingId : "";
    for (const side of ["ac", "dc"]) {
      const field = el(side + "-field");
      field.replaceChildren();
      if (!s) continue;
      const initial = side === "ac" ? s.AcValue : s.DcValue;
      const value = draft?.[side] ?? initial;
      let choices = (s.Choices || []).map(choice => option(choice.Value, choice.Name));
      if (!readOnly && time && !el("raw").checked) {
        const values = [0, 60, 120, 300, 600, 900, 1200, 1800, 3600, 7200, 14400]
          .filter(item => item >= s.Min && item <= s.Max && (item - s.Min) % s.Increment === 0);
        values.push(Number(value));
        choices = [...new Set(values)].filter(item => Number.isFinite(item))
          .sort((a, b) => a - b).map(item => option(item, duration(item)));
      }
      const input = document.createElement(choices.length ? "select" : "input");
      if (choices.length) {
        if (!choices.some(choice => sameValue(choice.value, value))) {
          choices.push(option(value, valueText(s, value)));
        }
        input.replaceChildren(...choices);
      } else {
        input.type = "number";
        input.min = s.Min ?? 0;
        input.max = s.Max ?? 4294967295;
        input.step = s.Increment ?? 1;
      }
      input.value = value ?? "";
      input.disabled = readOnly;
      input.setAttribute("aria-label", side === "ac" ? "接通电源值" : "使用电池值");
      input.oninput = remember;
      input.onchange = remember;
      field.append(input);
    }
    updateSaveState();
  }

  function selectSetting(key, focus = false) {
    const next = settings.find(setting => settingKey(setting) === key);
    if (!next) return;
    current = next;
    currentKey = key;
    updateSettingSelection(settingButtons, currentKey);
    drawInputs();
    showStep("detail");
    if (focus) settingButtons.get(key)?.focus();
  }

  function filter({ initial = false } = {}) {
    const term = el("search").value.trim().toLowerCase();
    const matches = settings.filter(setting =>
      (!categoryId || setting.GroupId === categoryId) && matchesSetting(setting, term));
    matchCount = matches.length;
    let next = currentKey && matches.find(setting => settingKey(setting) === currentKey);
    if (!next && preferred) next = matches.find(setting => setting.SettingId === preferred);
    if (!next && initial) next = matches[0];
    current = next;
    currentKey = next ? settingKey(next) : undefined;
    updateCategorySelection(categoryButtons, categoryId);
    settingButtons = drawSettingList(el("setting-list"), matches, currentKey,
      key => selectSetting(key), !categoryId, drafts);
    const scope = categoryId ? "当前分类" : "全部分类";
    el("setting-count").textContent = matches.length
      ? matches.length + " 项设置 · " + scope
      : "没有匹配的设置";
    drawInputs();
  }

  async function load(initial = false) {
    const hidden = el("hidden-settings").checked;
    let snapshot = (await api.operation("snapshot", {id: plan.id, hidden})).value;
    if (preferred && !hidden && !snapshot.Settings.some(setting => setting.SettingId === preferred)) {
      snapshot = (await api.operation("snapshot", {id: plan.id, hidden: true})).value;
      el("hidden-settings").checked = true;
      if (!snapshot.Settings.some(setting => setting.SettingId === preferred)) el("search").value = preferred;
    }
    settings = snapshot.Settings || [];
    if (categoryId && !settings.some(setting => setting.GroupId === categoryId)) categoryId = "";
    categoryButtons = drawCategoryNav(el("category-nav"), categoryGroups(settings), categoryId,
      id => { categoryId = id; filter(); showStep("settings"); }, settings.length);
    const previous = currentKey && settings.find(setting => settingKey(setting) === currentKey);
    current = previous;
    currentKey = previous ? settingKey(previous) : undefined;
    filter({initial});
    if (initial) showStep(preferred && current || !steps?.matches ? "detail" : "categories", false);
    preferred = null;
    updateDraftMarkers();
    return snapshot.SettingsError || "";
  }

  async function saveCurrent() {
    if (!current) return "没有选中的设置";
    remember();
    const key = settingKey(current);
    const draft = drafts.get(key);
    if (!draft) return "当前项没有待保存的修改";
    const {ac, dc} = draft;
    if (!/^\d+$/.test(ac) || !/^\d+$/.test(dc)) throw Error("请输入非负整数");
    if (!draftChanged(draft)) return "数值没有变化";
    const changed = changedDrafts(drafts);
    const others = Math.max(0, changed - 1);
    const preview = [
      plan.name + " · " + settingName(current),
      "接通电源：" + valueText(current, draft.baseline.AcValue) + " → " + valueText(current, ac),
      "使用电池：" + valueText(current, draft.baseline.DcValue) + " → " + valueText(current, dc),
      "仅保存当前项" + (others ? "；其他 " + others + " 项草稿会保留。" : "；不会保存其他草稿。"),
      "备份成功后保存这一项？"
    ].join("\n");
    if (!confirm(preview)) return;
    el("panel-message").textContent = "正在保存并核对 · " + settingName(current);
    const result = await writeDraft(draft);
    await update();
    return "已保存当前项并读回核对。" + (result?.value?.Notice || "") +
      (result?.value?.BackupPath ? "备份：" + result.value.BackupPath : "") + inactiveNotice();
  }

  function inactiveNotice() {
    if (!stepBack || planStatus !== "ready" || !plans.some(p => p.id === plan.id && !p.active)) return "";
    const activate = el("activate-edited");
    activate.hidden = false;
    activate.disabled = false;
    return " 当前编辑的计划尚未启用，可单独选择“启用此计划”。";
  }

  async function writeDraft({baseline, ac, dc}) {
    const result = await api.operation("save", {id: plan.id, setting: baseline, ac, dc});
    const key = settingKey(baseline);
    // A refresh can replace the visible row or hide it entirely.
    const row = settings.find(s => settingKey(s) === key);
    if (row) {
      row.AcValue = Number(ac);
      row.DcValue = Number(dc);
    }
    drafts.delete(key);
    updateDraftTag(settingButtons, key, drafts);
    if (key === currentKey) drawInputs();
    else updateSaveState();
    return result;
  }

  async function saveAll(pending, closeAfter) {
    let saved = 0;
    let backup = "";
    let warning = "";
    for (const draft of pending) {
      const name = settingName(draft.baseline);
      el("panel-message").textContent = "正在保存并核对 " + (saved + 1) + "/" + pending.length + " · " + name;
      try {
        const result = await writeDraft(draft);
        backup ||= result?.value?.BackupPath;
        warning ||= result?.value?.Notice;
        saved++;
      } catch (error) {
        throw Error("已保存并核对 " + saved + " 项，剩余 " + (pending.length - saved) +
          " 项草稿已保留。停止于“" + name + "”：" + (error.message || error));
      }
    }
    await update();
    const message = "已保存全部 " + saved + " 项修改并读回核对。" + warning +
      (backup ? " 首次备份：" + backup : "") + inactiveNotice();
    if (closeAfter) {
      el("panel").close();
      if (stepBack) el("message").textContent = message;
    }
    return message;
  }

  function reviewDrafts(closeAfter) {
    const pending = [...drafts.values()].filter(draftChanged);
    const dialog = el("draft-review");
    if (working || !pending.length || dialog.open) return;
    el("draft-title").textContent = pending.length + " 项待保存修改 · " + plan.name;
    let invalid = false;
    const changes = pending.map(({baseline: s, ac, dc}) => {
      const item = document.createElement("li");
      const lines = [categoryName(s) + " / " + settingName(s)];
      for (const [label, old, value] of [["接通电源", s.AcValue, ac], ["使用电池", s.DcValue, dc]]) {
        if (sameValue(old, value)) continue;
        const n = Number(value);
        const valid = /^\d+$/.test(value) && n <= 4294967295 && (s.Choices?.length
          ? s.Choices.some(choice => Number(choice.Value) === n)
          : n >= s.Min && n <= s.Max && (n - s.Min) % s.Increment === 0);
        if (!valid) invalid = true;
        lines.push(label + "：" + valueText(s, old) + " → " +
          (valid ? valueText(s, value) : "值无效，请返回修改"));
      }
      item.textContent = lines.join("\n");
      return item;
    });
    // Reserve one heading plus one line for each changed side. Extremely
    // long localized values can still scroll without moving the actions.
    const lines = changes.some(item => item.textContent.split("\n").length > 2) ? 3 : 2;
    const usableHeight = Math.min((window.innerHeight || 600) * .42, (window.innerHeight || 600) - 238);
    const pageSize = Math.max(1, Math.min(8, Math.floor(usableHeight / (18 + lines * 24))));
    displayPages(el("draft-changes"), el("draft-pages"), changes, undefined, pageSize);
    const discard = el("discard-drafts");
    discard.hidden = !closeAfter;
    discard.onclick = () => {
      dialog.close();
      el("panel").close();
    };
    el("cancel-drafts").onclick = () => dialog.close();
    const save = el("confirm-drafts");
    save.textContent = closeAfter ? "保存全部并关闭" : "确认保存全部";
    save.disabled = invalid || !!window.workspace?.unknown();
    save.onclick = () => {
      dialog.close();
      return runAction(() => saveAll(pending, closeAfter));
    };
    dialog.showModal();
    el("draft-changes").scrollTop = 0;
  }

  el("save-all").onclick = () => reviewDrafts(false);
  el("search").oninput = () => { filter(); showStep(!steps?.matches && current ? "detail" : "settings", false); };
  el("raw").onchange = () => { remember(); drawInputs(); };
  el("hidden-settings").onchange = () => {
    const wanted = el("hidden-settings").checked;
    return runAction(async () => {
      try {
        return await load(false);
      } catch (error) {
        el("hidden-settings").checked = !wanted;
        throw error;
      }
    });
  };
  el("save-setting").onclick = () => runAction(saveCurrent);
  const refresh = actionButton("刷新并核对（保留草稿）", async () => {
    // Only list_plans reconciles an unknown write. Keep the editor open and
    // preserve each draft's original baseline for the next expected-value check.
    const verified = await api.list_plans();
    if (stepBack) {
      plans = verified;
      planStatus = "ready";
      el("message").textContent = "";
      await window.workspace.sync();
      render();
    }
    const notice = await load(false);
    return notice || "已刷新并核对实际状态，未保存的草稿已保留。";
  });
  refresh.id = "refresh-settings";
  if (stepBack) el("save-all").before(refresh);
  else el("save-setting").parentNode.append(refresh);
  if (stepBack) {
    refresh.replaceChildren("刷新并核对", element("span", "（保留草稿）"));
    refresh.setAttribute("aria-label", "刷新并核对（保留草稿）");
    const activate = actionButton("启用此计划", async () => {
      selected = plan.id;
      await update(true);
      activate.hidden = plans.some(p => p.id === plan.id && p.active) && planStatus === "ready";
      return el("message").textContent;
    });
    activate.id = "activate-edited";
    activate.hidden = true;
    el("save-setting").after(activate);
  }
  el("visibility").onclick = () => {
    const body = el("panel-body");
    const contents = document.createDocumentFragment();
    while (body.firstChild) contents.append(body.firstChild);
    const title = el("panel-title").textContent;
    const message = el("panel-message").textContent;
    returnToEditor = () => {
      body.replaceChildren(contents);
      el("panel-title").textContent = title;
      el("panel-message").textContent = message;
      el("close-panel").textContent = "关闭";
      window.workspace?.editorTools(true);
      el("visibility").focus();
      // BUG-026: visibility changes alter which settings /query returns, so
      // re-read the snapshot on return. Drafts live in this closure and the
      // draft map is never cleared by load(), so unsaved edits survive.
      runAction(async () => {
        const notice = await load(false);
        return notice || "已按最新隐藏属性刷新设置列表，未保存的草稿已保留。";
      });
    };
    openVisibility(plan);
    el("close-panel").textContent = "返回编辑";
  };
  el("save-all").addEventListener?.("editor-resumed", updateSaveState);
  updateSaveState();
  return runAction(() => load(true));
}

function openVisibility(plan) {
  openPanel("管理 Windows 隐藏项", "visibility-template");
  let data;
  let current;
  let selectedKey;
  let categoryId = "";
  let categoryButtons = new Map();
  let itemButtons = new Map();
  let entryCount = 0;
  const {steps, showStep} = editorSteps("vis-", next =>
    next === "categories" ? categoryButtons.get(categoryId) :
      next === "settings" ? itemButtons.get(selectedKey) || itemButtons.values().next().value :
        el("vis-parameters"));
  const groupId = entry => entry.Key.split("/")[0];
  const entryName = entry => entry.Name || entry.Key;
  const entryGroupName = entry => String(entry.GroupName || "").trim() || groupId(entry);
  const records = () => data?.records || {};

  function visibilityGroups() {
    const groups = new Map();
    for (const entry of data?.entries || []) {
      const id = groupId(entry);
      if (!groups.has(id)) groups.set(id, {id, name: entryGroupName(entry), count: 0});
      if (entry.Kind !== "整个分类") groups.get(id).count++;
    }
    return [...groups.values()].sort((a, b) => a.name.localeCompare(b.name, "zh-CN"));
  }

  function matchesEntry(entry, term) {
    if (!term) return true;
    return [entry.Name, entry.GroupName, groupId(entry), entry.Key]
      .join(" ").toLowerCase().includes(term);
  }

  function drawEntries(entries) {
    const buttons = new Map();
    if (!entries.length) {
      el("vis-list").replaceChildren(emptyState("没有匹配的隐藏项。请调整搜索或分类。"));
      return buttons;
    }
    const parts = [];
    let lastGroup;
    for (const entry of entries) {
      const id = groupId(entry);
      if (id !== lastGroup) {
        const heading = document.createElement("h3");
        heading.textContent = entryGroupName(entry);
        parts.push(heading);
        lastGroup = id;
      }
      const button = document.createElement("button");
      button.type = "button";
      button.className = "setting-choice";
      button.dataset.key = entry.Key;
      button.setAttribute("aria-pressed", String(entry.Key === selectedKey));
      button.append(document.createTextNode(entry.Kind + " · " + entryName(entry)));
      if (records()[entry.Key]) {
        const tag = document.createElement("small");
        tag.className = "tag";
        tag.textContent = "可恢复";
        button.append(tag);
      }
      button.onclick = () => selectEntry(entry.Key);
      buttons.set(entry.Key, button);
      parts.push(button);
    }
    el("vis-list").replaceChildren(...parts);
    return buttons;
  }

  function updateSelection() {
    for (const [key, button] of itemButtons) button.setAttribute("aria-pressed", String(key === selectedKey));
    updateCategorySelection(categoryButtons, categoryId);
  }

  function details() {
    if (!current) {
      el("vis-summary").textContent = entryCount
        ? "请选择一个分类或设置查看影响范围。"
        : "没有匹配的分类或设置。请调整搜索或分类。";
      el("vis-scope").textContent = "";
      el("vis-state").textContent = "";
      el("reveal").disabled = true;
      el("restore-visibility").disabled = true;
      return;
    }
    const snapshot = current.Snapshot;
    const state = current.Error ? "无法读取：" + current.Error
      : !snapshot ? "没有读取到属性状态"
      : snapshot.Hidden ? "已隐藏"
      : !["Missing", "DWord"].includes(snapshot.Kind) ? "属性类型异常，不会写入"
      : current.ParentHidden ? "受所属分类隐藏影响"
      : "未设置隐藏标记";
    el("vis-summary").textContent = current.Kind === "整个分类"
      ? "整个分类 · " + entryName(current)
      : current.Kind + " · " + entryName(current) + "（" + entryGroupName(current) + "）";
    el("vis-scope").textContent = current.Kind === "整个分类"
      ? "分类入口：只改变这个分类在 Windows 高级电源设置中的显示标记，涉及 " +
        current.Count + " 个参数；每个参数自身的隐藏标记保持原样。"
      : "单个设置：只改变这一项的显示标记，参数数值和其他属性位保持原样。" +
        (current.ParentHidden ? " 所属分类也被隐藏，需要先解除分类隐藏，Windows 才可能显示此项。" : "");
    el("vis-state").textContent = "本机显示状态：" + state + "。此操作影响本机所有计划。";
    el("reveal").disabled = !!window.workspace?.unknown() || !!current.Error || !snapshot || !snapshot.Hidden ||
      snapshot.Kind !== "DWord";
    el("restore-visibility").disabled = !!window.workspace?.unknown() || !records()[current.Key];
  }

  function selectEntry(key) {
    current = (data?.entries || []).find(entry => entry.Key === key);
    selectedKey = current?.Key;
    updateSelection();
    details();
    showStep("detail");
  }

  function filter({ initial = false } = {}) {
    const term = el("vis-search").value.trim().toLowerCase();
    const entries = (data?.entries || []).filter(entry =>
      (!categoryId || groupId(entry) === categoryId) && matchesEntry(entry, term));
    entryCount = entries.length;
    let next = selectedKey && entries.find(entry => entry.Key === selectedKey);
    if (!next && initial) next = entries[0];
    current = next;
    selectedKey = next?.Key;
    updateSelection();
    itemButtons = drawEntries(entries);
    el("vis-count").textContent = entries.length
      ? entries.length + " 项 · " + (categoryId ? "当前分类" : "全部分类")
      : "没有匹配项";
    details();
  }

  async function load(initial = false) {
    data = (await api.operation("visibility", {id: plan.id})).value;
    const groups = visibilityGroups();
    if (categoryId && !groups.some(group => group.id === categoryId)) categoryId = "";
    categoryButtons = drawCategoryNav(el("vis-category-nav"), groups, categoryId,
      id => { categoryId = id; filter(); showStep("settings"); },
      (data?.entries || []).filter(entry => entry.Kind !== "整个分类").length);
    filter({initial});
    if (initial) showStep(steps?.matches ? "categories" : "detail", false);
    return data.invalid ? data.invalid + " 份备份无效，无法用于恢复。" : "";
  }

  el("vis-search").oninput = () => { filter(); showStep("settings", false); };
  el("reveal").onclick = () => runAction(async () => {
    if (!current) return;
    const scope = current.Kind === "整个分类"
      ? "分类“" + entryName(current) + "”的显示入口（涉及 " + current.Count + " 个参数）"
      : "“" + entryName(current) + "”这一项的显示标记";
    if (!confirm("显示所选项\n" + scope + "\n此操作影响本机所有计划，修改前会备份。继续？")) return;
    const result = await api.operation("reveal", {
      snapshot: current.Snapshot, name: current.Name, path: records()[current.Key]
    });
    const notice = await load();
    return "显示属性已写入并读回核对。" + (result?.value ? "备份：" + result.value : "") + notice;
  });
  el("restore-visibility").onclick = () => runAction(async () => {
    if (!current) return;
    if (!confirm("恢复原隐藏状态：“" + entryName(current) +
      "”？\n将恢复修改前的属性位，其他属性位保持不变。此操作影响本机所有计划。")) return;
    await api.operation("restoreVisibility", {
      snapshot: current.Snapshot, name: current.Name, path: records()[current.Key]
    });
    const notice = await load();
    return "原隐藏状态已恢复并核对。" + notice;
  });
  return runAction(() => load(true));
}
