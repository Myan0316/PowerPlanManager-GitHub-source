// Presentation only. The existing process inspector owns selection, lifecycle
// and confirmation sequencing. The native round resolves and checks Set IDs.
window.createLocalCpuSetsEditor = function (after, manualButton, update, load, run) {
  const section = document.createElement("section");
  section.hidden = true;
  section.setAttribute("aria-labelledby", "app-cpu-sets-manual-title");
  const heading = document.createElement("h3"), help = document.createElement("p");
  heading.id = "app-cpu-sets-manual-title";
  heading.textContent = "设置进程默认 CPU Set（软调度）";
  help.textContent = "读取所选窗口可用的逻辑处理器，再勾选新的默认 CPU Set。不是独占核心或逐线程分配；硬亲和性不变。离开或超时不会自动恢复。";
  const choices = document.createElement("fieldset");
  choices.className = "fields";
  choices.hidden = true;
  const prepare = manualButton("prepare-app-cpu-sets-locally", "读取可选 CPU Set");
  const apply = manualButton("set-app-cpu-sets-locally", "应用所选默认 CPU Set");
  const restore = manualButton("restore-app-cpu-sets-locally", "恢复原默认 CPU Set");
  const status = document.createElement("p");
  status.id = "app-cpu-sets-manual-status";
  status.setAttribute("aria-live", "polite");
  section.append(heading, help, prepare, choices, apply, restore, status);
  after.after(section);
  let data, inputs = [], preset, bound = false;
  function preview(reply) {
    preset = undefined;
    bound = false;
    const nums = (value, min) => Array.isArray(value) && value.length >= min && value.length <= 64 &&
      value.every((n, i) => Number.isInteger(n) && n >= 0 && n < 64 && (!i || n > value[i - 1]));
    const available = reply?.available, selected = reply?.selected;
    data = reply?.status === "available" && typeof reply.snapshot === "string" &&
      /^[a-f0-9]{64}$/.test(reply.snapshot) && nums(available, 1) && nums(selected, 0) &&
      selected.every(n => available.includes(n)) ? reply : undefined;
    const legend = document.createElement("legend");
    legend.textContent = "组 0 · 可选逻辑处理器";
    inputs = (data?.available ?? []).map(n => {
      const box = document.createElement("input"), label = document.createElement("label");
      box.type = "checkbox";
      box.checked = data.selected.includes(n);
      box.value = String(n);
      label.append(box, " 逻辑处理器 " + n);
      return {box, label};
    });
    choices.replaceChildren(legend, ...inputs.map(item => item.label));
    choices.hidden = !data;
    return !!data;
  }
  function loadPreset(reply, selected, proof, exact) {
    if (!preview(reply) || !Array.isArray(selected) || selected.length === 0 ||
        selected.some((n,i) => !data.available.includes(n) || (i && n <= selected[i-1]))) {
      preview(null);
      return false;
    }
    for (const item of inputs) item.box.checked = selected.includes(Number(item.box.value));
    preset = proof;
    bound = exact === true;
    return true;
  }
  function pendingChoice() {
    if (!data) return null;
    const selected = inputs.filter(item => item.box.checked).map(item => Number(item.box.value));
    if (!selected.length || selected.length === data.selected.length && selected.every((n, i) => n === data.selected[i])) {
      return null;
    }
    return {signature:data.snapshot, original:[...data.selected], selected, ...(preset ? {preset} : {})};
  }
  function availability(available, blocked, adjustment) {
    section.hidden = !available;
    prepare.disabled = !available || blocked || !!adjustment;
    choices.disabled = prepare.disabled || bound;
    apply.disabled = !available || blocked || adjustment?.kind === "priority" ||
      adjustment?.kind === "affinity" || adjustment?.applied === true || !pendingChoice();
    restore.disabled = !available || blocked || adjustment?.kind !== "cpu_sets" || !adjustment?.applied;
  }
  prepare.addEventListener("click", load);
  apply.addEventListener("click", () => run(false, "cpu_sets"));
  restore.addEventListener("click", () => run(true, "cpu_sets"));
  choices.addEventListener("change", update);
  const feedback = new Map([
    ["cancelled", "已取消，没有执行这次调整。若要改选，请重新扫描。"],
    ["applied", "已读回确认所选默认 CPU Set，必要时可单独确认恢复。"],
    ["restored", "已读回确认恢复原默认 CPU Set。"],
    ["applied_session_closed", "已读回确认设置，但会话已结束，不会自动恢复。"],
    ["changed_or_unavailable", "进程、CPU Set、硬亲和性或拓扑已变化，未继续。"],
    ["confirmation_unavailable", "无法显示本机确认窗口，没有执行这次调整。"],
    ["read_only", "当前版本尚未开放默认 CPU Set 调整。"],
    ["expired", "扫描已过期，不会自动恢复，请重新读取进程状态。"],
    ["unavailable", "当前无法确认进程和 CPU Set 适合调整，未执行请求。"],
  ]);
  return {prepare, apply, restore, status, feedback, preview, loadPreset, pendingChoice, availability};
};
