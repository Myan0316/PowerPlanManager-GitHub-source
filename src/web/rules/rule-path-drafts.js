// Separate local draft: full paths never enter the live filename rule editor.
function appendRulePathDraft(parent, api, {button, work, renderDrafts, invalidateDraftList, markDirty}) {
  const panel = element("details");
  panel.id = "rule-path-draft";
  const summary = element("summary", "按完整 EXE 路径建立草稿");
  const bindingAvailable = typeof api.bind_auto_rule_path_locally === "function";
  const restingText = bindingAvailable
    ? "只在本机保存停用草稿，再在已存草稿中原生绑定本机程序。运行仍须通过本机授权和原生验收，不会把路径改成文件名。"
    : "只在本机保存停用草稿。当前版本不能核对或启用完整路径匹配，不会把路径改成文件名匹配。";
  const timing = element("p", restingText);
  panel.append(summary, timing);
  const name = field(panel, "草稿名称", element("input"));
  name.maxLength = 64;
  const paths = field(panel, "完整 EXE 路径（每行一个）", element("textarea"));
  paths.rows = 3;
  paths.spellcheck = false;
  paths.autocomplete = "off";
  paths.placeholder = "C:\\Games\\game.exe";
  const filenames = field(panel, "文件名匹配（每行一个）", element("textarea"));
  filenames.rows = 2;
  filenames.spellcheck = false;
  const namesLabel = filenames.parentElement;
  const grid = element("div", "", "fields");
  const options = () => [["", "请选择计划"], ...planOptions()];
  const target = selector(grid, "草稿目标计划", options(), "");
  const hasConditions = typeof api.save_auto_rule_draft_with_condition === "function";
  const application = hasConditions ? selector(grid, "独立草稿的应用条件",
    [["running", "应用在运行"], ["foreground", "应用在前台"]], "running") : null;
  const supply = hasConditions ? selector(grid, "独立草稿的供电条件",
    [["any", "不限供电"], ["ac", "仅插电时"], ["battery", "仅使用电池时"]], "any") : null;
  const policy = selector(grid, hasConditions ? "草稿不再满足条件后" : "草稿退出后",
    [["previous", "恢复上一个计划"], ["plan", "切换至指定计划"]]);
  const fallback = selector(grid, "草稿恢复计划", options(), "");
  const cooldown = field(grid, "草稿冷却秒数", element("input"));
  Object.assign(cooldown, {type: "number", min: 3, max: 120, required: true, value: 8});
  const interval = selector(grid, "独立草稿共用检查间隔（秒）", [3, 4, 5].map(n => [n, n]), "4");
  panel.append(grid);
  let changed = false, sharedInterval = null, epoch = 0, editing, copyingFilename = false;
  const invalidate = () => { ++epoch; };
  document.addEventListener("visibilitychange", invalidate);
  window.addEventListener("ppm-desktop-visibility", invalidate);
  const lifecycle = new MutationObserver(invalidate);
  for (const details of [parent, panel]) lifecycle.observe(details, {attributes:true, attributeFilter:["open"]});
  const revise = value => { changed = value; markDirty(value); };
  const showFallback = () => { fallback.parentElement.hidden = policy.value !== "plan"; };
  function reset() {
    name.value = paths.value = filenames.value = target.value = fallback.value = "";
    editing = undefined;
    copyingFilename = false;
    namesLabel.hidden = true;
    summary.textContent = "按完整 EXE 路径建立草稿";
    save.textContent = "另存为完整路径草稿";
    save.disabled = false;
    timing.textContent = restingText;
    policy.value = "previous";
    if (application) application.value = "running";
    if (supply) supply.value = "any";
    cooldown.value = "8";
    interval.value = String(sharedInterval ?? 4);
    showFallback();
    revise(false);
  }
  panel.addEventListener("input", () => revise(true));
  panel.addEventListener("change", () => { revise(true); showFallback(); });
  const lines = control => control.value.split(/\r?\n/).filter(line => line !== "");
  const visible = () => panel.open && parent.open && !!panel.closest("dialog[open]") &&
    !document.hidden && window.desktopVisible !== false;
  function finish() {
    reset();
    panel.open = false;
    requestAnimationFrame(() => { if (summary.isConnected) summary.focus(); });
  }
  const save = button("另存为完整路径草稿", () => work(async () => {
    const full = lines(paths), names = lines(filenames);
    if (!name.value.trim()) return "请填写草稿名称。";
    const requiresPath = editing ? editing.rule.matches.some(match => match.kind === "path") : !copyingFilename;
    if (!full.length && !requiresPath && !names.length) return "请至少填写一个应用匹配项。";
    if ((!full.length && requiresPath) || full.length + names.length > 64 || full.some(value =>
      value.length > 520 || !/^[a-z]:\\[^<>:"/|?*\x00-\x1f]+\.exe$/i.test(value) ||
      value.slice(3).split("\\").some(segment => !segment || /[ .]$/.test(segment)))) {
      return "请填写本机 EXE 完整路径，每行一个；匹配项合计不超过 64 个。";
    }
    if (!target.value || policy.value === "plan" && !fallback.value) return "请选择目标及必要的恢复计划。";
    if (!cooldown.checkValidity()) return "请填写 3～120 之间的整数秒。";
    if (!visible()) return "请在可见的本机窗口保存。";
    const sentAt = epoch;
    const draft = {
      Paths: full, FileNames: names, TargetPlan: target.value,
      Restore: policy.value, RestorePlan: policy.value === "plan" ? fallback.value : null,
      CooldownSeconds: Number(cooldown.value), IntervalSeconds: Number(interval.value),
      ...(hasConditions ? {Condition: {app_match: application.value, power: supply.value}} : {}),
    };
    if (editing) {
      const {book, rule, revision, currentRevision} = editing;
      function requireRefresh(message) {
        editing.revision = null;
        save.disabled = true;
        invalidateDraftList();
        return message;
      }
      if (!revision || revision !== currentRevision) {
        return requireRefresh("草稿列表已变化，未保存。请先查看已存草稿并重新载入要编辑的一份。当前输入保留。");
      }
      let result;
      try { result = await api.update_auto_rule_draft_locally(rule.id, revision, name.value, draft); }
      catch { /* The write may already have happened; do not replay. */ }
      if (lifecycle.takeRecords().length) invalidate();
      if (sentAt !== epoch || !visible()) {
        return requireRefresh("未收到可核对的保存结果。请先查看已存草稿，不要直接重试。当前输入保留。");
      }
      if (result?.status === "cancelled") return "已取消保存，当前输入保留。";
      if (result?.status === "invalid") return "草稿参数未通过核对，未保存。请检查匹配应用、名称或计划。";
      if (result?.status === "name_conflict") return "已有同名草稿，未保存。请使用另一个名称。";
      if (result?.status === "path_downgrade") {
        return "这份草稿已有同名的完整路径匹配，不能新增范围更宽的文件名匹配。未保存；当前输入保留。";
      }
      if (["changed","blocked"].includes(result?.status)) {
        return requireRefresh("草稿列表或本机状态已变化，未保存。请先查看已存草稿并重新载入。当前输入保留。");
      }
      if (result?.status === "unchanged" && result.updated_id === rule.id && result.revision === revision) {
        finish();
        return "没有可保存的改动。";
      }
      const row = result?.draft;
      if (result?.status !== "updated" || result.updated_id !== rule.id ||
          typeof result.revision !== "string" || !/^[0-9a-f]{64}$/.test(result.revision) || result.revision === revision ||
          row?.id !== rule.id || row.order !== rule.order || row.enabled !== false || !Array.isArray(row.matches)) {
        return requireRefresh("未收到可核对的保存结果。请先查看已存草稿，不要直接重试。当前输入保留。");
      }
      renderDrafts({...book, revision:result.revision, rules:book.rules.map(item => item.id === row.id ? row : item)});
      finish();
      return "已更新停用草稿。正在运行的规则、待用配置和电源计划未变。";
    }
    let book;
    const pathSave = !copyingFilename || full.length > 0;
    try {
      book = pathSave ? await api.save_auto_rule_path_draft(name.value, draft)
        : await api.save_auto_rule_draft_with_condition(name.value, {
          Enabled:false, Processes:names, TargetPlan:draft.TargetPlan,
          Restore:draft.Restore, RestorePlan:draft.RestorePlan,
          CooldownSeconds:draft.CooldownSeconds, IntervalSeconds:draft.IntervalSeconds,
        }, draft.Condition);
    } catch {
      // Do not surface raw exceptions which can carry client or system paths.
      return "未收到可核对的另存结果。请先查看已存草稿，再核对名称、匹配项和共用间隔。";
    }
    if (sentAt !== epoch || !visible() || (pathSave && (book?.status !== "saved" || book.activation_available !== false)) ||
        !Array.isArray(book?.rules)) {
      return "未收到可核对的另存结果。请先查看已存草稿，不要直接重试。";
    }
    renderDrafts(book);
    finish();
    return pathSave ? "已另存为停用的完整路径草稿，运行中的规则未改变。"
      : "已另存为停用草稿副本，运行中的规则未改变。";
  }));
  panel.append(element("div", "", "actions"));
  panel.lastElementChild.append(save, button("放弃本次草稿编辑", () => {
    reset();
    panel.open = false;
    summary.focus();
  }));
  reset();
  parent.append(panel);
  return {
    dispose() {
      invalidate();
      lifecycle.disconnect();
      document.removeEventListener("visibilitychange", invalidate);
      window.removeEventListener("ppm-desktop-visibility", invalidate);
    },
    observeBook(book) {
      if (editing) editing.currentRevision = book.revision;
      if (book.rules.length && [3, 4, 5].includes(book.interval_seconds)) {
        sharedInterval = book.interval_seconds;
        interval.value = String(sharedInterval);
        interval.disabled = true;
      } else if (!book.rules.length) {
        sharedInterval = null;
        interval.disabled = false;
      }
    },
    load(rule, book, forEdit = false) {
      if (changed && !confirm(forEdit ? "放弃本次未保存的编辑，重新载入这份草稿？" :
        "放弃未另存的完整路径草稿，载入这份副本？")) return;
      this.observeBook(book);
      reset();
      if (forEdit) {
        editing = {book, rule, revision:book.revision, currentRevision:book.revision};
        summary.textContent = "编辑已存停用草稿";
        save.textContent = "保存此草稿的修改";
        timing.textContent = "保存只更新这份停用草稿，不改顺序、正在运行的规则或待用配置。";
      } else if (hasConditions && !rule.matches.some(match => match.kind === "path")) {
        copyingFilename = true;
        summary.textContent = "另存已存草稿的独立副本";
        save.textContent = "另存为独立草稿副本";
        timing.textContent = "这个副本保留触发条件；不会改变运行中的规则或电源计划。";
      }
      name.value = forEdit ? rule.name : rule.name.slice(0, 58).replace(/[\uD800-\uDBFF]$/, "") + " 副本";
      paths.value = rule.matches.filter(match => match.kind === "path").map(match => match.value).join("\n");
      filenames.value = rule.matches.filter(match => match.kind === "name").map(match => match.value).join("\n");
      namesLabel.hidden = !forEdit && !filenames.value;
      for (const [select, value] of [[target, rule.target], [fallback, rule.restore_plan]]) {
        select.replaceChildren(...options().map(([id, label]) => option(id, label)));
        select.value = value || "";
      }
      policy.value = rule.restore;
      if (application) application.value = rule.condition?.app_match || "running";
      if (supply) supply.value = rule.condition?.power || "any";
      cooldown.value = rule.cooldown;
      showFallback();
      revise(true);
      panel.open = true;
      name.focus();
    },
  };
}
