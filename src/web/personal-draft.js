// No clipboard or filesystem access. The caller must supply a response for the
// exact submitted revision, and discard that response if the revision changes.
function appendPersonalDraftPreview(output, submitted, checked, savePreset = null) {
  const canonical = personalDraftJson(submitted, checked);
  if (canonical === null) return;
  const section = element("details");
  section.append(element("summary", "保留这份草案"),
    element("p", "可手动复制 JSON 并自行保存。再次使用时粘贴到“粘贴助手草案”，重新核对原基底；不是跨电脑迁移。"));
  const box = field(section, "已核对的草案 JSON", element("textarea", "", "draft-assistant-json"));
  box.rows = 6;
  box.readOnly = true;
  box.spellcheck = false;
  box.value = canonical;
  const select = element("button", "选中草案 JSON");
  select.type = "button";
  select.onclick = () => {
    box.focus();
    box.select();
  };
  section.append(select);
  output.append(section);
  if (savePreset) appendPersonalPresetSave(section, canonical, savePreset);
}

function appendPersonalPresetSave(section, canonical, savePreset) {
  const name = field(section, "个人预设名称", element("input"));
  name.maxLength = 60;
  name.setAttribute("autocomplete", "off");
  const save = element("button", "保存为本机个人预设");
  save.type = "button";
  const status = element("p");
  status.setAttribute("role", "status");
  section.append(save, status);
  const panel = el("panel");
  const hidden = () => document.hidden || window.desktopVisible === false;
  const failed = "暂时无法确认保存结果。请到个人预设列表核对，不要重复保存。";
  const messages = new Map([
    ["saved", "个人预设已保存。没有创建、启用或更改电源计划。"],
    ["cancelled", "已取消，未保存个人预设。"],
    ["name_exists", "已有同名个人预设，未覆盖。请改用其他名称。"],
    ["invalid_name", "请输入有效名称，不超过 60 个字符。"],
    ["preview_required", "基底或差异已变化，请重新核对预览。"],
    ["store_full", "已达到 24 个本机个人预设的上限，未新增。"],
    ["busy", "已有本机操作，请结束后重新确认。"],
  ]);
  let waiting = false;
  let disposed = false;
  let generation = 0;
  let interrupted = false;
  const active = () => !disposed && section.isConnected && section.open && panel.open && !hidden();
  const refresh = () => { save.disabled = waiting || !name.value.trim(); };
  function reset() {
    generation++;
    interrupted ||= waiting;
    waiting = false;
    // A completed write is not undone by hiding this view; report no guess.
    status.textContent = interrupted ? failed : "";
    refresh();
  }
  const resetIfHidden = () => { if (hidden()) reset(); };
  const lifecycle = new MutationObserver(changes => {
    if (!section.isConnected || !panel.open) {
      disposed = true;
      lifecycle.disconnect();
      window.removeEventListener("ppm-desktop-visibility", resetIfHidden);
      document.removeEventListener("visibilitychange", resetIfHidden);
      reset();
    } else if (changes.some(change => change.target === section && change.attributeName === "open" &&
                                     change.oldValue !== null)) {
      // Observe actual close transitions, even if a toggle event is coalesced.
      reset();
    }
  });
  lifecycle.observe(panel, {subtree: true, childList: true, attributes: true,
                             attributeFilter: ["open"], attributeOldValue: true});
  window.addEventListener("ppm-desktop-visibility", resetIfHidden);
  document.addEventListener("visibilitychange", resetIfHidden);
  name.oninput = reset;
  save.onclick = async () => {
    if (!active() || save.disabled) return;
    const request = ++generation;
    const submittedName = name.value;
    waiting = true;
    interrupted = false;
    status.textContent = "请在本机确认保存草案。";
    refresh();
    const current = () => request === generation && active() && name.value === submittedName;
    try {
      const result = await savePreset(canonical, submittedName);
      if (current()) status.textContent = messages.get(result?.status) || failed;
    } catch {
      if (current()) status.textContent = failed;
    } finally {
      if (request === generation) {
        if (current()) { waiting = false; refresh(); }
        else reset();
      }
    }
  };
  refresh();
}

function appendPersonalPresetPicker(body, loadDraft, loadPermit) {
  if (typeof api.list_personal_presets_locally !== "function" ||
      typeof api.load_personal_preset_locally !== "function") return () => {};
  const section = element("details");
  const inspect = element("button", "查看已保存的个人预设");
  inspect.type = "button";
  const state = element("p");
  state.setAttribute("role", "status");
  const options = element("section");
  section.append(element("summary", "本机个人预设"),
    element("p", "个人预设只保存草案，不是新电源计划；载入后仍需核对原基底和差异。若未看到保存结果，请先查看列表，不要重复保存。"),
    inspect, state, options);
  body.append(section);
  let generation = 0;
  let disposed = false;
  let deleting = false;
  let interrupted = false;
  const deletionUncertain = "暂时无法确认删除结果。请重新查看个人预设列表，不要重复删除。";
  const hidden = () => document.hidden || window.desktopVisible === false;
  const active = () => !disposed && section.isConnected && section.open && el("panel").open && !hidden();
  function reset() {
    generation++;
    interrupted ||= deleting;
    deleting = false;
    inspect.disabled = false;
    state.textContent = interrupted ? deletionUncertain : "";
    options.replaceChildren();
  }
  const resetIfHidden = () => { if (hidden()) reset(); };
  const lifecycle = new MutationObserver(changes => {
    if (changes.some(change => change.oldValue !== null)) reset();
  });
  lifecycle.observe(section, {attributes: true, attributeFilter: ["open"], attributeOldValue: true});
  window.addEventListener("ppm-desktop-visibility", resetIfHidden);
  document.addEventListener("visibilitychange", resetIfHidden);
  inspect.onclick = () => { if (active() && !inspect.disabled) readList(); };
  async function readList(notice = "") {
    if (!active()) return;
    interrupted = false;
    const request = ++generation;
    const current = () => request === generation && active();
    inspect.disabled = true;
    options.replaceChildren();
    state.textContent = notice || "正在读取本机个人预设…";
    const unavailable = "暂时无法读取个人预设，请重试。";
    const show = message => { state.textContent = [notice, message].filter(Boolean).join(" "); };
    try {
      const result = await api.list_personal_presets_locally();
      if (!current()) return;
      if (!["ready", "partial"].includes(result?.status) || !Array.isArray(result.items)) {
        show(unavailable);
        return;
      }
      show(result.status === "partial" ? "部分预设无法核对，原文件仍保留。" :
        (result.items.length ? "" : "还没有保存的个人预设。"));
      if (!result.items.length) return;
      const select = selector(options, "要载入的个人预设", [["", "请选择"], ...result.items.map(item =>
        [item.id, item.name + " · " + (item.supply === "ac" ? "接通电源" : "使用电池") + " · " + item.count + " 项"])]);
      const base = element("p");
      const load = element("button", "载入为草案");
      load.type = "button";
      load.disabled = true;
      options.append(base, load);
      let selection = 0;
      const selectedRow = () => result.items.find(item => item.id === select.value);
      let remove;
      if (typeof api.delete_personal_preset_locally === "function" && result.items.some(row => row.delete_ticket)) {
        remove = element("button", "删除所选预设");
        remove.type = "button";
        remove.disabled = true;
        options.append(remove);
        remove.onclick = async () => {
          const row = selectedRow();
          if (!current() || remove.disabled || !row?.delete_ticket || deleting) return;
          const revision = ++selection;
          const stillSelected = () => current() && revision === selection && selectedRow() === row;
          deleting = inspect.disabled = select.disabled = load.disabled = remove.disabled = true;
          state.textContent = "请在本机确认是否删除这份个人预设。";
          let response;
          try {
            response = await api.delete_personal_preset_locally(row.delete_ticket);
          } catch {
            // The response may have been lost after the native operation.
          }
          if (!stillSelected()) return;
          deleting = inspect.disabled = false;
          options.replaceChildren();
          if (response?.status === "deleted") {
            await readList("个人预设已删除，没有更改电源计划。");
          } else {
            const messages = new Map([
              ["cancelled", "已取消，未删除个人预设。请重新查看列表。"],
              ["changed", "所选预设已变化、损坏或不在列表中，未执行删除。请重新查看。"],
              ["busy", "已有本机操作，未删除个人预设。请重新查看列表。"],
              ["unavailable", "本机无法安全核对所选预设，未执行删除。请重新查看。"],
            ]);
            state.textContent = messages.get(response?.status) || deletionUncertain;
          }
        };
      }
      select.onchange = () => {
        selection++;
        const row = selectedRow();
        if (remove) remove.disabled = deleting || !row?.delete_ticket;
        base.textContent = row ? "原基底 GUID：" + row.plan_id : "";
        load.disabled = !row;
      };
      load.onclick = async () => {
        if (!current() || load.disabled || !select.value) return;
        const canReplace = loadPermit();
        if (!canReplace) {
          state.textContent = "已有未保存的输入。请先保留或清空草案，再载入。";
          return;
        }
        const selected = select.value;
        const revision = ++selection;
        const stillSelected = () => current() && revision === selection && select.value === selected;
        load.disabled = true;
        if (remove) remove.disabled = true;
        state.textContent = "";
        try {
          const item = await api.load_personal_preset_locally(selected);
          if (!stillSelected()) return;
          if (!canReplace()) {
            state.textContent = "草案编辑已变化，未载入。请先处理当前草案，再重试。";
            return;
          }
          if (item?.status !== "draft_only" || !item.draft) {
            state.textContent = unavailable;
            return;
          }
          const draft = JSON.stringify(item.draft, null, 2);
          if (draft.length > 8192) { state.textContent = unavailable; return; }
          if (loadDraft(draft)) {
            state.textContent = "已载入草案，未预览或应用。下一步点击“核对并预览”。";
          }
        } catch {
          if (stillSelected()) state.textContent = unavailable;
        } finally {
          if (stillSelected()) {
            load.disabled = false;
            if (remove) remove.disabled = !selectedRow()?.delete_ticket;
          }
        }
      };
    } catch {
      if (current()) show(unavailable);
    } finally {
      if (request === generation) inspect.disabled = false;
    }
  }
  return () => {
    if (disposed) return;
    disposed = true;
    lifecycle.disconnect();
    document.removeEventListener("visibilitychange", resetIfHidden);
    window.removeEventListener("ppm-desktop-visibility", resetIfHidden);
    reset();
  };
}

function personalDraftJson(submitted, checked) {
  if (typeof submitted !== "string" || submitted.length > 8192 || checked?.status !== "preview_only" ||
      !Array.isArray(checked.issues) || checked.issues.length ||
      !Array.isArray(checked.changes) || !checked.changes.length || !Array.isArray(checked.skipped)) return null;
  const fields = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object) &&
    Object.keys(object).length === keys.length && keys.every(key => Object.hasOwn(object, key));
  const guid = value => typeof value === "string" && value.length === 36 &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) &&
    value !== "00000000-0000-0000-0000-000000000000";
  const uint32 = value => Number.isInteger(value) && value >= 0 && value <= 4294967295;
  let raw;
  try {
    raw = JSON.parse(submitted);
  } catch {
    return null;
  }
  if (!fields(raw, ["schema_version", "plan_id", "supply", "changes"]) || raw.schema_version !== 1 ||
      !guid(raw.plan_id) || raw.plan_id.toLowerCase() !== checked.plan_id ||
      !["ac", "dc"].includes(raw.supply) || raw.supply !== checked.supply ||
      !Array.isArray(raw.changes) || !raw.changes.length || raw.changes.length > 5) return null;

  const changes = [];
  const seen = new Set();
  for (const item of raw.changes) {
    if (!fields(item, ["group_id", "setting_id", "value", "unit"]) || !guid(item.group_id) ||
        !guid(item.setting_id) || !uint32(item.value) || !["%", "s", null].includes(item.unit)) return null;
    const group_id = item.group_id.toLowerCase(), setting_id = item.setting_id.toLowerCase();
    const key = group_id + "/" + setting_id;
    if (seen.has(key)) return null;
    seen.add(key);
    changes.push({group_id, setting_id, value: item.value, unit: item.unit});
  }

  const accepted = new Set(), accounted = new Set();
  for (const item of checked.changes) {
    const index = item?.input_index;
    if (!Number.isInteger(index) || !changes[index] || accounted.has(index) || !uint32(item.before) ||
        item.before === item.after || changes[index].value !== item.after || changes[index].unit !== item.unit) return null;
    accepted.add(index);
    accounted.add(index);
  }
  for (const item of checked.skipped) {
    const index = item?.input_index;
    if (item?.reason !== "unchanged" || !Number.isInteger(index) || !changes[index] || accounted.has(index)) return null;
    accounted.add(index);
  }
  if (accounted.size !== changes.length) return null;
  // The old paste entry accepts this exact schema again, but always rechecks
  // the base. Omit unchanged targets and never return display/advisory fields.
  return JSON.stringify({schema_version: 1, plan_id: checked.plan_id, supply: checked.supply,
    changes: changes.filter((_, index) => accepted.has(index))}, null, 2);
}
