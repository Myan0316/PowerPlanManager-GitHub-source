// Read-only, local professional tool. Never polls or acquires write permission.
(() => {
  const byId = id => document.getElementById(id);
  const menu = byId("tools-menu");
  const openButton = byId("show-cpu-topology");
  const dialog = byId("cpu-topology-dialog");
  const title = byId("cpu-topology-title");
  const status = byId("cpu-topology-status");
  const result = byId("cpu-topology-result");
  const reload = byId("reload-cpu-topology");
  let request = 0;
  let loading = false;

  function node(tag, content) {
    const value = document.createElement(tag);
    value.textContent = content;
    return value;
  }

  function summary(snapshot) {
    const groups = snapshot.groups;
    const heading = node("p", `Windows 当前可见：${snapshot.physical_core_count} 个核心 · ${snapshot.logical_processor_count} 个逻辑处理器 · ${groups.length} 个处理器组`);
    const smt = node("p", snapshot.smt_active ? "SMT：存在多线程核心" : "SMT：未见多线程核心");
    const unknown = node("p", "CCD：未知 · P/E 核心类型：未知。此读取不能核实这些分类。");
    const note = node("p", groups.length > 1
      ? "不同处理器组可以有相同的组内编号，以「组号 + 组内编号」区分。核心序号仅供本次查看。"
      : "核心序号仅供本次查看。");
    note.className = "muted";
    const byGroup = new Map(groups.map(group => [group.group_id, []]));
    for (const core of snapshot.cores) {
      const processors = core.logical_processors;
      const groupId = processors[0].group_id;
      const numbers = processors.map(processor => processor.processor_number);
      byGroup.get(groupId).push(node("li", `核心 ${core.core_index}：逻辑处理器 ${numbers.join("、")}`));
    }
    const details = groups.map(group => {
      const panel = document.createElement("details");
      const list = document.createElement("ul");
      list.append(...byGroup.get(group.group_id));
      panel.append(node("summary", `处理器组 ${group.group_id} · ${group.logical_processor_count} 个逻辑处理器`), list);
      return panel;
    });
    result.replaceChildren(heading, smt, unknown, note, ...details);
    result.hidden = false;
  }

  function valid(snapshot) {
    const count = n => Number.isSafeInteger(n) && n >= 0;
    return snapshot?.schema_version === 1
      && snapshot.source === "windows.get_logical_processor_information_ex"
      && count(snapshot.physical_core_count) && count(snapshot.logical_processor_count)
      && typeof snapshot.smt_active === "boolean"
      && Array.isArray(snapshot.groups) && snapshot.groups.length > 0
      && snapshot.groups.every(group => count(group?.group_id) && count(group.logical_processor_count))
      && Array.isArray(snapshot.cores) && snapshot.cores.length === snapshot.physical_core_count
      && snapshot.cores.every(core => count(core?.core_index) && Array.isArray(core.logical_processors)
        && core.logical_processors.length > 0
        && core.logical_processors.every(processor => count(processor?.group_id)
          && processor.group_id === core.logical_processors[0].group_id
          && count(processor.processor_number) && processor.processor_number < 64));
  }

  const messages = new Map([
    ["unsupported_platform", "此功能需要 64 位 Windows 桌面版。"],
    ["unsupported_process_width", "当前程序不是 64 位，无法可靠读取处理器组。"],
    ["api_unavailable", "当前系统不提供所需的拓扑读取接口。"],
    ["invalid_topology", "Windows 返回的拓扑不完整或不一致，未显示结果。"],
  ]);
  const failed = "暂时无法读取 CPU 拓扑，请重新读取。";

  function clear() {
    result.hidden = true;
    result.replaceChildren();
  }

  function invalidate() {
    request++;
    loading = false;
    reload.removeAttribute("aria-disabled");
    clear();
    status.textContent = "";
  }

  async function read() {
    if (loading || !dialog.open || document.documentElement.dataset.mode !== "pro") return;
    clear();
    const bridge = window.pywebview?.api;
    if (typeof bridge?.get_cpu_topology !== "function") {
      status.textContent = "当前桌面连接不支持读取 CPU 拓扑。";
      return;
    }
    const thisRead = ++request;
    loading = true;
    reload.setAttribute("aria-disabled", "true");
    status.textContent = "正在读取 CPU 拓扑…";
    const present = () => thisRead === request && dialog.open && document.documentElement.dataset.mode === "pro";
    try {
      const snapshot = await bridge.get_cpu_topology();
      if (!present()) return;
      if (snapshot?.status === "available" && valid(snapshot)) {
        summary(snapshot);
        status.textContent = "已读取 CPU 拓扑。";
      } else {
        status.textContent = messages.get(snapshot?.reason) ?? failed;
      }
    } catch {
      if (present()) status.textContent = failed;
    } finally {
      if (thisRead === request) {
        loading = false;
        reload.removeAttribute("aria-disabled");
      }
    }
  }

  reload.addEventListener("click", read);
  openButton.addEventListener("click", () => {
    if (document.documentElement.dataset.mode !== "pro" || !menu.open || dialog.open) return;
    // A queued HTML close event may not have fired before a new open.
    invalidate();
    menu.close();
    dialog.showModal();
    title.focus();
    read();
  });
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    invalidate();
    if (document.documentElement.dataset.mode === "pro") byId("more-tools").focus();
  });
})();
