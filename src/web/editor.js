const commonIds = {
  display: "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
  sleep: "29f6c1db-86da-48c5-9fdb-f2b67b1f44da"
};
function settingKey(s) { return s.GroupId + "/" + s.SettingId; }

function openEditor(plan, target) {
  openPanel(plan.name + " · 高级设置", "editor-template");
  const drafts = new Map();
  let settings = [];
  let current;
  let preferred = commonIds[target];
  const isTime = s => Object.values(commonIds).includes(s.SettingId);
  const raw = el("raw");
  function drawInputs() {
    current = settings.find(s => settingKey(s) === el("setting").value);
    const s = current;
    const readOnly = !s || !!s.ReadOnlyReason;
    const draft = s && drafts.get(settingKey(s));
    el("raw-label").hidden = readOnly || !isTime(s);
    raw.checked = draft?.raw ?? false;
    el("save-setting").disabled = readOnly;
    el("setting-info").textContent = !s ? "没有匹配的设置" : (s.ReadOnlyReason ||
      (readOnly ? "定义不完整，仅供查看" : (s.Choices.length ? "按名称选择设置值" :
        (isTime(s) ? "无人操作时的等待时间。" : "") + " 范围 " + s.Min + " 至 " + s.Max + "，步长 " + s.Increment + " " + s.Unit)));
    for (const side of ["ac", "dc"]) {
      const field = el(side + "-field");
      field.replaceChildren();
      if (!s) continue;
      const initial = side === "ac" ? s.AcValue : s.DcValue;
      const value = draft?.[side] ?? initial;
      let choices = s.Choices.map(c => option(c.Value, c.Name));
      if (!readOnly && isTime(s) && !raw.checked) {
        const values = [0,60,120,300,600,900,1200,1800,3600,7200,14400]
          .filter(v => v >= s.Min && v <= s.Max && (v-s.Min) % s.Increment === 0);
        choices = [...new Set([...values, Number(value)])].sort((a,b) => a-b).map(v => option(v,duration(v)));
      }
      const input = document.createElement(choices.length ? "select" : "input");
      if (choices.length) {
        if (!choices.some(c => c.value === String(value))) choices.push(option(value, String(value)));
        input.replaceChildren(...choices);
      } else {
        input.type = "number";
        input.min = s.Min ?? 0;
        input.max = s.Max ?? 4294967295;
        input.step = s.Increment ?? 1;
      }
      input.value = value ?? "";
      input.disabled = readOnly;
      input.oninput = remember;
      field.append(input);
    }
  }
  function remember() {
    if (!current) return;
    const key = settingKey(current);
    const old = drafts.get(key);
    const draft = {ac: el("ac-field").firstChild.value, dc: el("dc-field").firstChild.value,
      raw: raw.checked, baseline: old?.baseline ?? current};
    drafts.set(key, draft);
    updateDirty();
  }
  function updateDirty() {
    setDirty([...drafts.values()].some(d => d.ac !== String(d.baseline.AcValue) || d.dc !== String(d.baseline.DcValue)));
  }
  function filter() {
    const term = el("search").value.trim().toLowerCase();
    const category = el("category").value;
    const matches = settings.filter(s => (!category || s.GroupId === category) &&
      [s.Name,s.GroupName,settingKey(s)].join(" ").toLowerCase().includes(term));
    const old = el("setting").value;
    const select = el("setting");
    select.replaceChildren(...matches.map(s => option(settingKey(s),s.Name || s.SettingId)));
    const pick = matches.find(s => s.SettingId === preferred) || matches.find(s => settingKey(s) === old);
    if (pick) select.value = settingKey(pick);
    preferred = null;
    drawInputs();
  }
  async function load() {
    const hidden = el("hidden-settings").checked;
    let snapshot = (await api.operation("snapshot", {id:plan.id,hidden})).value;
    if (preferred && !hidden && !snapshot.Settings.some(s => s.SettingId === preferred)) {
      snapshot = (await api.operation("snapshot", {id:plan.id,hidden:true})).value;
      el("hidden-settings").checked = true;
      if (!snapshot.Settings.some(s => s.SettingId === preferred)) el("search").value = preferred;
    }
    settings = snapshot.Settings;
    const groups = new Map(settings.map(s => [s.GroupId,s.GroupName]));
    const category = el("category").value;
    el("category").replaceChildren(option("","全部分类"), ...[...groups].map(([id,name]) => option(id,name)));
    if (groups.has(category)) el("category").value = category;
    filter();
    return snapshot.SettingsError;
  }
  raw.onchange = () => { remember(); drawInputs(); };
  el("setting").onchange = drawInputs;
  el("category").onchange = filter;
  el("search").oninput = filter;
  el("hidden-settings").onchange = () => runAction(load);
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
      el("visibility").focus();
    };
    openVisibility(plan);
    el("close-panel").textContent = "返回编辑";
  };
  el("save-setting").onclick = () => runAction(async () => {
    remember();
    const key = settingKey(current);
    const {ac,dc,baseline} = drafts.get(key);
    if (![ac,dc].every(v => /^\d+$/.test(v))) throw Error("请输入非负整数");
    if (Number(ac) === baseline.AcValue && Number(dc) === baseline.DcValue) return "数值没有变化";
    const display = v => isTime(current) ? duration(Number(v)) :
      current.Choices.find(c => c.Value === Number(v))?.Name ?? (v + " " + current.Unit);
    if (!confirm([plan.name + " · " + current.Name, "接通电源：" + display(baseline.AcValue) + " → " + display(ac),
      "使用电池：" + display(baseline.DcValue) + " → " + display(dc),"备份成功后保存这一项？"].join("\n"))) return;
    const result = await api.operation("save", {id:plan.id,setting:baseline,ac,dc});
    drafts.delete(key);
    updateDirty();
    await load();
    await update();
    return "已读回核对。备份：" + result.value.BackupPath;
  });
  return runAction(load);
}

function openVisibility(plan) {
  openPanel("管理 Windows 隐藏项", "visibility-template");
  let data;
  const select = el("vis-item");
  const selectedEntry = () => data?.entries.find(e => e.Key === select.value);
  function details() {
    const entry = selectedEntry();
    const s = entry?.Snapshot;
    const state = entry?.Error || (s?.Hidden ? "已隐藏" : entry?.ParentHidden ? "受所属分类隐藏影响" :
      s && !["Missing","DWord"].includes(s.Kind) ? "属性类型异常" : "未设置隐藏标记");
    el("vis-detail").textContent = entry ? [entry.Kind,entry.GroupName,state,
      entry.Kind === "整个分类" ? "此分类包括 " + entry.Count + " 项，只改变分类入口。" : "仅改变该项的显示标记。"].join(" · ") : "没有匹配项";
    el("reveal").disabled = !s?.Hidden || s.Kind !== "DWord";
    el("restore-visibility").disabled = !entry || !data.records[entry.Key];
  }
  function filter() {
    const term = el("vis-search").value.trim().toLowerCase();
    const old = select.value;
    const entries = data.entries.filter(e => [e.Name,e.GroupName,e.Key].join(" ").toLowerCase().includes(term));
    select.replaceChildren(...entries.map(e => option(e.Key,e.Kind + " · " + e.Name)));
    if (entries.some(e => e.Key === old)) select.value = old;
    details();
  }
  async function load() {
    data = (await api.operation("visibility", {id:plan.id})).value;
    filter();
    return data.invalid ? data.invalid + " 份备份无效，无法用于恢复。" : "";
  }
  select.onchange = details;
  el("vis-search").oninput = filter;
  for (const [id, action] of [["reveal","reveal"],["restore-visibility","restoreVisibility"]]) {
    el(id).onclick = () => runAction(async () => {
      const entry = selectedEntry();
      if (!confirm(el(id).textContent + "：“" + entry.Name + "”？此操作影响本机所有计划。")) return;
      const result = await api.operation(action, {snapshot:entry.Snapshot,name:entry.Name,path:data.records[entry.Key]});
      const notice = await load();
      return "显示属性已核对。" + (result.value || "") + notice;
    });
  }
  return runAction(load);
}
