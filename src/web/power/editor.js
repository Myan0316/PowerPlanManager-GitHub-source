const commonIds = {
  display: "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
  sleep: "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
};

function settingKey(s) { return s.GroupId + "/" + s.SettingId; }
function settingName(s) { return s.Name || s.SettingId; }
function categoryName(s) { return String(s.GroupName || "").trim() || s.GroupId; }
function isTimeSetting(s) {
  return !!s && [...Object.values(commonIds), "9d7815a6-7ee4-497e-8888-515a05f02364"].includes(s.SettingId);
}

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

function syncCategoryIndicator(container) {
  if (!container || typeof container.prepend !== "function" || typeof container.querySelector !== "function") return;
  let ind = container.querySelector(".cat-nav-indicator");
  if (!ind) {
    ind = document.createElement("span");
    ind.className = "cat-nav-indicator";
    ind.setAttribute("aria-hidden", "true");
    container.prepend(ind);
    container.classList.add("has-indicator");
  }
  const active = container.querySelector('button[aria-pressed="true"]');
  if (!active || !active.offsetHeight) {
    ind.classList.remove("ready");
    return;
  }
  ind.style.height = active.offsetHeight + "px";
  ind.style.transform = `translateY(${active.offsetTop}px)`;
  ind.classList.add("ready");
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
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => syncCategoryIndicator(container));
  return buttons;
}
function updateCategorySelection(buttons, selected) {
  let container;
  for (const [id, button] of buttons) {
    button.setAttribute("aria-pressed", String(id === selected));
    if (!container) container = button.parentElement;
  }
  if (typeof requestAnimationFrame === "function") requestAnimationFrame(() => syncCategoryIndicator(container));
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
    parameters.invalidate();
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
    parameters.invalidate();
    const notice = await load();
    return "原隐藏状态已恢复并核对。" + notice;
  });
  return runAction(() => load(true));
}
