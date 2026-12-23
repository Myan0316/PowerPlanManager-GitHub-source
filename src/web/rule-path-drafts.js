// Separate local draft: full paths never enter the live filename rule editor.
function appendRulePathDraft(parent, api, {button, work, renderDrafts, markDirty}) {
  const panel = element("details");
  panel.id = "rule-path-draft";
  const summary = element("summary", "按完整 EXE 路径建立草稿");
  panel.append(summary, element("p", "只在本机保存停用草稿。当前版本不能核对或启用完整路径匹配，不会把路径改成文件名匹配。"));
  const name = field(panel, "完整路径草稿名称", element("input"));
  name.maxLength = 64;
  const paths = field(panel, "完整 EXE 路径（每行一个）", element("textarea"));
  paths.rows = 3;
  paths.spellcheck = false;
  paths.autocomplete = "off";
  paths.placeholder = "C:\\Games\\game.exe";
  const filenames = field(panel, "原草稿保留的文件名匹配（每行一个）", element("textarea"));
  filenames.rows = 2;
  filenames.spellcheck = false;
  const namesLabel = filenames.parentElement;
  const grid = element("div", "", "fields");
  const options = () => [["", "请选择计划"], ...planOptions()];
  const target = selector(grid, "路径草稿目标计划", options(), "");
  const policy = selector(grid, "路径草稿退出后", [["previous", "恢复上一个计划"], ["plan", "切换至指定计划"]]);
  const fallback = selector(grid, "路径草稿恢复计划", options(), "");
  const cooldown = field(grid, "路径草稿冷却秒数", element("input"));
  Object.assign(cooldown, {type: "number", min: 3, max: 120, required: true, value: 8});
  const interval = selector(grid, "独立草稿共用检查间隔（秒）", [3, 4, 5].map(n => [n, n]), "4");
  panel.append(grid);
  let changed = false, sharedInterval = null, epoch = 0;
  const invalidate = () => { ++epoch; };
  document.addEventListener("visibilitychange", invalidate);
  window.addEventListener("ppm-desktop-visibility", invalidate);
  const lifecycle = new MutationObserver(invalidate);
  for (const details of [parent, panel]) lifecycle.observe(details, {attributes:true, attributeFilter:["open"]});
  const revise = value => { changed = value; markDirty(value); };
  const showFallback = () => { fallback.parentElement.hidden = policy.value !== "plan"; };
  function reset() {
    name.value = paths.value = filenames.value = target.value = fallback.value = "";
    namesLabel.hidden = true;
    policy.value = "previous";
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
  const save = button("另存为完整路径草稿", () => work(async () => {
    const full = lines(paths), names = lines(filenames);
    if (!name.value.trim()) return "请填写完整路径草稿名称。";
    if (!full.length || full.length + names.length > 64 || full.some(value =>
      value.length > 520 || !/^[a-z]:\\[^<>:"/|?*\x00-\x1f]+\.exe$/i.test(value) ||
      value.slice(3).split("\\").some(segment => !segment || /[ .]$/.test(segment)))) {
      return "请填写本机 EXE 完整路径，每行一个；匹配项合计不超过 64 个。";
    }
    if (!target.value || policy.value === "plan" && !fallback.value) return "请选择目标及必要的恢复计划。";
    if (!cooldown.checkValidity()) return "请填写 3～120 之间的整数秒。";
    if (!visible()) return "请在可见的本机窗口手动另存。";
    const sentAt = epoch;
    let book;
    try {
      book = await api.save_auto_rule_path_draft(name.value, {
        Paths: full, FileNames: names, TargetPlan: target.value,
        Restore: policy.value, RestorePlan: policy.value === "plan" ? fallback.value : null,
        CooldownSeconds: Number(cooldown.value), IntervalSeconds: Number(interval.value),
      });
    } catch {
      // Do not surface raw exceptions which can carry client or system paths.
      return "未收到可核对的另存结果。请先查看已存草稿，再核对名称、匹配项和共用间隔。";
    }
    if (sentAt !== epoch || !visible() || book?.status !== "saved" || book.activation_available !== false ||
        !Array.isArray(book.rules)) {
      return "未收到可核对的另存结果。请先查看已存草稿，不要直接重试。";
    }
    renderDrafts(book);
    reset();
    panel.open = false;
    requestAnimationFrame(() => { if (summary.isConnected) summary.focus(); });
    return "已另存为停用的完整路径草稿，运行中的规则未改变。";
  }));
  panel.append(element("div", "", "actions"));
  panel.lastElementChild.append(save, button("放弃本次路径草稿", () => {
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
      if (book.rules.length && [3, 4, 5].includes(book.interval_seconds)) {
        sharedInterval = book.interval_seconds;
        interval.value = String(sharedInterval);
        interval.disabled = true;
      } else if (!book.rules.length) {
        sharedInterval = null;
        interval.disabled = false;
      }
    },
    load(rule, book) {
      if (changed && !confirm("放弃未另存的完整路径草稿，载入这份副本？")) return;
      this.observeBook(book);
      reset();
      name.value = rule.name.slice(0, 58).replace(/[\uD800-\uDBFF]$/, "") + " 副本";
      paths.value = rule.matches.filter(match => match.kind === "path").map(match => match.value).join("\n");
      filenames.value = rule.matches.filter(match => match.kind === "name").map(match => match.value).join("\n");
      namesLabel.hidden = !filenames.value;
      for (const [select, value] of [[target, rule.target], [fallback, rule.restore_plan]]) {
        select.replaceChildren(...options().map(([id, label]) => option(id, label)));
        select.value = value || "";
      }
      policy.value = rule.restore;
      cooldown.value = rule.cooldown;
      showFallback();
      revise(true);
      panel.open = true;
      name.focus();
    },
  };
}
