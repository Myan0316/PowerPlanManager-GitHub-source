// Read-only, local professional tool. Never polls or acquires write permission.
(() => {
  const byId = id => document.getElementById(id);
  const menu = byId("tools-menu");
  const openButton = byId("show-cpu-topology");
  const processButton = byId("process-cpu-topology");
  const dialog = byId("cpu-topology-dialog");
  const title = byId("cpu-topology-title");
  const status = byId("cpu-topology-status");
  const result = byId("cpu-topology-result");
  const reload = byId("reload-cpu-topology");
  const preview = byId("cpu-coordinate-preview");
  const check = byId("check-cpu-coordinates");
  const checkedStatus = byId("cpu-coordinate-status");
  let request = 0;
  let checkRequest = 0;
  let shown;
  let checking = false;
  let mustReload = false;
  const selected = new Map();
  let loading = false;
  let returnFocus;

  function resetCheck() {
    checkRequest++;
    checking = false;
    check.disabled = mustReload || !selected.size;
    checkedStatus.textContent = selected.size ? `已选择 ${selected.size} 个逻辑处理器，尚未核对。` : "";
  }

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
    const checker = typeof window.pywebview?.api?.preview_cpu_coordinates === "function";
    for (const core of snapshot.cores) {
      const processors = core.logical_processors;
      const groupId = processors[0].group_id;
      const numbers = processors.map(processor => processor.processor_number);
      const row = document.createElement("li");
      row.append(node("span", `核心 ${core.core_index}：逻辑处理器 ${numbers.join("、")}`));
      if (checker) for (const number of numbers) {
        const checkbox = document.createElement("input");
        checkbox.type = "checkbox";
        checkbox.setAttribute("aria-label", `组 ${groupId} · 逻辑处理器 ${number}`);
        const label = document.createElement("label");
        label.className = "cpu-coordinate-option";
        label.append(checkbox, node("span", `选择 ${number}`));
        checkbox.addEventListener("change", () => {
          if (shown !== snapshot || mustReload || !dialog.open) return;
          const key = `${groupId}:${number}`;
          if (checkbox.checked) selected.set(key, [groupId, number]);
          else selected.delete(key);
          resetCheck();
        });
        row.append(label);
      }
      byGroup.get(groupId).push(row);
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
    shown = snapshot;
    preview.hidden = !checker;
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
    shown = undefined;
    selected.clear();
    mustReload = false;
    resetCheck();
    preview.hidden = true;
    result.hidden = true;
    result.replaceChildren();
  }

  check.addEventListener("click", async () => {
    const bridge = window.pywebview?.api;
    if (!shown || checking || mustReload || !selected.size || !dialog.open ||
        document.documentElement.dataset.mode !== "pro" ||
        typeof bridge?.preview_cpu_coordinates !== "function") return;
    const id = ++checkRequest;
    const coordinates = [...selected.values()];
    checking = true;
    checkedStatus.textContent = "正在重新读取拓扑并核对…";
    const current = () => id === checkRequest && dialog.open && document.documentElement.dataset.mode === "pro";
    try {
      const outcome = await bridge.preview_cpu_coordinates(shown, coordinates);
      if (!current()) return;
      if (outcome?.status === "verified" && outcome.count === coordinates.length) {
        checkedStatus.textContent = `已核对 ${coordinates.length} 个当前可见的逻辑处理器。未分配给任何程序。`;
        return;
      }
    } catch {
      if (!current()) return;
    } finally {
      if (current()) checking = false;
    }
    mustReload = true;
    selected.clear();
    for (const box of result.querySelectorAll("input[type=checkbox]")) {
      box.checked = false;
      box.disabled = true;
    }
    check.disabled = true;
    checkedStatus.textContent = "无法核对选择，请重新读取拓扑并选择。";
  });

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
  function open(fromMenu) {
    if (document.documentElement.dataset.mode !== "pro" || window.desktopVisible === false || dialog.open) return;
    if (fromMenu ? !menu.open : document.querySelector("dialog[open]")) return;
    // A queued HTML close event may not have fired before a new open.
    invalidate();
    returnFocus = fromMenu ? byId("more-tools") : processButton;
    if (fromMenu) menu.close();
    dialog.showModal();
    title.focus();
    read();
  }
  openButton.addEventListener("click", () => open(true));
  processButton.addEventListener("click", () => open(false));
  dialog.addEventListener("close", () => {
    if (dialog.open) return;
    invalidate();
    if (document.documentElement.dataset.mode === "pro" && returnFocus?.getClientRects().length) returnFocus.focus();
  });
})();
