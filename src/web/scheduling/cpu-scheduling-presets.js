/* Local saved preferences and explicit native-confirmed rule session controls. */
window.attachSchedulingPresets = function ({dialog, anchor, api, visible, selection, focusPriority, loadAffinityChoice, loadCpuSetsChoice}) {
  const el = (tag, text) => {
    const node = document.createElement(tag);
    if (text) node.textContent = text;
    return node;
  };
  const button = (text, click) => {
    const node = el("button", text);
    node.type = "button";
    node.addEventListener("click", click);
    return node;
  };
  const labels = {
    changed: "预设列表已变更，请先查看已存预设。",
    unavailable: "当前窗口、配置或权限无法核对，未继续操作。",
    unconfirmed: "保存结果无法确认，请先查看已存预设，不要直接重试。",
    duplicate_name: "名称已使用，请填写不同名称。",
    full: "已达到本机预设数量上限。",
    target_changed: "当前应用文件名或本机 CPU 拓扑与预设不符，未载入。",
    incompatible: "设置不适合此进程的当前状态。请选择允许范围内更小的 CPU 集合；优先级预设仅适用于当前为正常的进程。",
    invalid_store: "无法核对本机预设文件，未修改其中内容。",
    invalid_cpus: "请至少选择一个可用逻辑处理器。",
    cancelled: "已取消，未删除预设。",
    incompatible_topology: "文件或预设的逻辑拓扑与本机不完全一致，未执行迁移。",
    invalid_file: "这不是有效的单条 CPU 调度预设文件。",
    invalid_selection: "所选文件或位置不受支持，未执行迁移。",
    file_too_large: "预设文件过大，未读取。",
    exists: "该名称已有文件，请选择新文件名，不会覆盖。",
    outcome_unknown: "文件结果未确认，请检查所选位置，不要直接重试。",
    cleanup_unknown: "文件关闭或清理未确认，请先核对，不要直接重试。",
    policy_active: "请先停止本次 CPU 自动调度，再导入预设。",
  };
  function verifiedNumbers(values) {
    return Array.isArray(values) && values.length > 0 && values.length <= 64 &&
      values.every((n, i) => Number.isInteger(n) && n >= 0 && n < 64 && (!i || values[i - 1] < n));
  }
  function verifiedRecord(row) {
    return row && /^[a-f0-9]{32}$/.test(row.id) && typeof row.name === "string" &&
      typeof row.app === "string" &&
      (row.application_bound === undefined || (row.application_bound === true && ["affinity","cpu_sets","priority"].includes(row.kind))) &&
      ((["affinity","cpu_sets"].includes(row.kind) && verifiedNumbers(row.processors)) ||
        (row.kind === "priority" && Array.isArray(row.processors) && row.processors.length === 0));
  }
  const supported = () => ["list", "review", "save", "remove"].every(k =>
    typeof api()?.[k + "_cpu_scheduling_preset" + (k === "list" ? "s" : "") + "_locally"] === "function") &&
    typeof api()?.cpu_scheduling_preset_target_locally === "function";
  const panel = el("details");
  panel.id = "cpu-scheduling-presets";
  panel.append(el("summary", "CPU 调度预设（仅本机）"),
    el("p", "预设可与这一个本机程序绑定。绑定本身不会调整进程；可以手动载入，或在系统验证支持后单独启用本次自动调度。"));
  const status = el("p");
  status.id = "cpu-scheduling-preset-status";
  status.setAttribute("role", "status");
  const rows = el("ol");
  rows.setAttribute("aria-label", "已保存的 CPU 调度预设");
  const preview = el("p");
  preview.id = "cpu-scheduling-preset-preview";
  const edit = el("section");
  edit.hidden = true;
  const title = el("h3", "填写本机预设");
  const name = el("input");
  name.type = "text";
  name.maxLength = 60;
  name.id = "cpu-scheduling-preset-name";
  const label = el("label", "预设名称");
  label.htmlFor = name.id;
  const kind = el("select");
  kind.id = "cpu-scheduling-preset-kind";
  kind.append(new Option("指定逻辑处理器（硬亲和性）", "affinity"),
    new Option("低于正常优先级", "priority"), new Option("默认 CPU Set（软调度）", "cpu_sets"));
  const kindLabel = el("label", "预设类型");
  kindLabel.htmlFor = kind.id;
  const processors = el("fieldset");
  processors.id = "cpu-scheduling-preset-processors";
  const processorTitle = el("legend", "逻辑处理器（组 0）");
  const controls = el("div");
  controls.style.cssText = "display:flex; flex-wrap:wrap; gap:.45em; max-height:10rem; overflow:auto;";
  processors.append(processorTitle, controls);
  const supportNote = el("p");
  edit.append(title, label, name, kindLabel, kind, processors, supportNote);
  const refresh = button("查看已存预设", () => run(async (valid) => load(valid)));
  const add = button("为所选应用新建预设", () => openEditor(null));
  const transferSupported = () => ["export_cpu_scheduling_preset_file_locally", "import_cpu_scheduling_preset_file_locally"]
    .every(key => typeof api()?.[key] === "function");
  const transferNote = el("p", "文件含预设名称、应用文件名和逻辑拓扑，不含程序路径或绑定。导入只新增未绑定预设，不调整进程。");
  const importFile = button("导入 CPU 调度预设文件", () => transferRow(null));
  let revision, target, targetMode, previousKind, editing, editorRevision, editorInvalid = false, busy = false, generation = 0;
  let policy;
  const policySupported = () => ["cpu_scheduling_policy_status_locally", "enable_cpu_scheduling_policy_locally",
    "stop_cpu_scheduling_policy_locally"].every(k => typeof api()?.[k] === "function");
  const policyNote = el("p", "自动调度需要单独确认。最多监测 30 分钟，仅在可见专业模式内运行。");
  policyNote.setAttribute("role", "status");
  const inspectPolicy = button("查看自动调度状态", () => run(async valid => updatePolicy(await api().cpu_scheduling_policy_status_locally(), valid)));
  const keepPolicy = button("停止并保留当前掩码", () => stopPolicy(false));
  const restorePolicy = button("停止并恢复原进程掩码", () => stopPolicy(true));
  const policyState = {
    disabled: "未启用。", waiting: "已启用，等待唯一匹配的本机程序。",
    applied: "已核对自动应用成功，可选择保留或恢复原掩码。",
    ambiguous: "存在多个候选窗口或扫描不完整，未调整。",
    already_matching: "已核对匹配程序当前掩码，无需调整。",
    different_application: "同名程序的本机文件不匹配，未调整。",
    source_changed: "预设已修改，停止后续应用；仍可确认恢复已调整的进程。",
    restored: "已核对恢复并停止。", stopped_keep: "已停止，未恢复掩码。",
    scope_lost: "本次自动规则已结束，未自动恢复掩码。",
    changed_or_unavailable: "程序、拓扑、配置或当前状态有变化，已停止，未强制写入。",
    unavailable: "当前不能启用或继续自动调度。",
    cancelled: "已取消本次操作。", busy: "自动调度操作正在进行，请查看状态。",
    write_unconfirmed: "写入结果未确认，已停止且不会重试。请先核对进程状态。",
    write_cleanup_unconfirmed: "写入或清理未确认，已停止，不会重试。",
    cleanup_unconfirmed: "句柄清理未确认，已停止，请退出后核对进程。"
  };
  function updatePolicy(result, valid) {
    if (!valid()) return;
    if (typeof result?.active === "boolean" && typeof result?.available === "boolean") policy = result;
    policyNote.textContent = !policy?.available && !policy?.active && result?.status === "disabled"
      ? "当前版本尚未开放自动调度（须通过 Windows 实机验证）。"
      : policyState[result?.status] || "自动调度状态未确认，请查看状态。";
    flags();
  }
  function enablePolicy(row) {
    run(async (valid, context) => {
      try {
        updatePolicy(await api().enable_cpu_scheduling_policy_locally(context.view, context.index, row.id, revision), valid);
      } catch {
        policy = undefined;
        if (valid()) policyNote.textContent = "启用结果未确认，请先查看自动调度状态，不要重复启用。";
      }
    }, true);
  }
  function stopPolicy(restore) {
    run(async valid => {
      try { updatePolicy(await api().stop_cpu_scheduling_policy_locally(restore), valid); }
      catch {
        policy = undefined;
        if (valid()) policyNote.textContent = "停止结果未确认，请先查看自动调度状态，不要重复操作。";
      }
    });
  }

  let group, groupView, groupRevision, groupPicks = [];
  const groupSupported = () => ["cpu_scheduling_group_status_locally", "enable_cpu_scheduling_group_locally",
    "stop_cpu_scheduling_group_keep_locally", "restore_cpu_scheduling_group_member_locally"]
    .every(k => typeof api()?.[k] === "function");
  const groupPanel = el("section");
  groupPanel.append(el("h3", "多程序 CPU 调度（2–4 个程序）"),
    el("p", "在同一次扫描中逐一选择程序窗口，加入对应已绑定预设，再确认启用。逻辑处理器可重叠，不代表独占。最多监测 30 分钟，恢复按程序分别确认。"));
  const groupNote = el("p");
  groupNote.setAttribute("role", "status");
  const groupDraft = el("ol");
  groupDraft.setAttribute("aria-label", "本次拟启用的程序");
  const groupResults = el("ol");
  groupResults.setAttribute("aria-label", "多程序调度结果");
  const groupLabels = {...policyState, running:"本组已启用，分别核对各程序状态。",
    stopping:"已停止本组后续应用；可依次恢复其它程序或停止并保留。",
    stopped:"本组已停止，请核对各程序恢复结果。",
    kept:"已停止，保留进程当前掩码。", kept_unconfirmed:"保留状态未确认，请核对。",
    exited:"进程已退出。", source_changed:"预设改变，停止整组后续应用。仍有已应用程序可分别恢复。",
    ambiguous:"有多个候选窗口或扫描不完整，停止整组后续应用。",
    different_application:"发现同名但不同的程序文件，停止整组后续应用。"};
  const clearGroup = () => { groupPicks = []; groupView = groupRevision = undefined; groupDraft.replaceChildren(); };
  const groupRefresh = button("查看多程序调度状态", () => run(async valid =>
    updateGroup(await api().cpu_scheduling_group_status_locally(), valid)));
  const groupStart = button("确认并启用本组自动调度", () => run(async valid => {
    if (groupPicks.length < 2 || groupPicks.length > 4 || revision !== groupRevision ||
        selection()?.view !== groupView) return;
    try {
      const result = await api().enable_cpu_scheduling_group_locally(groupView,
        groupPicks.map(({id,index}) => ({id,index})), groupRevision);
      if (valid() && result?.active === true) clearGroup();
      updateGroup(result, valid);
    } catch {
      group = undefined;
      if (valid()) groupNote.textContent = "启用结果未确认，请查看多程序调度状态。";
    }
  }));
  const groupClear = button("清空本次选择", () => { clearGroup(); flags(); });
  const groupAction = action => run(async valid => {
    try { updateGroup(await action(), valid); }
    catch {
      group = undefined;
      if (valid()) groupNote.textContent = "结果未确认，请查看多程序调度状态，不要重复操作。";
    }
  });
  const groupKeep = button("停止整组并保留当前掩码", () => groupAction(() => api().stop_cpu_scheduling_group_keep_locally()));
  groupPanel.append(groupNote, groupDraft, groupStart, groupClear, groupRefresh, groupResults, groupKeep);
  function queueGroup(row) {
    run(async (valid, context) => {
      if (groupView !== undefined && (groupView !== context.view || groupRevision !== revision)) clearGroup();
      if (groupPicks.length >= 4 || groupPicks.some(p => p.id === row.id || p.app === row.app || p.index === context.index)) {
        groupNote.textContent = "最多 4 个不同程序；不能重复使用同一个窗口或预设。";
        return;
      }
      const result = await api().review_cpu_scheduling_preset_locally(context.view, context.index, row.id, revision);
      if (!valid()) return;
      if (result?.status !== "reviewed" || !verifiedRecord(result.preset) ||
          result.preset.id !== row.id || result.preset.application_bound !== true) {
        groupNote.textContent = "已选窗口与绑定预设未能核对，未加入。";
        return;
      }
      groupView = context.view;
      groupRevision = revision;
      groupPicks.push({id:row.id, app:row.app, index:context.index});
      groupDraft.append(el("li", row.name + " · " + row.app + " · 逻辑处理器 " + row.processors.join("、")));
      groupNote.textContent = "已加入待确认选择，没有调整进程。";
    }, true);
  }
  function updateGroup(result, valid) {
    if (!valid()) return;
    if (typeof result?.active === "boolean" && typeof result?.available === "boolean" && Array.isArray(result.members)
        && result.members.length <= 4 && result.members.every(m => /^[a-f0-9]{32}$/.test(m.id) &&
          typeof m.name === "string" && typeof m.app === "string" && typeof m.restore === "boolean")) {
      group = result;
      groupResults.replaceChildren(...result.members.map(m => {
        const item = el("li");
        item.append(el("p", m.name + " · " + m.app + " · " + (groupLabels[m.status] || "状态未确认")));
        if (m.restore) {
          const restore = button("恢复此程序并停止后续应用", () => groupAction(() =>
            api().restore_cpu_scheduling_group_member_locally(m.id)));
          restore.setAttribute("aria-label", restore.textContent + " " + m.name);
          item.append(restore);
        }
        return item;
      }));
    }
    groupNote.textContent = result?.status === "disabled" && result?.available === false
      ? "当前版本尚未开放多程序自动调度（须通过 Windows 实机验证）。"
      : groupLabels[result?.status] || "多程序调度状态未确认，请查看状态。";
    flags();
  }

  function invalidateEditor(message) {
    if (!target) return;
    editorInvalid = true;
    supportNote.textContent = message + " 本次输入已保留，不能保存；请复制需要的内容，再从已存列表重新打开编辑。";
  }

  function unknownWrite() {
    revision = undefined;
    clearGroup();
    invalidateEditor("上次写入结果未核对，请先查看已存预设。");
  }

  function matches(a, b) {
    return !!a === !!b && (!a || (a.view === b.view && a.index === b.index && a.generation === b.generation));
  }
  function validity(start, context, checkTarget) {
    return () => visible() && panel.open && generation === start &&
      (!checkTarget || matches(context, selection()));
  }
  function report(reply, fallback) {
    status.textContent = Object.hasOwn(labels, reply?.status) ? labels[reply.status] : fallback;
  }
  function flags() {
    const available = supported() && visible() && panel.open;
    add.disabled = busy || !available || !selection() || typeof revision !== "string";
    refresh.disabled = busy || !available;
    importFile.hidden = transferNote.hidden = !transferSupported();
    importFile.disabled = busy || !available || !!target || typeof revision !== "string";
    for (const control of [inspectPolicy, keepPolicy, restorePolicy, policyNote]) control.hidden = !policySupported();
    inspectPolicy.disabled = busy || !available;
    keepPolicy.disabled = busy || !available || policy?.active !== true;
    restorePolicy.disabled = busy || !available || policy?.restore !== true;
    groupPanel.hidden = !groupSupported();
    groupRefresh.disabled = busy || !available;
    groupStart.disabled = busy || !available || group?.available !== true || group?.active === true ||
      policy?.active === true || groupPicks.length < 2 || revision !== groupRevision || selection()?.view !== groupView;
    groupKeep.disabled = busy || !available || group?.active !== true;
    groupClear.disabled = busy || !groupPicks.length;
    for (const control of groupResults.querySelectorAll("button")) control.disabled = busy || !available || group?.active !== true;
    for (const row of rows.querySelectorAll("li")) {
      for (const control of row.querySelectorAll("button")) {
        control.disabled = busy || !available || typeof revision !== "string" ||
          (control.dataset.needsTarget === "true" && !selection()) ||
          (control.dataset.policy === "true" && (policy?.available !== true || policy?.active === true || group?.active === true)) ||
          (control.dataset.group === "true" && (group?.available !== true || group?.active === true ||
            policy?.active === true || groupPicks.length >= 4));
      }
    }
    for (const control of edit.querySelectorAll("input,select,button")) control.disabled = busy;
    save.disabled ||= !target || editorInvalid || typeof editorRevision !== "string" || revision !== editorRevision;
    processors.hidden = kind.value === "priority";
    kind.options[1].disabled = target?.priority !== "normal";
  }

  async function run(action, checkTarget = false, mutating = false) {
    if (busy || !visible() || !panel.open || !supported()) return;
    const context = selection();
    if (checkTarget && !context) return;
    const valid = validity(generation, context, checkTarget);
    busy = true;
    flags();
    try { await action(valid, context); }
    catch {
      if (mutating) unknownWrite();
      if (valid()) report(null, "未能核对结果，请先查看已存预设。");
    }
    finally { busy = false; flags(); }
  }
  function closeEditor() {
    target = targetMode = previousKind = editing = editorRevision = undefined;
    editorInvalid = false;
    edit.hidden = true;
    name.value = "";
    controls.replaceChildren();
  }
  function invalidate(clear = false) {
    generation++;
    if (clear) clearGroup();
    closeEditor();
    preview.textContent = "";
    flags();
  }
  function render(items) {
    rows.replaceChildren(...items.map(row => {
      const summary = row.kind === "priority" ? "低于正常优先级" :
        (row.kind === "cpu_sets" ? "默认 CPU Set " : "逻辑处理器 ") + row.processors.join("、");
      const item = el("li");
      const bound = row.application_bound === true;
      item.append(el("p", row.name + " · " + row.app + " · " + summary +
        (bound ? " · 已绑定本机程序（手动应用）" : "")));
      const review = button("核对并载入选择", () => reviewRow(row));
      const change = button("编辑预设", () => openEditor(row));
      const remove = button("删除预设", () => removeRow(row));
      review.dataset.needsTarget = change.dataset.needsTarget = "true";
      const bind = ["affinity","cpu_sets","priority"].includes(row.kind) && typeof api()?.bind_cpu_scheduling_preset_application_locally === "function"
        ? button(bound ? "解除程序绑定" : "绑定所选程序", () => bindRow(row, !bound)) : null;
      if (bind) bind.dataset.needsTarget = bound ? "false" : "true";
      const activate = bound && row.kind === "affinity" && policySupported() ? button("启用本次自动调度", () => enablePolicy(row)) : null;
      if (activate) { activate.dataset.needsTarget = "true"; activate.dataset.policy = "true"; }
      const groupAdd = bound && row.kind === "affinity" && groupSupported() ? button("加入本次多程序调度", () => queueGroup(row)) : null;
      if (groupAdd) { groupAdd.dataset.needsTarget = "true"; groupAdd.dataset.group = "true"; }
      const exportFile = transferSupported() ? button("导出预设文件", () => transferRow(row)) : null;
      for (const control of [review, change, bind, activate, groupAdd, exportFile, remove].filter(Boolean)) {
        control.setAttribute("aria-label", control.textContent + " " + row.name);
        item.append(control);
      }
      return item;
    }));
  }
  async function load(valid) {
    const result = await api().list_cpu_scheduling_presets_locally();
    if (!valid()) return;
    if (result?.status !== "ready" || !(/^(?:empty|[a-f0-9]{64})$/.test(result.revision)) ||
        !Array.isArray(result.items) || result.items.length > 24 || !result.items.every(verifiedRecord)) {
      revision = undefined;
      clearGroup();
      render([]);
      report(result, "无法读取本机预设。");
      return;
    }
    if (groupRevision !== undefined && groupRevision !== result.revision) clearGroup();
    revision = result.revision;
    render(result.items);
    status.textContent = result.items.length ? "已读取本机预设。" : "尚未保存 CPU 调度预设。";
    if (policySupported()) updatePolicy(await api().cpu_scheduling_policy_status_locally(), valid);
    if (groupSupported()) updateGroup(await api().cpu_scheduling_group_status_locally(), valid);
    if (target && editorRevision !== revision) {
      invalidateEditor("已存预设与打开编辑时的版本不同。");
      status.textContent = supportNote.textContent;
    }
  }
  function validTarget(result, mode) {
    const current = result?.selected;
    return result?.status === "available" && typeof result.app === "string" && verifiedNumbers(result.allowed) &&
      /^[a-f0-9]{64}$/.test(result.snapshot) && (mode !== "cpu_sets" ||
        (Array.isArray(current) && (!current.length || verifiedNumbers(current)) &&
          current.every(n => result.allowed.includes(n))));
  }
  function showProcessorInputs(result, selected) {
    controls.replaceChildren(...result.allowed.map(n => {
      const option = el("label");
      const box = el("input");
      box.type = "checkbox";
      box.value = String(n);
      box.checked = selected.includes(n);
      option.append(box, document.createTextNode(" " + n));
      return option;
    }));
  }
  function changeKind() {
    const next = kind.value, mode = next === "cpu_sets" ? "cpu_sets" : undefined;
    if (!target || mode === targetMode) { previousKind = next; flags(); return; }
    const prior = previousKind;
    run(async (valid, context) => {
      let result;
      try {
        result = await api().cpu_scheduling_preset_target_locally(context.view, context.index, ...(mode ? [mode] : []));
      } catch { /* keep the original reviewed editor instead of promoting a stale witness */ }
      if (!valid()) return;
      if (!validTarget(result, mode) || target.app !== result.app) {
        kind.value = prior;
        supportNote.textContent = "无法核对该调度类型的选项，已保留原类型。";
        return;
      }
      target = result;
      targetMode = mode;
      previousKind = next;
      showProcessorInputs(result, editing?.kind === next ? editing.processors : []);
      supportNote.textContent = mode === "cpu_sets"
        ? "仅保存组 0 逻辑处理器选择。载入时重新核对当前 CPU Set 映射；不是独占或逐线程分配。"
        : "此列表仅列所选进程本次允许的逻辑处理器，保存不会改动进程。";
    }, true);
  }
  function openEditor(row) {
    run(async (valid, context) => {
      const seen = revision;
      if (typeof seen !== "string") return;
      const requested = row?.kind === "cpu_sets" ? "cpu_sets" : undefined;
      const result = await api().cpu_scheduling_preset_target_locally(context.view, context.index, ...(requested ? [requested] : []));
      if (!valid()) return;
      if (!validTarget(result, requested) || (row && row.app !== result.app)) {
        report(result, "未能核对同一应用。请重新选择本机窗口。");
        return;
      }
      target = result;
      targetMode = requested;
      editing = row;
      editorRevision = seen;
      editorInvalid = false;
      title.textContent = "为 " + result.app + (row ? " 编辑预设" : " 新建预设");
      name.value = row?.name || "";
      kind.value = previousKind = row?.kind || "affinity";
      showProcessorInputs(result, row?.processors ?? []);
      supportNote.textContent = "此列表仅列所选进程本次允许的逻辑处理器，保存不会改动进程。" +
        (row?.application_bound === true ? " 修改此预设会解除旧程序绑定；可再确认新的绑定。" : "");
      edit.hidden = false;
      name.focus();
      status.textContent = "";
    }, true);
  }
  function reviewRow(row) {
    run(async (valid, context) => {
      preview.textContent = "";
      const reply = await api().review_cpu_scheduling_preset_locally(context.view, context.index, row.id, revision);
      if (!valid()) return;
      const preset = reply?.preset;
      if (reply?.status !== "reviewed" || reply.selection !== "manual_only" ||
          !verifiedRecord(preset) || preset.id !== row.id || !verifiedNumbers(reply.allowed)) {
        report(reply, "无法核对该预设。");
        return;
      }
      const priority = preset.kind === "priority";
      const action = priority ? "低于正常优先级" : (preset.kind === "cpu_sets" ? "默认 CPU Set " : "逻辑处理器 ") + preset.processors.join("、");
      preview.textContent = "已核对当前窗口与 CPU 拓扑：" + action + "。没有调整进程。";
      if (priority && focusPriority({id:preset.id, revision})) {
        status.textContent = "如要应用，请点击已聚焦的“调为低于正常”，再在本机确认。";
      } else if (preset.kind === "cpu_sets" && loadCpuSetsChoice?.(
          {status:"available", available:reply.allowed, selected:reply.selected, snapshot:reply.snapshot},
          preset.processors, {id:preset.id, revision}, preset.application_bound === true)) {
        status.textContent = "已载入默认 CPU Set 选择，尚未调整进程。点击应用后需本机确认。";
      } else if (preset.kind === "affinity" && loadAffinityChoice(reply.allowed, preset.processors, {id:preset.id, revision},
          preset.application_bound === true)) {
        status.textContent = preset.application_bound === true
          ? "已载入本机程序规则，尚未调整进程。点击“限制使用所选处理器”，在本机核对后确认。"
          : "已将预设载入手动控件，尚未调整进程。可编辑选择，或点击“限制使用所选处理器”再确认。";
      } else {
        status.textContent = "当前未开放或暂不能调整，只核对预设，不会修改进程。";
      }
    }, true);
  }
  function bindRow(row, enabled) {
    run(async (valid, context) => {
      const reply = await api().bind_cpu_scheduling_preset_application_locally(
        context?.view ?? null, context?.index ?? null, row.id, revision, enabled);
      if (!valid()) { unknownWrite(); return; }
      if (reply?.status === "saved") {
        await load(valid);
        if (valid() && !editorInvalid) status.textContent = enabled
          ? "已绑定本机程序，没有调整进程。" : "已解除绑定，预设仍保留。";
      } else if (reply?.status === "cancelled") status.textContent = "已取消，未保存绑定变更。";
      else {
        if (reply?.status === "changed") {
          revision = undefined;
          invalidateEditor("已存预设与打开编辑时的版本不同。");
        } else if (reply?.status === "unconfirmed" || !Object.hasOwn(labels, reply?.status)) unknownWrite();
        report(reply, "未能核对绑定结果，请先查看已存预设。");
      }
    }, enabled, true);
  }
  function transferRow(row) {
    const importing = row === null;
    run(async valid => {
      if (!transferSupported() || typeof revision !== "string" || importing && target) return;
      const reply = importing ? await api().import_cpu_scheduling_preset_file_locally(revision) :
        await api().export_cpu_scheduling_preset_file_locally(row.id, revision);
      if (!valid()) {
        if (importing && (reply?.status === "imported" || reply?.status === "unconfirmed")) unknownWrite();
        return;
      }
      if (reply?.status === "imported" && importing) {
        await load(valid);
        if (valid() && typeof revision === "string") status.textContent = "已新增未绑定的 CPU 调度预设，没有调整进程。";
      } else if (reply?.status === "exported" && !importing) {
        status.textContent = "已导出一个预设文件，未修改本机预设。";
      } else if (reply?.status === "cancelled") {
        status.textContent = "已取消，没有迁移预设。";
      } else {
        if (reply?.status === "changed") {
          revision = undefined;
          invalidateEditor("已存预设或所选文件与核对时不同。");
        } else if (importing && (reply?.status === "unconfirmed" || !Object.hasOwn(labels, reply?.status))) {
          unknownWrite();
        }
        report(reply, "迁移结果未确认，请先核对，不要直接重试。");
      }
    }, false, importing);
  }
  function removeRow(row) {
    run(async (valid) => {
      const reply = await api().remove_cpu_scheduling_preset_locally(row.id, revision);
      if (!valid()) { unknownWrite(); return; }
      if (reply?.status === "saved") {
        await load(valid);
        if (valid() && !editorInvalid) status.textContent = "已删除预设，未调整进程。";
      }
      else {
        if (reply?.status === "changed") {
          revision = undefined;
          invalidateEditor("已存预设与打开编辑时的版本不同。");
        } else if (reply?.status === "unconfirmed" || !Object.hasOwn(labels, reply?.status)) {
          unknownWrite();
        }
        report(reply, "未能核对删除结果，请先查看已存预设。");
      }
    }, false, true);
  }
  const save = button("保存 CPU 调度预设", () => run(async (valid, context) => {
    if (!target || editorInvalid || typeof editorRevision !== "string" || editorRevision !== revision) {
      status.textContent = "请先查看已存预设，再重新打开编辑。";
      return;
    }
    if (!name.value.trim()) {
      status.textContent = "请填写预设名称并核对当前应用。";
      return;
    }
    const submittedRevision = editorRevision;
    const processors = kind.value !== "priority"
      ? [...controls.querySelectorAll("input:checked")].map(box => Number(box.value)) : [];
    if (kind.value === "cpu_sets" && (!processors.length || targetMode !== "cpu_sets" ||
        processors.length === target.selected?.length && processors.every((v,i) => v === target.selected[i]))) {
      status.textContent = "请选择至少一个且不同于当前默认 CPU Set 的逻辑处理器。";
      return;
    }
    if (kind.value === "affinity" && (!processors.length || processors.length === target.allowed.length)) {
      status.textContent = "请选择至少一个、但不是全部当前允许的逻辑处理器。";
      return;
    }
    const reply = await api().save_cpu_scheduling_preset_locally(context.view, context.index, submittedRevision,
      {id:editing?.id ?? null, name:name.value, kind:kind.value, processors, snapshot:target.snapshot});
    if (!valid()) { unknownWrite(); return; }
    if (reply?.status === "saved") { closeEditor(); await load(valid); if (valid()) status.textContent = "已保存 CPU 调度预设，未调整进程。"; }
    else {
      if (reply?.status === "changed") {
        revision = undefined;
        invalidateEditor("已存预设与打开编辑时的版本不同。");
      } else if (reply?.status === "unconfirmed" || !Object.hasOwn(labels, reply?.status)) {
        unknownWrite();
      }
      report(reply, "保存结果未核对，请先查看已存预设。");
    }
  }, true, true));
  edit.append(save, button("取消编辑", () => { closeEditor(); flags(); }));
  panel.append(refresh, add, importFile, transferNote, rows, preview, edit, status,
    policyNote, inspectPolicy, keepPolicy, restorePolicy, groupPanel);
  anchor.before(panel);
  panel.addEventListener("toggle", () => {
    if (!panel.open) invalidate(true);
    flags();
  });
  kind.addEventListener("change", changeKind);
  dialog.addEventListener("close", () => {
    panel.open = false;
    revision = undefined;
    policy = group = undefined;
    rows.replaceChildren();
    status.textContent = "";
    invalidate(true);
  });
  flags();
  return {refreshCapability() { panel.hidden = !supported(); flags(); }, invalidate};
};
