/* Process Core Allocation workbench: GamePP-style grouping, sliding indicator, animated checkboxes, Intel/AMD aware CPU map. */
(() => {
  const root = document.getElementById("process-allocator-root");
  if (!root) return;

  const bridge = () => window.pywebview?.api;
  const COLORS = ["#e11d48", "#f59e0b", "#10b981", "#3b82f6", "#8b5cf6", "#ec4899", "#14b8a6", "#f97316"];
  const PRIOS = [
    ["low", "低"],
    ["below", "低于正常"],
    ["normal", "正常"],
    ["above", "高于正常"],
    ["high", "高"],
  ];
  const MODE_HINT = {
    affinity: "限制进程可使用的逻辑处理器；不表示独占核心。",
    cpuset: "设置进程默认 CPU 集合（CPU Sets）；不代表线程只在该集合中运行。",
  };

  let arch = null;
  let allProcs = [];
  let procAssignments = {}; // exeNameLower -> groupId
  let groups = [];
  let coreUtil = {}; // lpIndex -> pct
  let pollTimer = null;
  let pollGeneration = 0;
  let painting = null;
  let paintOn = true;
  let isDragging = false;
  let writeCapabilities = null;
  let draftRevision = 0;
  let pendingSaves = 0;
  let saveQueue = Promise.resolve();

  const state = {
    group: "all",
    q: "",
    showSys: false,
    filter: "all",
    sel: new Set(),
    sort: {k: "cpu", dir: -1},
    optimizing: true, // Keep the legacy file field; it does not authorize runtime changes.
    dirty: false,
    statusText: "",
  };

  // Group and processor number together identify a logical processor. Only
  // the backend's explicitly supported group-0 scope can become numeric drafts.
  const coordKey = p => `${p.group_id}:${p.processor_number}`;
  const validCoordinate = p => Number.isInteger(p?.group_id) && p.group_id >= 0
    && Number.isInteger(p?.processor_number) && p.processor_number >= 0 && p.processor_number < 64;
  const processors = c => c.logical_processors;
  function validatedTopology(value) {
    if (value?.schema_version !== 2 || value.status !== "available" ||
        typeof value.snapshot_id !== "string" || !value.snapshot_id ||
        !Array.isArray(value.sections) || !value.sections.length ||
        !Array.isArray(value.processor_groups)) return null;
    const lp = new Set(), cores = new Set(), sectionIds = new Set(), groups = new Set();
    for (const sec of value.sections) {
      if (!sec.id || sectionIds.has(sec.id) || !sec.cores?.length ||
          !Array.isArray(sec.logical_processors) || sec.logical_processors.some(p => !validCoordinate(p))) return null;
      sectionIds.add(sec.id);
      const declared = new Set(sec.logical_processors.map(coordKey));
      if (declared.size !== sec.logical_processors.length) return null;
      for (const core of sec.cores) {
        if (!Number.isInteger(core.core_index) || core.core_index < 0 || cores.has(core.core_index) ||
            !Array.isArray(processors(core)) || !processors(core).length) return null;
        cores.add(core.core_index);
        const siblings = new Set();
        for (const p of processors(core)) {
          if (!validCoordinate(p)) return null;
          const key = coordKey(p);
          if (lp.has(key) || !declared.delete(key)) return null;
          lp.add(key); groups.add(p.group_id); siblings.add(p.group_id);
        }
        if (siblings.size !== 1) return null;
      }
      if (declared.size) return null;
    }
    if (lp.size !== value.logical_count || cores.size !== value.physical_count ||
        groups.size !== value.processor_groups.length || value.processor_groups.some(g => !groups.has(g))) return null;
    return value;
  }
  function selectionAvailable() {
    return arch?.selection_scope === "group0" && arch.processor_groups.length === 1 &&
      arch.processor_groups[0] === 0;
  }
  function sectionProcessors(sec) {
    return selectionAvailable() ? sec.cores.flatMap(c => processors(c).map(p => p.processor_number)) : [];
  }
  function allLogicalNumbers() {
    return (arch?.sections || []).flatMap(sectionProcessors).sort((a,b) => a-b);
  }
  function coreReading(lp) {
    const nums = allLogicalNumbers();
    return nums.length && nums.length === coreUtil.length && nums.every((n,i) => n === i)
      ? coreUtil[lp] : null;
  }
  function toneOfProcessor(lp) {
    return arch?.sections.find(sec => sectionProcessors(sec).includes(lp))?.tone || "pcore";
  }
  function firstThreadPerCore(sections = arch?.sections || []) {
    return selectionAvailable() ? sections.flatMap(sec => sec.cores.map(c =>
      Math.min(...processors(c).map(p => p.processor_number)))) : [];
  }
  function confirmedPartition(sec) {
    return sec.status === "confirmed" && ["ccd", "ccx"].includes(sec.partition_kind) &&
      arch.classification_status === "confirmed" &&
      arch.relationships?.[sec.partition_kind]?.status === "confirmed" &&
      arch.relationships[sec.partition_kind].sections?.some(part =>
        part.id === sec.id && part.status === "confirmed" &&
        Array.isArray(part.logical_processors) && part.logical_processors.every(validCoordinate) &&
        new Set(part.logical_processors.map(coordKey)).size === sec.logical_processors.length &&
        sec.logical_processors.every(p => part.logical_processors.some(q => coordKey(q) === coordKey(p))));
  }
  function currentCoreDraft(g) {
    return selectionAvailable() && g.topology_snapshot_id === arch.snapshot_id &&
      [...g.cores].every(n => allLogicalNumbers().includes(n));
  }
  function newGroup(id, name, mode = "cpuset", prio = "normal") {
    return {id, name, cores: new Set(), mode, prio,
      topology_snapshot_id: selectionAvailable() ? arch.snapshot_id : null};
  }
  function defaultGroupsForArch() {
    return [
      newGroup("game", "3A 游戏", "affinity", "high"),
      newGroup("stream", "直播推流", "cpuset", "above"),
      newGroup("work", "生产力"),
      newGroup("daily", "日常应用"),
      newGroup("chat", "聊天软件", "cpuset", "below"),
      newGroup("sys", "Windows 系统"),
    ];
  }
  function validCoreControl(group, snapshot, generation, node) {
    return selectionAvailable() && arch.snapshot_id === snapshot && generation === pollGeneration
      && state.group === group.id && groupOf(group.id) === group && node.isConnected;
  }
  function selectDraft(g, values, snapshot, generation, node) {
    if (!validCoreControl(g, snapshot, generation, node) ||
        !values.every(n => allLogicalNumbers().includes(n))) return;
    g.cores = new Set(values);
    g.topology_snapshot_id = arch.snapshot_id;
    markDraftChanged();
    renderSide();
    renderDetail();
  }

  function groupOf(id) {
    return groups.find(g => g.id === id);
  }

  function groupSummary(g) {
    if (!g.cores.size) return "尚未选择核心";
    if (!currentCoreDraft(g)) return `保存 ${g.cores.size} 项 · 需要重新确认核心`;
    const parts = [];
    for (const sec of arch.sections) {
      const secProcs = sectionProcessors(sec);
      const count = secProcs.filter(p => g.cores.has(p)).length;
      if (count > 0) parts.push(`${sec.short_label}×${count}`);
    }
    const modeLabel = g.mode === "affinity" ? "硬绑定" : "软偏好";
    return (parts.join(" + ") || "未选核心") + " · " + modeLabel;
  }

  function fmtMem(mb) {
    if (!Number.isFinite(mb) || mb < 0) return "—";
    return mb >= 1024 ? (mb / 1024).toFixed(1) + " GB" : Math.round(mb) + " MB";
  }

  function colorForName(name) {
    let h = 0;
    for (let i = 0; i < name.length; i++) h = (h * 31 + name.charCodeAt(i)) | 0;
    return COLORS[Math.abs(h) % COLORS.length];
  }

  /* ---------- Segmented control helper ---------- */
  function syncSeg(seg) {
    const btn = seg.querySelector('button[aria-pressed="true"]');
    const thumb = seg.querySelector(".pa-thumb");
    if (!btn || !thumb || !btn.offsetWidth) return;
    thumb.style.width = btn.offsetWidth + "px";
    thumb.style.transform = `translateX(${btn.offsetLeft - 2}px)`;
  }

  function initSeg(seg, onChange) {
    if (!seg.querySelector(".pa-thumb")) {
      const t = document.createElement("span");
      t.className = "pa-thumb";
      t.setAttribute("aria-hidden", "true");
      seg.prepend(t);
    }
    seg.addEventListener("click", e => {
      const b = e.target.closest("button");
      if (!b || !seg.contains(b) || b.getAttribute("aria-pressed") === "true") return;
      for (const x of seg.querySelectorAll("button")) {
        x.setAttribute("aria-pressed", String(x === b));
      }
      syncSeg(seg);
      onChange?.(b.dataset.v);
    });
    requestAnimationFrame(() => syncSeg(seg));
  }

  /* ---------- Shell markup ---------- */
  root.innerHTML = `
    <div class="pa-shell">
      <aside class="pa-side" aria-label="进程分组">
        <div class="pa-row">
          <span class="pa-label">分组</span>
          <span class="pa-spacer"></span>
          <button type="button" class="pa-btn ghost sm" id="pa-new-group">＋ 新建</button>
        </div>
        <div class="pa-grp-list" id="pa-grp-list">
          <div class="pa-grp-indicator" id="pa-grp-indicator" aria-hidden="true"></div>
        </div>
        <div class="pa-side-foot">
          <div class="pa-master">
            <div style="flex:1;min-width:0">
              <b>核心优化暂不可用</b>
              <small>可查看进程、预览和保存分组方案</small>
            </div>
          </div>
          <div class="pa-row">
            <button type="button" class="pa-btn ghost sm" id="pa-import">导入方案</button>
            <button type="button" class="pa-btn ghost sm" id="pa-export">导出方案</button>
          </div>
        </div>
      </aside>

      <div class="pa-main">
        <div class="pa-toolbar">
          <input class="pa-input" id="pa-q" type="search" placeholder="搜索进程名…" aria-label="搜索进程">
          <div class="pa-seg" id="pa-seg-filter">
            <button type="button" data-v="all" aria-pressed="true">全部</button>
            <button type="button" data-v="none" aria-pressed="false">未分组</button>
            <button type="button" data-v="grouped" aria-pressed="false">已分组</button>
          </div>
          <label class="pa-tip">
            <button type="button" class="pa-sw" role="switch" aria-checked="false" id="pa-sys-sw" aria-label="显示系统进程"></button>
            系统进程
          </label>
        </div>
        <div class="pa-tbl-wrap">
          <table class="pa-tbl">
            <thead><tr>
              <th class="ck"><input type="checkbox" class="ppm-check" id="pa-ck-all" aria-label="全选"></th>
              <th data-k="name">进程</th>
              <th data-k="group">分组</th>
              <th class="num" data-k="threads">线程</th>
              <th class="num" data-k="cpu">CPU ↓</th>
              <th class="num" data-k="memory_mb">内存</th>
            </tr></thead>
            <tbody id="pa-tbody"></tbody>
          </table>
          <div class="pa-empty" id="pa-empty" hidden>没有匹配的进程。可清空搜索或打开“系统进程”。</div>
        </div>
        <div class="pa-bulk" id="pa-bulk" role="region" aria-label="批量操作">
          <span>已选 <b id="pa-bulk-n">0</b> 个</span>
          <select class="pa-select" id="pa-bulk-move" aria-label="移动到分组"></select>
          <button type="button" class="pa-btn ghost sm" id="pa-bulk-clear">取消选择</button>
        </div>
      </div>

      <aside class="pa-detail" id="pa-detail" aria-label="核心分配详情"></aside>
    </div>
  `;

  const $id = id => document.getElementById(id);

  /* ---------- Sliding group indicator ---------- */
  function syncGroupIndicator() {
    const list = $id("pa-grp-list");
    const ind = $id("pa-grp-indicator");
    if (!list || !ind) return;
    const activeBtn = list.querySelector('.pa-grp[aria-current="true"]');
    if (!activeBtn || !activeBtn.offsetHeight) {
      ind.classList.remove("ready");
      return;
    }
    ind.style.transform = `translateY(${activeBtn.offsetTop}px)`;
    ind.style.height = activeBtn.offsetHeight + "px";
    ind.classList.add("ready");
  }

  function renderSide() {
    const list = $id("pa-grp-list");
    for (const old of [...list.querySelectorAll(".pa-grp")]) old.remove();

    const allNums = allLogicalNumbers();
    const visibleTotal = allProcs.filter(p => state.showSys || !p.system).length;
    list.append(buildGroupButton({id: "all", name: "所有进程"}, visibleTotal, allNums));

    for (const g of groups) {
      const count = allProcs.filter(p => procAssignments[p.name.toLowerCase()] === g.id).length;
      list.append(buildGroupButton(g, count, allNums));
    }

    requestAnimationFrame(syncGroupIndicator);
  }

  function buildGroupButton(g, count, allNums) {
    const btn = document.createElement("button");
    btn.type = "button";
    btn.className = "pa-grp";
    btn.dataset.id = g.id;
    btn.setAttribute("aria-current", String(state.group === g.id));

    const top = document.createElement("span");
    top.className = "pa-grp-top";
    const nameEl = document.createElement("b");
    nameEl.textContent = g.name;
    const cntEl = document.createElement("span");
    cntEl.className = "pa-cnt";
    cntEl.textContent = String(count);
    top.append(nameEl, cntEl);
    btn.append(top);

    if (g.cores) {
      const mini = document.createElement("span");
      mini.className = "pa-coremini";
      mini.setAttribute("aria-hidden", "true");
      const sampleNums = allNums.length > 16
        ? Array.from({length: 16}, (_, i) => allNums[Math.floor(i * allNums.length / 16)])
        : allNums;
      mini.style.gridTemplateColumns = `repeat(${Math.max(1, sampleNums.length)}, 1fr)`;
      for (const lp of sampleNums) {
        const dot = document.createElement("i");
        dot.classList.add(toneOfProcessor(lp));
        if (currentCoreDraft(g) && g.cores.has(lp)) dot.classList.add("on");
        mini.append(dot);
      }
      const sub = document.createElement("span");
      sub.className = "pa-grp-sub";
      sub.textContent = groupSummary(g);
      btn.append(mini, sub);

      btn.addEventListener("dragover", e => {
        e.preventDefault();
        btn.classList.add("drop");
      });
      btn.addEventListener("dragleave", () => btn.classList.remove("drop"));
      btn.addEventListener("drop", e => {
        e.preventDefault();
        btn.classList.remove("drop");
        try {
          const names = JSON.parse(e.dataTransfer.getData("text/plain") || "[]");
          assignToGroup(names, g.id);
        } catch {}
      });
    }

    btn.onclick = () => {
      state.group = g.id;
      state.sel.clear();
      renderSide();
      renderTable();
      renderDetail();
    };
    return btn;
  }

  function assignToGroup(exeNames, groupId) {
    if (!exeNames.length) return;
    for (const exe of exeNames) {
      procAssignments[exe.toLowerCase()] = groupId;
    }
    state.sel.clear();
    markDraftChanged();
    saveDraft();
    renderSide();
    renderTable();
    renderDetail();
  }

  function visibleRows() {
    let rows = allProcs.filter(p => state.showSys || !p.system);
    if (state.group !== "all") {
      rows = rows.filter(p => procAssignments[p.name.toLowerCase()] === state.group);
    }
    if (state.filter === "none") {
      rows = rows.filter(p => !procAssignments[p.name.toLowerCase()]);
    } else if (state.filter === "grouped") {
      rows = rows.filter(p => !!procAssignments[p.name.toLowerCase()]);
    }
    if (state.q) {
      rows = rows.filter(p => p.name.toLowerCase().includes(state.q));
    }
    const k = state.sort.k;
    const keyOf = p => {
      if (k === "group") return groupOf(procAssignments[p.name.toLowerCase()])?.name || "\uffff";
      if (k === "name") return p.name.toLowerCase();
      return p[k] ?? 0;
    };
    return rows.sort((a, b) => {
      const ka = keyOf(a), kb = keyOf(b);
      return (ka > kb ? 1 : ka < kb ? -1 : 0) * state.sort.dir;
    });
  }

  function renderTable() {
    const tbody = $id("pa-tbody");
    const rows = visibleRows();
    tbody.replaceChildren();

    for (const p of rows) {
      const tr = document.createElement("tr");
      const key = p.name.toLowerCase();
      tr.draggable = true;
      tr.classList.toggle("sel", state.sel.has(key));
      const g = groupOf(procAssignments[key]);

      const tdCk = document.createElement("td");
      tdCk.className = "ck";
      const ck = document.createElement("input");
      ck.type = "checkbox";
      ck.className = "ppm-check";
      ck.checked = state.sel.has(key);
      ck.setAttribute("aria-label", "选择 " + p.name);
      tdCk.append(ck);

      const tdName = document.createElement("td");
      const pname = document.createElement("span");
      pname.className = "pa-pname";
      const icon = document.createElement("span");
      icon.className = "pa-picon";
      icon.style.background = colorForName(p.name);
      icon.textContent = p.name[0]?.toUpperCase() || "?";
      const labelWrap = document.createElement("span");
      const bold = document.createElement("b");
      bold.textContent = p.name;
      const pidSmall = document.createElement("small");
      pidSmall.textContent = "PID " + p.pid;
      labelWrap.append(bold, pidSmall);
      pname.append(icon, labelWrap);
      tdName.append(pname);

      const tdGrp = document.createElement("td");
      if (g) {
        const pill = document.createElement("span");
        pill.className = "pa-pill";
        const dot = document.createElement("span");
        dot.className = "dot";
        const gname = document.createElement("span");
        gname.textContent = g.name;
        pill.append(dot, gname);
        tdGrp.append(pill);
      } else {
        const muted = document.createElement("span");
        muted.className = "muted";
        muted.textContent = "未分组";
        tdGrp.append(muted);
      }

      const tdTh = document.createElement("td");
      tdTh.className = "num";
      tdTh.textContent = Number.isFinite(p.threads) ? String(p.threads) : "—";

      const tdCpu = document.createElement("td");
      tdCpu.className = "num";
      const bar = document.createElement("span");
      bar.className = "pa-cbar";
      const fill = document.createElement("i");
      fill.style.width = Number.isFinite(p.cpu) ? Math.min(100, Math.max(0, p.cpu)) + "%" : "0%";
      bar.append(fill);
      const val = document.createElement("span");
      val.textContent = Number.isFinite(p.cpu) ? p.cpu.toFixed(1) + "%" : "—";
      tdCpu.append(bar, val);

      const tdMem = document.createElement("td");
      tdMem.className = "num";
      tdMem.textContent = fmtMem(p.memory_mb);

      tr.append(tdCk, tdName, tdGrp, tdTh, tdCpu, tdMem);

      ck.onchange = () => {
        if (ck.checked) state.sel.add(key);
        else state.sel.delete(key);
        tr.classList.toggle("sel", ck.checked);
        syncHeadCheck(rows);
        renderBulk();
      };
      tr.addEventListener("click", e => {
        if (e.target === ck) return;
        ck.checked = !ck.checked;
        ck.onchange();
      });
      tr.addEventListener("dragstart", e => {
        isDragging = true;
        const names = state.sel.has(key) ? [...state.sel] : [key];
        e.dataTransfer.setData("text/plain", JSON.stringify(names));
        e.dataTransfer.effectAllowed = "move";
      });
      tr.addEventListener("dragend", () => { isDragging = false; });

      tr.dataset.pid = String(p.pid);
      tr.dataset.name = p.name;
      tbody.append(tr);
    }

    $id("pa-empty").hidden = rows.length > 0;
    syncHeadCheck(rows);
    renderBulk();
    for (const th of root.querySelectorAll("thead th[data-k]")) {
      const base = th.textContent.replace(/ [↑↓]$/, "");
      th.textContent = base + (th.dataset.k === state.sort.k ? (state.sort.dir < 0 ? " ↓" : " ↑") : "");
    }
  }

  function syncHeadCheck(rows) {
    const allCk = $id("pa-ck-all");
    const uniqueKeys = [...new Set(rows.map(p => p.name.toLowerCase()))];
    const selected = uniqueKeys.filter(k => state.sel.has(k)).length;
    allCk.checked = uniqueKeys.length > 0 && selected === uniqueKeys.length;
    allCk.indeterminate = selected > 0 && selected < uniqueKeys.length;
  }

  function renderBulk() {
    $id("pa-bulk").classList.toggle("show", state.sel.size > 0);
    $id("pa-bulk-n").textContent = String(state.sel.size);
  }

  function fillBulkMove() {
    const sel = $id("pa-bulk-move");
    sel.replaceChildren(new Option("移动到分组…", ""));
    for (const g of groups) sel.append(new Option(g.name, g.id));
  }

  /* ---------- Right panel: Intel / AMD aware CPU core map ---------- */
  function buildVendorBar() {
    const bar = document.createElement("div");
    bar.className = "pa-vendor-bar";
    const vendor = arch?.vendor || "unknown";
    const badge = document.createElement("span");
    badge.className = "pa-vendor-badge " + (vendor === "amd" ? "amd" : "intel");
    badge.textContent = vendor === "amd" ? "AMD" : vendor === "intel" ? "Intel" : "CPU";
    bar.append(badge);

    if (arch?.is_x3d) {
      const x3d = document.createElement("span");
      x3d.className = "pa-vendor-badge x3d";
      x3d.textContent = "型号资料：3D V-Cache";
      bar.append(x3d);
    }
    const layoutLabels = {efficiency_classes:"效率类别", amd_ccx:"CCX 分区", amd_multi_ccd:"CCD 分区", l3_domains:"L3 缓存组"};
    if (layoutLabels[arch?.layout_kind]) {
      const layout = document.createElement("span");
      layout.className = "pa-vendor-badge " + (vendor === "amd" ? "amd" : "intel");
      layout.textContent = layoutLabels[arch.layout_kind];
      bar.append(layout);
    }

    const brand = document.createElement("span");
    brand.className = "pa-vendor-brand";
    brand.textContent = arch?.brand || `${arch?.physical_count || 0} 核 ${arch?.logical_count || 0} 线程`;
    brand.title = brand.textContent;
    bar.append(brand);
    return bar;
  }

  function showCoreReading(node, coord, pct) {
    const known = Number.isFinite(pct);
    node.dataset.utilization = known ? "available" : "unknown";
    node.style.setProperty("--u", known ? Math.max(0, Math.min(100, Math.round(pct))) + "%" : "0%");
    node.querySelector(".pa-chip-unknown").hidden = known;
    node.title = `处理器组 ${coord.group_id} · 逻辑处理器 ${coord.processor_number}`
      + (known ? " · 占用 " + pct.toFixed(0) + "%" : " · 占用未读取");
    if (node.tagName === "BUTTON") node.setAttribute("aria-label", node.title);
  }
  function buildChip(coord, tone, group, editable) {
    const lp = coord.processor_number;
    const node = document.createElement(editable ? "button" : "div");
    node.className = "pa-chip " + tone;
    node.dataset.lp = String(lp);
    node.dataset.processorGroup = String(coord.group_id);
    const u = document.createElement("i");
    u.className = "u";
    const span = document.createElement("span");
    span.textContent = selectionAvailable() ? String(lp) : `G${coord.group_id}·${lp}`;
    const unknown = document.createElement("small");
    unknown.className = "pa-chip-unknown";
    unknown.textContent = "—";
    unknown.setAttribute("aria-hidden", "true");
    node.append(u, span, unknown);
    showCoreReading(node, coord, coreReading(lp));
    const checked = group && currentCoreDraft(group) && group.cores.has(lp);
    if (checked) node.classList.add("on");

    if (editable) {
      const snapshot = arch.snapshot_id, generation = pollGeneration;
      const guard = () => validCoreControl(group, snapshot, generation, node);
      node.type = "button";
      node.setAttribute("aria-pressed", String(group.cores.has(lp)));
      node.addEventListener("pointerdown", e => {
        if (e.button !== 0 || !guard()) return;
        e.preventDefault();
        paintOn = !group.cores.has(lp);
        painting = group;
        applyPaint(node, lp);
      });
      node.addEventListener("pointerenter", () => {
        if (painting === group && guard()) applyPaint(node, lp);
      });
      node.addEventListener("click", e => {
        if (e.detail === 0 && guard()) {
          paintOn = !group.cores.has(lp);
          painting = group;
          applyPaint(node, lp);
          painting = null;
        }
      });
    }
    return node;
  }

  function applyPaint(node, lp) {
    const g = painting;
    if (!g || !currentCoreDraft(g) || !allLogicalNumbers().includes(lp)) return;
    if (paintOn) g.cores.add(lp);
    else g.cores.delete(lp);
    node.classList.toggle("on", paintOn);
    node.setAttribute("aria-pressed", String(paintOn));
    markDraftChanged();
    renderSide();
    updateDetailMeta();
  }

  window.addEventListener("pointerup", () => { painting = null; });

  function buildCoreMap(group, editable) {
    const wrap = document.createElement("div");
    wrap.className = "pa-cores";
    if (!arch?.sections?.length) {
      const empty = document.createElement("p");
      empty.className = "pa-hint";
      empty.textContent = "未能读取本机 CPU 拓扑信息。";
      wrap.append(empty);
      return wrap;
    }

    const evidence = document.createElement("details");
    evidence.className = "pa-topology-evidence";
    const summary = document.createElement("summary");
    summary.textContent = "查看识别依据";
    const status = {confirmed:"已确认分区", partial:"部分确认", conflict:"拓扑信息冲突",
      unknown_model:"型号待补充", unavailable:"无法读取"};
    const basis = document.createElement("p");
    basis.className = "pa-hint";
    basis.textContent = (status[arch.classification_status] || "识别状态未知")
      + " · 本机：Windows 物理核心、同胞线程及其处理器组"
      + (arch.catalog_version ? " · 内置库 " + arch.catalog_version : "");
    evidence.append(summary, basis);
    const model = arch.model_specification || {};
    const spec = document.createElement("p");
    spec.className = "pa-hint";
    spec.textContent = model.status === "matched_specification"
      ? `型号规格：${model.sku} · ${model.physical_core_count} 核 ${model.logical_processor_count} 线程（非实测）`
      : model.status === "outside_scope" ? "此处理器暂未收录"
      : "型号资料暂不可用；仅展示本机可核对的信息。";
    evidence.append(spec);
    if (arch.layout_kind === "efficiency_classes") {
      const note = document.createElement("p");
      note.className = "pa-hint";
      note.textContent = "效率类别来自 Windows，不能证明 P/E 或 LP-E 核归属。";
      evidence.append(note);
    }
    wrap.append(evidence);
    if (!arch.sections.some(sec => sec.cores.some(c => processors(c).length > 1))) {
      const notice = document.createElement("p");
      notice.className = "pa-hint";
      notice.textContent = "每个物理核心当前仅有 1 个逻辑处理器。";
      wrap.append(notice);
    }
    if (!selectionAvailable()) {
      const notice = document.createElement("p");
      notice.className = "pa-hint";
      notice.textContent = arch.selection_reason === "unsupported_processor_group_scope"
        || arch.processor_groups.some(g => g !== 0)
        ? "当前拓扑包含其他处理器组，仅可查看。不会截断或映射到组 0。"
        : "CPU 集合映射与拓扑无法核对，请重新读取。当前仅可查看。";
      wrap.append(notice);
    }

    for (let idx = 0; idx < arch.sections.length; idx++) {
      const sec = arch.sections[idx];
      const hdr = document.createElement("div");
      hdr.className = "pa-core-h";
      const left = document.createElement("span");
      const lg = document.createElement("i");
      lg.className = "pa-lg " + (sec.tone || "pcore");
      left.append(lg, sec.label);
      hdr.append(left);
      if (idx === 0) {
        const right = document.createElement("span");
        right.textContent = "1格=1线程";
        hdr.append(right);
      }
      wrap.append(hdr);

      const hasSmt = sec.cores.some(c => processors(c).length > 1);
      const grid = document.createElement("div");
      grid.className = hasSmt ? "pa-grid-smt" : "pa-grid-single";

      for (const c of sec.cores) {
        if (hasSmt && processors(c).length > 1) {
          const pair = document.createElement("div");
          pair.className = "pa-pcore-pair";
          pair.title = `物理核 ${c.core_index}（同胞线程 ${processors(c).map(coordKey).join(" / ")}）`;
          for (const lp of processors(c)) pair.append(buildChip(lp, sec.tone || "pcore", group, editable));
          grid.append(pair);
        } else {
          for (const lp of processors(c)) grid.append(buildChip(lp, sec.tone || "pcore", group, editable));
        }
      }
      wrap.append(grid);
    }
    return wrap;
  }

  function renderDetail() {
    const detail = $id("pa-detail");
    detail.replaceChildren();

    if (state.group === "all") {
      const head = document.createElement("div");
      const h2 = document.createElement("h2");
      h2.textContent = "CPU 总览";
      const sub = document.createElement("p");
      sub.className = "pa-sub";
      sub.textContent = arch?.status === "available"
        ? `${arch.physical_count} 物理核 · ${arch.logical_count} 逻辑处理器`
        : "处理器拓扑不可用";
      head.append(h2, sub);
      detail.append(head);
      if (arch?.sections?.length) detail.append(buildVendorBar(), buildCoreMap(null, false));
      const hint = document.createElement("p");
      hint.className = "pa-hint";
      hint.textContent = "分组草稿暂按文件名关联，同名进程可能同时出现；不会改变系统设置。";
      detail.append(hint, buildDraftFooter(null));
      updateDetailMeta();
      return;
    }

    const g = groupOf(state.group);
    if (!g) return;

    const head = document.createElement("div");
    const h2 = document.createElement("h2");
    h2.textContent = g.name;
    const meta = document.createElement("p");
    meta.className = "pa-sub";
    meta.id = "pa-detail-meta";
    head.append(h2, meta);

    const quick = document.createElement("div");
    quick.className = "pa-quick";
    const quickDefs = [];
    if (selectionAvailable()) {
      quickDefs.push(["全部", allLogicalNumbers()]);
      if (arch.sections.length > 1) {
        for (const sec of arch.sections) {
          if (sec.status !== "confirmed" || arch.classification_status === "conflict") continue;
          quickDefs.push(["仅 " + sec.short_label, sectionProcessors(sec)]);
          if (confirmedPartition(sec) && sec.cores.some(c => processors(c).length > 1)) {
            quickDefs.push([sec.short_label + " · 每核 1 线程", firstThreadPerCore([sec])]);
          }
        }
      }
      if (arch.sections.some(sec => sec.cores.some(c => processors(c).length > 1))) {
        quickDefs.push(["每核 1 线程", firstThreadPerCore()]);
      }
      quickDefs.push([currentCoreDraft(g) ? "清空" : "重新选择核心", []]);
    }
    for (const [label, set] of quickDefs) {
      const b = document.createElement("button");
      b.type = "button";
      b.className = "pa-btn sm";
      b.textContent = label;
      b.dataset.coreSelection = JSON.stringify(set);
      b.setAttribute("aria-pressed", String(currentCoreDraft(g) && g.cores.size === set.length &&
        set.every(n => g.cores.has(n))));
      const snapshot = arch.snapshot_id, generation = pollGeneration;
      b.onclick = () => selectDraft(g, set, snapshot, generation, b);
      quick.append(b);
    }
    const coreHint = document.createElement("p");
    coreHint.className = "pa-hint";
    coreHint.id = "pa-core-hint";
    coreHint.textContent = !selectionAvailable() ? "当前只能查看拓扑；旧核心方案仍然保留。"
      : !currentCoreDraft(g) ? "旧分组或拓扑已变化，请重新选择核心。旧配置暂时保留。"
      : !g.cores.size ? "尚未选择核心，至少选择 1 个逻辑处理器后才能使用方案。"
      : "选核仅修改草稿，不执行系统绑定。";

    const modeField = document.createElement("div");
    modeField.className = "pa-field";
    const modeLabel = document.createElement("span");
    modeLabel.className = "pa-label";
    modeLabel.textContent = "分配方式";
    const modeSeg = document.createElement("div");
    modeSeg.className = "pa-seg";
    const btnSoft = document.createElement("button");
    btnSoft.type = "button";
    btnSoft.dataset.v = "cpuset";
    btnSoft.textContent = "软偏好（推荐）";
    btnSoft.setAttribute("aria-pressed", String(g.mode !== "affinity"));
    const btnHard = document.createElement("button");
    btnHard.type = "button";
    btnHard.dataset.v = "affinity";
    btnHard.textContent = "硬绑定";
    btnHard.setAttribute("aria-pressed", String(g.mode === "affinity"));
    modeSeg.append(btnSoft, btnHard);
    const modeHint = document.createElement("p");
    modeHint.className = "pa-hint";
    modeHint.textContent = MODE_HINT[g.mode] || MODE_HINT.cpuset;
    modeField.append(modeLabel, modeSeg, modeHint);
    initSeg(modeSeg, v => {
      g.mode = v;
      modeHint.textContent = MODE_HINT[v];
      markDraftChanged();
      renderSide();
      updateDetailMeta();
    });

    const prioField = document.createElement("div");
    prioField.className = "pa-field";
    const prioLabel = document.createElement("label");
    prioLabel.className = "pa-label";
    prioLabel.htmlFor = "pa-prio-select";
    prioLabel.textContent = "进程优先级";
    const prioSel = document.createElement("select");
    prioSel.className = "pa-select";
    prioSel.id = "pa-prio-select";
    for (const [v, l] of PRIOS) prioSel.append(new Option(l, v, false, v === g.prio));
    prioSel.onchange = () => {
      g.prio = prioSel.value;
      markDraftChanged();
      updateDetailMeta();
    };
    prioField.append(prioLabel, prioSel);

    detail.append(head, buildVendorBar(), buildCoreMap(g, currentCoreDraft(g)), coreHint, quick, modeField, prioField, buildDraftFooter(g));
    updateDetailMeta();
  }

  function buildDraftFooter(group) {
    const foot = document.createElement("div");
    foot.className = "pa-detail-foot";
    const dirtyEl = document.createElement("span");
    dirtyEl.className = "pa-dirty";
    dirtyEl.id = "pa-dirty";
    dirtyEl.textContent = "● 有未保存的修改";
    dirtyEl.hidden = !state.dirty;
    const statusEl = document.createElement("p");
    statusEl.className = "pa-status";
    statusEl.id = "pa-status";
    statusEl.setAttribute("role", "status");
    statusEl.textContent = state.statusText;
    const actions = document.createElement("div");
    actions.className = "pa-row";
    const saveBtn = document.createElement("button");
    saveBtn.type = "button";
    saveBtn.id = "pa-save-draft";
    saveBtn.className = "pa-btn primary";
    saveBtn.textContent = "保存分组方案";
    saveBtn.onclick = saveDraft;
    actions.append(saveBtn);
    foot.append(dirtyEl, statusEl);
    if (group) {
      const writeHint = document.createElement("p");
      writeHint.id = "pa-write-hint";
      writeHint.className = "pa-hint";
      const applyBtn = document.createElement("button");
      applyBtn.type = "button";
      applyBtn.className = "pa-btn";
      applyBtn.disabled = true;
      applyBtn.textContent = "应用到此分组";
      applyBtn.setAttribute("aria-describedby", writeHint.id);
      actions.append(applyBtn);
      foot.append(writeHint);
    }
    foot.append(actions);
    return foot;
  }

  function updateDetailMeta() {
    const meta = $id("pa-detail-meta");
    const g = groupOf(state.group);
    if (meta && g) {
      const count = allProcs.filter(p => procAssignments[p.name.toLowerCase()] === g.id).length;
      meta.textContent = `${count} 个同名匹配实例 · ${currentCoreDraft(g)
        ? `已选 ${g.cores.size} / ${arch.logical_count} 线程` : `保存 ${g.cores.size} 项待确认`}`;
    }
    const hint = $id("pa-core-hint");
    if (hint && currentCoreDraft(g)) {
      hint.textContent = g.cores.size ? "选核仅修改草稿，不执行系统绑定。"
        : "尚未选择核心，至少选择 1 个逻辑处理器后才能使用方案。";
    }
    if (g) for (const button of root.querySelectorAll("[data-core-selection]")) {
      const values = JSON.parse(button.dataset.coreSelection);
      button.setAttribute("aria-pressed", String(currentCoreDraft(g) && g.cores.size === values.length &&
        values.every(n => g.cores.has(n))));
    }
    const dirtyEl = $id("pa-dirty");
    if (dirtyEl) dirtyEl.hidden = !state.dirty;
    const saveBtn = $id("pa-save-draft");
    if (saveBtn) saveBtn.disabled = pendingSaves > 0 || !bridge()?.save_process_groups;
    const writeHint = $id("pa-write-hint");
    if (writeHint && g) {
      const mode = g.mode === "affinity" ? "硬绑定" : "软偏好";
      const reason = writeCapabilities?.reason === "instance_confirmation_required"
        ? "尚不能确认具体进程实例。" : "";
      const text = writeCapabilities?.[g.mode] === "read_only"
        ? `${mode}：当前版本仅支持预览和保存此方案。${reason}`
        : `${mode}：无法确认写入能力，不会应用到进程。`;
      if (writeHint.textContent !== text) writeHint.textContent = text;
    }
  }

  function setStatus(text) {
    state.statusText = text;
    const elStatus = $id("pa-status");
    if (elStatus) elStatus.textContent = text;
  }

  function markDraftChanged() {
    draftRevision++;
    state.dirty = true;
    setStatus("");
  }

  async function saveDraft() {
    const api = bridge();
    if (!api?.save_process_groups) {
      setStatus("当前连接无法保存分组方案。");
      return;
    }
    const revision = draftRevision;
    const config = {
      optimizing: state.optimizing,
      assignments: {...procAssignments},
      groups: groups.map(g => ({
        id: g.id, name: g.name, mode: g.mode, prio: g.prio, cores: [...g.cores].sort((a, b) => a - b),
        topology_snapshot_id: g.topology_snapshot_id ?? null,
      })),
    };
    pendingSaves++;
    setStatus("正在保存分组方案…");
    updateDetailMeta();
    const write = saveQueue.then(() => api.save_process_groups(config));
    saveQueue = write.catch(() => {});
    let saved = false;
    try {
      saved = (await write)?.saved === true;
    } catch {
      // Keep the draft available to retry.
    } finally {
      pendingSaves--;
      if (revision === draftRevision) {
        if (saved) state.dirty = false;
        setStatus(saved ? "已保存分组方案，未修改系统设置。" : "未能确认分组方案已保存，请重试。");
      }
      updateDetailMeta();
    }
  }

  /* ---------- Events ---------- */
  $id("pa-q").oninput = e => { state.q = e.target.value.trim().toLowerCase(); renderTable(); };
  initSeg($id("pa-seg-filter"), v => { state.filter = v; renderTable(); });
  $id("pa-sys-sw").onclick = () => {
    state.showSys = !state.showSys;
    $id("pa-sys-sw").setAttribute("aria-checked", String(state.showSys));
    renderSide();
    renderTable();
  };
  $id("pa-ck-all").onchange = e => {
    for (const p of visibleRows()) {
      const k = p.name.toLowerCase();
      if (e.target.checked) state.sel.add(k);
      else state.sel.delete(k);
    }
    renderTable();
  };
  for (const th of root.querySelectorAll("thead th[data-k]")) {
    th.onclick = () => {
      const k = th.dataset.k;
      state.sort = {k, dir: state.sort.k === k ? -state.sort.dir : (k === "name" || k === "group" ? 1 : -1)};
      renderTable();
    };
  }
  $id("pa-bulk-clear").onclick = () => { state.sel.clear(); renderTable(); };
  $id("pa-bulk-move").onchange = e => {
    if (e.target.value) assignToGroup([...state.sel], e.target.value);
    e.target.value = "";
  };
  $id("pa-new-group").onclick = () => {
    const id = "g" + Date.now();
    groups.push(newGroup(id, "新分组 " + (groups.length + 1)));
    state.group = id;
    fillBulkMove();
    markDraftChanged();
    saveDraft();
    renderSide();
    renderTable();
    renderDetail();
  };
  $id("pa-export").onclick = () => {
    const payload = JSON.stringify({
      optimizing: state.optimizing,
      assignments: procAssignments,
      groups: groups.map(g => ({id: g.id, name: g.name, mode: g.mode, prio: g.prio, cores: [...g.cores], topology_snapshot_id: g.topology_snapshot_id ?? null})),
    }, null, 2);
    const blob = new Blob([payload], {type: "application/json"});
    const a = document.createElement("a");
    a.href = URL.createObjectURL(blob);
    a.download = "process-core-groups.json";
    a.click();
    setTimeout(() => URL.revokeObjectURL(a.href), 1000);
  };
  $id("pa-import").onclick = () => {
    const input = document.createElement("input");
    input.type = "file";
    input.accept = ".json,application/json";
    input.onchange = async () => {
      const file = input.files?.[0];
      if (!file) return;
      try {
        const parsed = JSON.parse(await file.text());
        if (!Array.isArray(parsed.groups)) throw new Error("格式无效");
        if (parsed.groups.some(g => !Array.isArray(g.cores) || g.cores.some(n =>
          !Number.isInteger(n) || n < 0 || n >= 64))) throw new Error("核心编号超出当前支持范围");
        groups = parsed.groups.map(g => ({
          id: String(g.id), name: String(g.name),
          mode: g.mode === "affinity" ? "affinity" : "cpuset",
          prio: String(g.prio || "normal"),
          cores: new Set(g.cores),
          topology_snapshot_id: typeof g.topology_snapshot_id === "string" ? g.topology_snapshot_id : null,
        }));
        procAssignments = parsed.assignments && typeof parsed.assignments === "object" ? {...parsed.assignments} : {};
        fillBulkMove();
        markDraftChanged();
        saveDraft();
        renderSide();
        renderTable();
        renderDetail();
      } catch {
        setStatus("导入失败：请选择有效的 JSON 分组方案文件。");
      }
    };
    input.click();
  };

  /* ---------- Lifecycle: only poll when #pro-processes is visible ---------- */
  function isPageVisible() {
    const sec = document.getElementById("pro-processes");
    return !!sec && !sec.hidden && document.documentElement.dataset.mode === "pro" &&
      !document.hidden && window.desktopVisible !== false;
  }

  async function readWriteCapabilities(api, generation) {
    let result = null;
    try {
      result = await api?.get_process_group_write_capabilities?.();
    } catch {}
    if (generation !== pollGeneration) return;
    writeCapabilities = result ?? null;
    updateDetailMeta();
  }

  async function loadInitial(generation) {
    const api = bridge();
    // Capability reporting must not stall process metrics or draft editing.
    writeCapabilities = null;
    void readWriteCapabilities(api, generation);
    if (api?.get_cpu_architecture) {
      // Old coordinates are not valid while a fresh native snapshot is pending.
      arch = null;
      coreUtil = [];
      painting = null;
      if (groups.length) renderDetail();
      let result = null;
      try { result = await api.get_cpu_architecture(); } catch {}
      if (generation !== pollGeneration) return;
      arch = validatedTopology(result);
    } else arch = null;
    if (!groups.length) {
      let saved = null;
      if (api?.load_process_groups) {
        try { saved = await api.load_process_groups(); } catch {}
      }
      if (generation !== pollGeneration) return;
      if (saved?.groups?.length) {
        groups = saved.groups.map(g => ({
          id: String(g.id), name: String(g.name),
          mode: g.mode === "affinity" ? "affinity" : "cpuset",
          prio: String(g.prio || "normal"),
          cores: new Set(g.cores || []),
          topology_snapshot_id: typeof g.topology_snapshot_id === "string" ? g.topology_snapshot_id : null,
        }));
        procAssignments = saved.assignments && typeof saved.assignments === "object" ? {...saved.assignments} : {};
        state.optimizing = saved.optimizing !== false;
      } else {
        groups = defaultGroupsForArch();
      }
      fillBulkMove();
    }
    renderSide();
    renderDetail();
  }

  function updateSideCountsInPlace() {
    const visibleTotal = allProcs.filter(p => state.showSys || !p.system).length;
    const allBtn = root.querySelector('.pa-grp[data-id="all"] .pa-cnt');
    if (allBtn) allBtn.textContent = String(visibleTotal);
    for (const g of groups) {
      const cnt = allProcs.filter(p => procAssignments[p.name.toLowerCase()] === g.id).length;
      const elCnt = root.querySelector(`.pa-grp[data-id="${CSS.escape(g.id)}"] .pa-cnt`);
      if (elCnt) elCnt.textContent = String(cnt);
    }
  }

  function updateCoreChipsInPlace() {
    for (const chip of root.querySelectorAll(".pa-chip[data-lp]")) {
      const lp = Number(chip.dataset.lp);
      showCoreReading(chip, {group_id:Number(chip.dataset.processorGroup),processor_number:lp}, coreReading(lp));
    }
  }

  function updateTableSmart() {
    if (isDragging) return;
    const rows = visibleRows();
    const tbody = $id("pa-tbody");
    const existing = [...tbody.children];
    const sameOrder = existing.length === rows.length &&
      existing.every((tr, i) => tr.dataset.pid === String(rows[i].pid) && tr.dataset.name === rows[i].name);
    if (sameOrder && rows.length > 0) {
      for (let i = 0; i < rows.length; i++) {
        const p = rows[i];
        const tr = existing[i];
        const tds = tr.children;
        if (tds[3]) tds[3].textContent = Number.isFinite(p.threads) ? String(p.threads) : "—";
        if (tds[4]) {
          const fill = tds[4].querySelector("i");
          const val = tds[4].lastElementChild;
          if (fill) fill.style.width = Number.isFinite(p.cpu) ? Math.min(100, Math.max(0, p.cpu)) + "%" : "0%";
          if (val) val.textContent = Number.isFinite(p.cpu) ? p.cpu.toFixed(1) + "%" : "—";
        }
        if (tds[5]) tds[5].textContent = fmtMem(p.memory_mb);
      }
      return;
    }
    renderTable();
  }

  async function refreshProcesses(generation) {
    if (!isPageVisible()) return;
    const api = bridge();
    if (!api?.list_process_metrics) {
      showUnavailable();
      return;
    }
    try {
      const res = await api.list_process_metrics();
      if (generation !== pollGeneration || !isPageVisible()) return;
      if (res?.status === "available" && Array.isArray(res.processes)) {
        allProcs = res.processes;
        $id("pa-empty").textContent = "没有匹配的进程。可清空搜索或打开“系统进程”。";
        coreUtil = Array.isArray(res.per_core) ? res.per_core : [];
        updateCoreChipsInPlace();
        if (root.querySelector(".pa-grp")) updateSideCountsInPlace();
        else renderSide();
        updateTableSmart();
        updateDetailMeta();
      } else showUnavailable();
    } catch {
      if (generation === pollGeneration && isPageVisible()) showUnavailable();
    }
  }

  function showUnavailable() {
    allProcs = [];
    coreUtil = [];
    updateCoreChipsInPlace();
    renderTable();
    updateSideCountsInPlace();
    $id("pa-empty").textContent = "暂时无法读取进程列表。";
  }

  // Schedule after completion so a slow bridge cannot queue overlapping reads.
  async function syncPolling() {
    const generation = ++pollGeneration;
    clearTimeout(pollTimer);
    if (!isPageVisible()) return;
    await loadInitial(generation);
    if (generation !== pollGeneration || !isPageVisible()) return;
    requestAnimationFrame(() => {
      syncGroupIndicator();
      syncSeg($id("pa-seg-filter"));
    });
    async function tick() {
      await refreshProcesses(generation);
      if (generation === pollGeneration && isPageVisible() && bridge()?.list_process_metrics) {
        pollTimer = setTimeout(tick, 2000);
      }
    }
    await tick();
  }

  const proSection = document.getElementById("pro-processes");
  if (proSection && typeof MutationObserver === "function") {
    new MutationObserver(syncPolling).observe(proSection, {attributes: true, attributeFilter: ["hidden"]});
  }
  document.addEventListener("visibilitychange", syncPolling);
  window.addEventListener("ppm-desktop-visibility", syncPolling);
  window.addEventListener("ppm-desktop-wake", () => {
    arch = null;
    coreUtil = [];
    painting = null;
    if (isPageVisible()) renderDetail();
    syncPolling();
  });
  window.addEventListener("resize", () => {
    if (!isPageVisible()) return;
    syncGroupIndicator();
    syncSeg($id("pa-seg-filter"));
  });
  window.addEventListener("pywebviewready", () => {
    arch = null;
    syncPolling();
  }, {once: true});
  syncPolling();
})();
