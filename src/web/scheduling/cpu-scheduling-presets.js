/* Local saved preferences and explicit native-confirmed rule session controls. */
window.attachSchedulingPresets = function ({dialog, anchor, api, visible, selection, focusPriority, loadAffinityChoice}) {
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
  };
  function verifiedNumbers(values) {
    return Array.isArray(values) && values.length > 0 && values.length <= 64 &&
      values.every((n, i) => Number.isInteger(n) && n >= 0 && n < 64 && (!i || values[i - 1] < n));
  }
  function verifiedRecord(row) {
    return row && /^[a-f0-9]{32}$/.test(row.id) && typeof row.name === "string" &&
      typeof row.app === "string" &&
      (row.application_bound === undefined || (row.application_bound === true && row.kind === "affinity")) &&
      ((row.kind === "affinity" && verifiedNumbers(row.processors)) ||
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
    new Option("低于正常优先级", "priority"));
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
  let revision, target, editing, editorRevision, editorInvalid = false, busy = false, generation = 0;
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

  function invalidateEditor(message) {
    if (!target) return;
    editorInvalid = true;
    supportNote.textContent = message + " 本次输入已保留，不能保存；请复制需要的内容，再从已存列表重新打开编辑。";
  }

  function unknownWrite() {
    revision = undefined;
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
    for (const control of [inspectPolicy, keepPolicy, restorePolicy, policyNote]) control.hidden = !policySupported();
    inspectPolicy.disabled = busy || !available;
    keepPolicy.disabled = busy || !available || policy?.active !== true;
    restorePolicy.disabled = busy || !available || policy?.restore !== true;
    for (const row of rows.querySelectorAll("li")) {
      for (const control of row.querySelectorAll("button")) {
        control.disabled = busy || !available || typeof revision !== "string" ||
          (control.dataset.needsTarget === "true" && !selection()) ||
          (control.dataset.policy === "true" && (policy?.available !== true || policy?.active === true));
      }
    }
    for (const control of edit.querySelectorAll("input,select,button")) control.disabled = busy;
    save.disabled ||= !target || editorInvalid || typeof editorRevision !== "string" || revision !== editorRevision;
    processors.hidden = kind.value !== "affinity";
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
    target = editing = editorRevision = undefined;
    editorInvalid = false;
    edit.hidden = true;
    name.value = "";
    controls.replaceChildren();
  }
  function invalidate() {
    generation++;
    closeEditor();
    preview.textContent = "";
    flags();
  }
  function render(items) {
    rows.replaceChildren(...items.map(row => {
      const summary = row.kind === "affinity" ? "逻辑处理器 " + row.processors.join("、") : "低于正常优先级";
      const item = el("li");
      const bound = row.application_bound === true;
      item.append(el("p", row.name + " · " + row.app + " · " + summary +
        (bound ? " · 已绑定本机程序（手动应用）" : "")));
      const review = button("核对并载入选择", () => reviewRow(row));
      const change = button("编辑预设", () => openEditor(row));
      const remove = button("删除预设", () => removeRow(row));
      review.dataset.needsTarget = change.dataset.needsTarget = "true";
      const bind = row.kind === "affinity" && typeof api()?.bind_cpu_scheduling_preset_application_locally === "function"
        ? button(bound ? "解除程序绑定" : "绑定所选程序", () => bindRow(row, !bound)) : null;
      if (bind) bind.dataset.needsTarget = bound ? "false" : "true";
      const activate = bound && policySupported() ? button("启用本次自动调度", () => enablePolicy(row)) : null;
      if (activate) { activate.dataset.needsTarget = "true"; activate.dataset.policy = "true"; }
      for (const control of [review, change, bind, activate, remove].filter(Boolean)) {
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
      render([]);
      report(result, "无法读取本机预设。");
      return;
    }
    revision = result.revision;
    render(result.items);
    status.textContent = result.items.length ? "已读取本机预设。" : "尚未保存 CPU 调度预设。";
    if (policySupported()) updatePolicy(await api().cpu_scheduling_policy_status_locally(), valid);
    if (target && editorRevision !== revision) {
      invalidateEditor("已存预设与打开编辑时的版本不同。");
      status.textContent = supportNote.textContent;
    }
  }
  function openEditor(row) {
    run(async (valid, context) => {
      const seen = revision;
      if (typeof seen !== "string") return;
      const result = await api().cpu_scheduling_preset_target_locally(context.view, context.index);
      if (!valid()) return;
      if (result?.status !== "available" || typeof result.app !== "string" || !verifiedNumbers(result.allowed) || !/^[a-f0-9]{64}$/.test(result.snapshot) ||
          (row && row.app !== result.app)) {
        report(result, "未能核对同一应用。请重新选择本机窗口。");
        return;
      }
      target = result;
      editing = row;
      editorRevision = seen;
      editorInvalid = false;
      title.textContent = "为 " + result.app + (row ? " 编辑预设" : " 新建预设");
      name.value = row?.name || "";
      kind.value = row?.kind || "affinity";
      controls.replaceChildren(...result.allowed.map(n => {
        const option = el("label");
        const box = el("input");
        box.type = "checkbox";
        box.value = String(n);
        box.checked = row?.processors.includes(n) === true;
        option.append(box, document.createTextNode(" " + n));
        return option;
      }));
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
      const action = priority ? "低于正常优先级" : "逻辑处理器 " + preset.processors.join("、");
      preview.textContent = "已核对当前窗口与 CPU 拓扑：" + action + "。没有调整进程。";
      if (priority && focusPriority()) {
        status.textContent = "如要应用，请点击已聚焦的“调为低于正常”，再在本机确认。";
      } else if (!priority && loadAffinityChoice(reply.allowed, preset.processors, {id:preset.id, revision},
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
    const processors = kind.value === "affinity"
      ? [...controls.querySelectorAll("input:checked")].map(box => Number(box.value)) : [];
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
  panel.append(refresh, add, rows, preview, edit, status, policyNote, inspectPolicy, keepPolicy, restorePolicy);
  anchor.before(panel);
  panel.addEventListener("toggle", () => {
    if (!panel.open) invalidate();
    flags();
  });
  kind.addEventListener("change", flags);
  dialog.addEventListener("close", () => {
    panel.open = false;
    revision = undefined;
    policy = undefined;
    rows.replaceChildren();
    status.textContent = "";
    invalidate();
  });
  flags();
  return {refreshCapability() { panel.hidden = !supported(); flags(); }, invalidate};
};
