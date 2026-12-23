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
  let exporting = false;
  let interrupted = "";
  const deletionUncertain = "暂时无法确认删除结果。请重新查看个人预设列表，不要重复删除。";
  const hidden = () => document.hidden || window.desktopVisible === false;
  const active = () => !disposed && section.isConnected && section.open && el("panel").open && !hidden();
  const exportUncertain = "无法确认是否已导出。请先查看所选位置是否出现草案文件。";
  const fileImport = appendDraftFileImport(section, active, loadDraft, loadPermit);
  function reset() {
    generation++;
    if (deleting) interrupted = deletionUncertain;
    if (exporting) interrupted = exportUncertain;
    deleting = exporting = false;
    fileImport.reset();
    inspect.disabled = false;
    state.textContent = interrupted;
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
    interrupted = "";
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
          if (exportFile) exportFile.disabled = true;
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
      let exportFile;
      if (typeof api.export_personal_preset_file_locally === "function" && result.items.some(row => row.export_ticket)) {
        exportFile = element("button", "导出所选草案");
        exportFile.type = "button";
        exportFile.disabled = true;
        options.append(exportFile);
        exportFile.onclick = async () => {
          const row = selectedRow();
          if (!current() || exportFile.disabled || !row?.export_ticket) return;
          const revision = ++selection;
          const stillSelected = () => current() && revision === selection && selectedRow() === row;
          exporting = inspect.disabled = select.disabled = load.disabled = exportFile.disabled = true;
          if (remove) remove.disabled = true;
          state.textContent = "请在本机选择新草案文件的保存位置。";
          const ticket = row.export_ticket;
          row.export_ticket = null;
          let result;
          try {
            result = await api.export_personal_preset_file_locally(ticket);
          } catch {
            // A lost response can follow a completed native export.
          }
          if (!stillSelected()) return;
          exporting = inspect.disabled = select.disabled = load.disabled = false;
          if (remove) remove.disabled = !row.delete_ticket;
          const messages = new Map([
            ["exported", "已导出个人草案文件。没有改动个人预设或电源计划。"],
            ["cancelled", "已取消导出。再次导出前请重新查看个人预设列表。"],
            ["exists", "该文件已存在，原文件未改动。请重新查看列表后选择新文件名。"],
            ["changed", "所选预设已变化，未导出。请重新查看列表。"],
            ["cleanup_unknown", "导出结果未确认。所选文件夹可能留有以 .ppm-draft- 开头的临时草案，请先核对，不要直接重试。"],
            ["invalid_selection", "请选择固定本机磁盘上的 .ppm-draft.json 新文件。"],
            ["unavailable", "无法安全写入所选本机位置，未导出。请重新查看列表。"],
            ["busy", "已有本机操作，未导出。请重新查看列表。"],
          ]);
          state.textContent = messages.get(result?.status) || exportUncertain;
        };
      }
      select.onchange = () => {
        selection++;
        const row = selectedRow();
        if (remove) remove.disabled = deleting || exporting || !row?.delete_ticket;
        if (exportFile) exportFile.disabled = deleting || exporting || !row?.export_ticket;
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
        if (exportFile) exportFile.disabled = true;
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
            if (exportFile) exportFile.disabled = !selectedRow()?.export_ticket;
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
    fileImport.dispose();
    reset();
  };
}

function appendDraftFileImport(section, active, loadDraft, loadPermit) {
  if (typeof api.import_personal_preset_file_locally !== "function") return {reset() {}, dispose() {}};
  const panel = el("panel"), entry = element("button", "从文件载入草案"), state = element("p"),
    reviewBox = element("section");
  entry.type = "button";
  state.setAttribute("role", "status");
  reviewBox.hidden = true;
  const canMigrate = () => ["preview_personal_preset_rebase_locally", "load_personal_preset_rebase_locally",
    "cancel_personal_preset_rebase_locally"].every(name => typeof api[name] === "function");
  section.append(element("p", "草案文件（.ppm-draft.json）不是 Windows 电源计划（.pow）。"
    + (canMigrate() ? "原基底不在本机时，可手动选择并核对替代计划，不能直接套用。" : "文件里的原基底必须在本机可核对。")),
    entry, state, reviewBox);
  let generation = 0, migration, permit;
  const ticketOk = value => typeof value === "string" && /^[0-9a-f]{32}$/.test(value);
  const guid = value => typeof value === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/.test(value);
  const number = value => Number.isSafeInteger(value) && value >= 0 && value <= 4294967295;
  const fallback = "无法核对所选个人草案文件，未载入。";
  const messages = new Map([
    ["cancelled", "已取消打开草案文件。"],
    ["invalid_selection", "请选择固定本机磁盘上的 .ppm-draft.json 文件。"],
    ["invalid_file", "这不是受支持的个人草案文件，或内容过大、损坏。未载入。"],
    ["base_missing", "无法在这台电脑找到文件中的原电源计划，未载入。不会自动替换成其他计划。"],
    ["parameters_unavailable", "无法核对供电侧的参数、值域或单位，未载入。"],
    ["unchanged", "原供电侧的设置已经相同，没有需要载入的变更。"],
    ["busy", "已有本机操作，未载入文件。"],
    ["source_changed", "所选文件已变化或无法确认仍是同一文件。未载入，请重新打开。"],
    ["cleanup_unknown", "无法确认本机文件读取已关闭，未载入。请完全退出应用后再试。"],
    ["inventory_changed", "本机的计划清单已变化，未载入。请重新打开文件核对。"],
    ["invalid_target", "所选项不是本次核对的本机计划，未载入。"],
    ["review_stale", "预览已过期或证据已变化，未载入。请重新打开文件核对。"],
  ]);
  function revoke(ticket) {
    if (!ticketOk(ticket) || typeof api.cancel_personal_preset_rebase_locally !== "function") return;
    try { Promise.resolve(api.cancel_personal_preset_rebase_locally(ticket)).catch(() => {}); } catch {}
  }
  function reset(message = "") {
    generation++;
    revoke(migration);
    migration = permit = undefined;
    entry.disabled = false;
    state.textContent = message;
    reviewBox.replaceChildren();
    reviewBox.hidden = true;
  }
  const editFence = () => {
    if (permit && !permit()) reset("草案编辑已变化，未载入文件。");
  };
  const editEvents = ["input", "change", "click"];
  for (const event of editEvents) panel.addEventListener(event, editFence);
  const activeRequest = serial => serial === generation && active() && permit?.();
  const sideName = side => side === "ac" ? "接通电源" : "使用电池";
  function fill(draft, message) {
    const payload = JSON.stringify(draft, null, 2);
    if (payload?.length > 8192 || !payload || !permit?.()) return false;
    reset();
    if (!loadDraft(payload)) return false;
    state.textContent = message;
    return true;
  }
  function offer(item, serial) {
    if (!canMigrate() || !ticketOk(item.ticket) || !guid(item.source_id) ||
        !["ac", "dc"].includes(item.supply) || !Array.isArray(item.plans) ||
        !item.plans.length || item.plans.length > 128) return false;
    const plans = new Map();
    for (const plan of item.plans) {
      if (!guid(plan?.id) || plan.id === item.source_id || plans.has(plan.id) ||
          typeof plan.label !== "string" || !plan.label || plan.label.length > 128 || typeof plan.active !== "boolean") return false;
      plans.set(plan.id, plan);
    }
    if ([...plans.values()].filter(plan => plan.active).length !== 1) return false;
    migration = item.ticket;
    state.textContent = "这台电脑没有文件中的原电源计划。选择本机的替代计划，仅生成未保存草案。";
    const picker = element("select");
    picker.style.maxInlineSize = "100%";
    picker.append(new Option("请选择本机计划", ""));
    for (const plan of plans.values()) {
      picker.append(new Option(`${plan.label}${plan.active ? "（当前活动）" : ""} · ${plan.id}`, plan.id));
    }
    const label = element("label", "新基底（不是原计划）");
    label.append(picker);
    const preview = element("button", "核对替代计划");
    const cancel = element("button", "取消迁移");
    const loaded = element("button", "载入为未保存草案");
    for (const button of [preview, cancel, loaded]) button.type = "button";
    preview.disabled = loaded.disabled = true;
    loaded.hidden = true;
    const summary = element("div");
    summary.style.overflowWrap = "anywhere";
    reviewBox.append(element("h4", "更换草案基底"),
      element("p", `文件中的原计划：${item.source_id} · ${sideName(item.supply)}`),
      label, preview, cancel, summary, loaded);
    reviewBox.hidden = false;
    picker.focus();
    summary.tabIndex = -1;
    cancel.onclick = () => {
      reset("已取消迁移，没有载入或更改电源计划。");
      entry.focus();
    };
    picker.onchange = () => { preview.disabled = !plans.has(picker.value) || picker.disabled; };

    function describe(result, target) {
      if (!["review_ready", "review_blocked"].includes(result?.status) || result.source_id !== item.source_id ||
          result.target_id !== target || result.supply !== item.supply ||
          !Array.isArray(result.rows) || !result.rows.length || result.rows.length > 5 ||
          !Array.isArray(result.issues) || result.issues.length > 7 ||
          result.issues.some(issue => typeof issue !== "string" || issue.length > 256)) return false;
      const lines = element("ul");
      const labels = {difference:"不同", same:"已相同", unverified:"本机参数、单位或现值未能核对", out_of_domain:"目标超出本机可用值"};
      for (const row of result.rows) {
        if (!row || typeof row.name !== "string" || row.name.length > 80 ||
            !Object.hasOwn(labels, row.state) || !number(row.after) ||
            ![null, "%", "s"].includes(row.unit) || (row.before === null ? row.state !== "unverified" : !number(row.before))) return false;
        const unit = row.unit ?? "";
        const before = row.before === null ? "未知" : `${row.before}${unit}`;
        lines.append(element("li", `${row.name}：${before} → ${row.after}${unit}（${labels[row.state]}）`));
      }
      summary.replaceChildren(element("p", `替代计划：${plans.get(target).label} · ${target}（不是原基底）`),
        element("p", `只比较文件指定的「${sideName(item.supply)}」一侧，不更改另一侧。`), lines);
      for (const reason of result.issues) summary.append(element("p", reason));
      if (result.status === "review_ready") {
        if (result.issues.length || !result.rows.some(row => row.state === "difference") ||
            result.rows.some(row => !["difference", "same"].includes(row.state))) return false;
        state.textContent = "预览已核对。草案尚未载入；也未保存、创建、启用或切换任何电源计划。";
        loaded.hidden = loaded.disabled = false;
      } else {
        state.textContent = "不能完整迁移，未载入草案。可取消后重新打开文件、选择其他本机计划。";
      }
      return true;
    }

    preview.onclick = async () => {
      if (!activeRequest(serial) || preview.disabled || !plans.has(picker.value)) return;
      const target = picker.value, ticket = migration;
      preview.disabled = picker.disabled = true;
      state.textContent = "正在核对替代计划的参数和供电侧…";
      try {
        const result = await api.preview_personal_preset_rebase_locally(ticket, target);
        if (!activeRequest(serial)) return;
        if (!describe(result, target)) reset(messages.get(result?.status) || fallback);
        else summary.focus();
      } catch {
        if (activeRequest(serial)) reset(fallback);
      }
    };
    loaded.onclick = async () => {
      if (!activeRequest(serial) || loaded.disabled || !plans.has(picker.value)) return;
      const target = picker.value, ticket = migration;
      loaded.disabled = true;
      state.textContent = "正在重新核对所选文件和替代计划…";
      try {
        const result = await api.load_personal_preset_rebase_locally(ticket);
        if (!activeRequest(serial)) return;
        if (result?.status === "draft_only" && result.draft?.plan_id === target && result.draft.supply === item.supply &&
            fill(result.draft, "已载入为未保存草案，基底已换成本机所选计划。下一步仍需点击“核对并预览”；没有更改电源设置。")) return;
        reset(messages.get(result?.status) || fallback);
      } catch {
        if (activeRequest(serial)) reset(fallback);
      }
    };
    return true;
  }

  entry.onclick = async () => {
    if (!active() || entry.disabled) return;
    const canReplace = loadPermit();
    if (!canReplace) {
      state.textContent = "已有未保存的输入。请先保留或清空，再从文件载入。";
      return;
    }
    const serial = ++generation;
    permit = canReplace;
    entry.disabled = true;
    state.textContent = "请在本机选择个人草案文件。";
    try {
      const result = await api.import_personal_preset_file_locally();
      if (!activeRequest(serial)) {
        revoke(result?.ticket);
        if (serial === generation && active()) reset("草案编辑已变化，未载入文件。");
        return;
      }
      if (result?.status === "draft_only" && result.draft &&
          fill(result.draft, "文件已载入为草案，未保存或应用。下一步点击“核对并预览”。")) return;
      if (result?.status === "base_missing_rebase" && offer(result, serial)) return;
      revoke(result?.ticket);
      reset(messages.get(result?.status) || fallback);
    } catch {
      if (activeRequest(serial)) reset(fallback);
    }
  };
  return {reset, dispose() {
    for (const event of editEvents) panel.removeEventListener(event, editFence);
  }};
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
