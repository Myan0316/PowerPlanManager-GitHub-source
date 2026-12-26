/* Process Core Allocation workbench: GamePP-style grouping, sliding indicator, animated checkboxes, Intel/AMD aware CPU map. */
(() => {
  const root = document.getElementById("process-allocator-root");
  if (!root) return;

  const bridge = () => window.pywebview?.api;
  const PRIOS = [
    ["unchanged", "保持原优先级"],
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
  let procAssignments = {}; // exact current instance_key -> groupId (session only)
  let legacyAssignments = {};
  let configRevision = null, sessionRevision = null, configEpoch = 0;
  let configSnapshot = null, refreshRequired = true, configLoading = false;
  let membershipKnown = false, processListKnown = false, topologyReading = false;
  const expandedApps = new Set();
  let groups = [];
  let coreUtil = {}; // lpIndex -> pct
  let pollTimer = null;
  let pollGeneration = 0;
  let painting = null;
  let paintOn = true;
  let writeCapabilities = null;
  let pendingSaves = 0;
  let dialogBusy = false;
  let previewContext = null;
  const uncertainWrites=new Set(); // presentation fence; native records own authority
  const receipts=window.processWriteReceipts;
  const iconCache=new Map();
  let iconInFlight=false;

  const state = {
    group: "all",
    q: "",
    showSys: false,
    filter: "all",
    sel: new Set(),
    sort: {k: "cpu", dir: -1},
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
    return selectionAvailable() && !!g &&
      (!g.cores.size || (g.topology_snapshot_id === arch.snapshot_id &&
        [...g.cores].every(n => allLogicalNumbers().includes(n))));
  }
  function validCoreControl(group, snapshot, generation, node) {
    return canEditConfig() && selectionAvailable() && arch.snapshot_id === snapshot && generation === pollGeneration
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
          <button type="button" class="pa-btn ghost sm" id="pa-bulk-remove">移出分组</button>
          <button type="button" class="pa-btn ghost sm" id="pa-selected-preview">查看已选目标</button>
          <button type="button" class="pa-btn ghost sm" id="pa-restore-selected" disabled>核对恢复</button>
          <button type="button" class="pa-btn ghost sm" id="pa-recheck-selected" hidden disabled>重新读取当前状态</button>
          <button type="button" class="pa-btn ghost sm" id="pa-bulk-clear">取消选择</button>
        </div>
      </div>

      <aside class="pa-detail" id="pa-detail" aria-label="核心分配详情"></aside>
    </div>
    <dialog id="pa-group-dialog" aria-labelledby="pa-dialog-title">
      <form id="pa-group-form">
        <h2 id="pa-dialog-title"></h2>
        <p id="pa-dialog-description"></p>
        <label id="pa-name-field">分组名称
          <input id="pa-name-input" class="pa-input" maxlength="64" placeholder="例如：视频剪辑" autocomplete="off">
        </label>
        <p id="pa-dialog-error" role="alert"></p>
        <div id="pa-preview-config" hidden></div>
        <div id="pa-preview-results" role="status" hidden></div>
        <p id="pa-write-gate-hint" class="pa-hint" hidden></p>
        <div class="pa-dialog-actions">
          <button id="pa-dialog-cancel" type="button">取消</button>
          <button id="pa-dialog-submit" class="primary" type="submit">确认</button>
          <button id="pa-apply-result" class="primary" type="button" hidden disabled>应用</button>
        </div>
      </form>
    </dialog>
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

  const verifiedInstance = p => p?.identity_status === "verified" && typeof p.instance_key === "string" &&
    p.instance_key.length > 0;
  const actionable = p => verifiedInstance(p) && typeof p.application_key==="string" && !!p.application_key &&
    typeof p.operation_token === "string" && !!p.operation_token && typeof p.snapshot_version === "string" && !!p.snapshot_version;
  const memberOf = p => verifiedInstance(p) && membershipKnown ? procAssignments[p.instance_key] : null;
  const liveMembers = id => allProcs.filter(p => memberOf(p) === id);
  const unresolved = id => Object.keys(legacyAssignments).filter(name => legacyAssignments[name] === id);
  function pruneSelection(rows=visibleRows()) {
    const permitted=new Set(rows.filter(actionable).map(p=>p.instance_key));
    for(const key of state.sel)if(!permitted.has(key))state.sel.delete(key);
  }
  function selectedRows() {
    const rows=visibleRows();pruneSelection(rows);
    return rows.filter(p=>actionable(p)&&state.sel.has(p.instance_key));
  }
  const appExpanded=key=>!!state.q||expandedApps.has(key);
  const safeNumber = n => Number.isFinite(n) ? n : null;
  function canEditConfig() {
    return configRevision !== null && !refreshRequired && !configLoading && !topologyReading && !pendingSaves;
  }
  function canMove() {
    return canEditConfig() && membershipKnown && processListKnown && typeof sessionRevision === "string";
  }
  function make(tag, text, cls) {
    const n = document.createElement(tag);
    if (text != null) n.textContent = text;
    if (cls) n.className = cls;
    return n;
  }
  function renderSide() {
    const list = $id("pa-grp-list");
    const oldScroll = list.scrollTop;
    for (const old of [...list.querySelectorAll(".pa-grp")]) old.remove();
    const allNums = allLogicalNumbers();
    const visibleTotal = allProcs.filter(p => state.showSys || !p.system).length;
    list.append(buildGroupButton({id:"all",name:"所有进程"}, processListKnown ? visibleTotal : "—", allNums));
    for (const g of groups) {
      list.append(buildGroupButton(g, membershipKnown && processListKnown ? liveMembers(g.id).length : "—", allNums));
    }
    list.scrollTop = oldScroll;
    requestAnimationFrame(syncGroupIndicator);
  }
  function buildGroupButton(g, count, allNums) {
    const btn = make("button", null, "pa-grp");
    btn.type = "button";
    btn.dataset.id = g.id;
    btn.setAttribute("aria-current", String(state.group === g.id));
    const top = make("span",null,"pa-grp-top");
    top.append(make("b",g.name),make("span",String(count),"pa-cnt"));
    btn.append(top);
    if (g.cores) {
      const mini = make("span",null,"pa-coremini");
      mini.setAttribute("aria-hidden","true");
      const sample = allNums.length > 16
        ? Array.from({length:16},(_,i)=>allNums[Math.floor(i*allNums.length/16)]) : allNums;
      mini.style.gridTemplateColumns = `repeat(${Math.max(1,sample.length)}, 1fr)`;
      for (const lp of sample) {
        const dot = make("i",null,toneOfProcessor(lp));
        if (currentCoreDraft(g) && g.cores.has(lp)) dot.classList.add("on");
        mini.append(dot);
      }
      btn.append(mini,make("span",groupSummary(g) + (unresolved(g.id).length ?
        ` · ${unresolved(g.id).length} 项旧关联待核对`:""),"pa-grp-sub"));
    }
    btn.onclick = () => {
      if (state.group === g.id || pendingSaves || !discardPendingDraft()) return;
      state.group = g.id;
      state.sel.clear();
      renderSide(); renderTable(); renderDetail();
      root.querySelector(`.pa-grp[data-id="${CSS.escape(g.id)}"]`)?.focus();
    };
    return btn;
  }

  function visibleRows() {
    let rows = allProcs.filter(p => state.showSys || !p.system);
    if (state.group !== "all") rows = rows.filter(p => memberOf(p) === state.group);
    if (state.filter === "none") rows = rows.filter(p => membershipKnown && !memberOf(p));
    else if (state.filter === "grouped") rows = rows.filter(p => !!memberOf(p));
    if (state.q) rows = rows.filter(p =>
      (p.name || "").toLowerCase().includes(state.q) || String(p.pid).includes(state.q));
    const k = state.sort.k;
    const keyOf = p => k === "group" ? groupOf(memberOf(p))?.name || null :
      k === "name" ? p.name.toLowerCase() : safeNumber(p[k]);
    return rows.sort((a,b) => {
      const ka=keyOf(a), kb=keyOf(b);
      return ka == null ? (kb==null?0:1) : kb==null ? -1
        : (ka>kb?1:ka<kb?-1:0)*state.sort.dir || a.pid-b.pid;
    });
  }

  // Verified application identity is for navigation only, never membership or
  // a writable target. Filter instances before grouping and keep unknown separate.
  function rowPlan(rows) {
    const applications = new Map();
    for (const p of rows) {
      if (!verifiedInstance(p) || typeof p.application_key !== "string" || !p.application_key) continue;
      const entries = applications.get(p.application_key) || [];
      entries.push(p); applications.set(p.application_key,entries);
    }
    const emitted = new Set(), result = [];
    for (const p of rows) {
      const key = verifiedInstance(p) ? p.application_key : null, children = applications.get(key);
      if (children?.length > 1) {
        if (emitted.has(key)) continue;
        emitted.add(key);
        result.push({kind:"app",key:"app:"+key,applicationKey:key,children});
        if (appExpanded(key)) for (const child of children)
          result.push({kind:"instance",key:"instance:"+child.instance_key,p:child,child:true});
      } else result.push({kind:"instance",key:"instance:"+(verifiedInstance(p) ? p.instance_key : "unknown:"+p.pid),p});
    }
    return result;
  }
  function metrics(tr, p) {
    const tds = tr.children;
    tds[3].textContent = Number.isFinite(p.threads) ? String(p.threads) : "—";
    const fill = tds[4].querySelector("i"), val=tds[4].lastElementChild;
    fill.style.width=Number.isFinite(p.cpu)?Math.min(100,Math.max(0,p.cpu))+"%":"0%";
    val.textContent=Number.isFinite(p.cpu)?p.cpu.toFixed(1)+"%":"—";
    tds[5].textContent=fmtMem(p.memory_mb);
  }
  function aggregate(children) {
    const sum = field => children.every(p=>Number.isFinite(p[field]))
      ? children.reduce((n,p)=>n+p[field],0):null;
    return {threads:sum("threads"),cpu:sum("cpu"),memory_mb:sum("memory_mb")};
  }
  function appendMetrics(tr,p) {
    const th=make("td",null,"num"), cpu=make("td",null,"num"), mem=make("td",null,"num");
    const bar=make("span",null,"pa-cbar");
    bar.append(make("i")); cpu.append(bar,make("span"));
    tr.append(th,cpu,mem); metrics(tr,p);
  }
  function addCheck(tr,rows,label) {
    const td=make("td",null,"ck"), ck=make("input",null,"ppm-check");
    ck.type="checkbox"; ck.setAttribute("aria-label",label);
    const keys=rows.filter(actionable).map(p=>p.instance_key);
    const n=keys.filter(k=>state.sel.has(k)).length;
    ck.disabled=!keys.length; ck.checked=!!keys.length && n===keys.length;
    ck.indeterminate=n>0 && n<keys.length;
    ck.onchange=()=>{
      for (const key of keys) ck.checked?state.sel.add(key):state.sel.delete(key);
      renderTable();
    };
    td.append(ck);tr.append(td);
  }
  function iconKey(p) {
    return verifiedInstance(p)&&typeof p.application_key==="string"&&p.application_key
      ? p.application_key:null;
  }
  function rememberIcon(key,entry) {
    if(!key)return;
    iconCache.delete(key);iconCache.set(key,entry);
    while(iconCache.size>128)iconCache.delete(iconCache.keys().next().value);
  }
  function genericIcon(node) {
    node.replaceChildren(document.createTextNode("▣"));node.title="通用应用图标";
  }
  function paintIcon(node) {
    const entry=iconCache.get(node.dataset.appIcon);
    if(!entry||!entry.uri||entry.expires<=Date.now()){
      if(node.querySelector("img"))genericIcon(node);
      return;
    }
    if(node.querySelector("img")?.getAttribute("src")===entry.uri)return;
    const img=make("img");
    img.alt="";img.decoding="async";img.onerror=()=>{
      if(img.parentElement===node&&node.isConnected){genericIcon(node);
        rememberIcon(node.dataset.appIcon,{uri:null,expires:Date.now()+8000});}
    };
    // The native reader returns only small PNGs. Never load network URLs,
    // paths or other data schemes even if a bridge response is malformed.
    img.src=entry.uri;node.replaceChildren(img);node.title="本机应用图标";
  }
  function applicationIcon(p) {
    const node=make("span","▣","pa-picon");node.setAttribute("aria-hidden","true");
    node.title="通用应用图标";
    const key=iconKey(p);if(key)node.dataset.appIcon=key;
    paintIcon(node); return node;
  }
  function updateApplicationIcons() {
    for(const node of root.querySelectorAll("[data-app-icon]"))paintIcon(node);
  }
  async function requestApplicationIcons() {
    if(iconInFlight||!isPageVisible()||!processListKnown||typeof bridge()?.get_process_application_icons!=="function")return;
    const generation=pollGeneration, now=Date.now(), observed=new Set(allProcs.map(iconKey).filter(Boolean));
    for(const key of iconCache.keys())if(!observed.has(key))iconCache.delete(key);
    const targets=new Map();
    for(const p of visibleRows()){
      const key=iconKey(p);
      if(!key||!actionable(p)||targets.has(key)||(iconCache.get(key)?.expires||0)>now)continue;
      targets.set(key,{application_key:key,operation_token:p.operation_token,snapshot_version:p.snapshot_version});
      if(targets.size===8)break;
    }
    if(!targets.size)return;
    iconInFlight=true;
    try{
      const result=await bridge().get_process_application_icons([...targets.values()]);
      if(generation!==pollGeneration||!isPageVisible())return;
      for(const key of targets.keys()){
        const item=result?.status==="ready"&&Array.isArray(result.icons)?result.icons.find(row=>row.application_key===key):null;
        const uri=item?.status==="available"&&typeof item.data_uri==="string"&&item.data_uri.length<=11000&&
          /^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(item.data_uri)?item.data_uri:null;
        // Evict and revalidate by exact application identity rather than basename.
        if(allProcs.some(p=>iconKey(p)===key)){
          rememberIcon(key,{uri,expires:Date.now()+(uri?20000:8000)});
        }
      }
      updateApplicationIcons();
    }catch{
      if(generation===pollGeneration){
        for(const key of targets.keys())if(allProcs.some(p=>iconKey(p)===key))
          rememberIcon(key,{uri:null,expires:Date.now()+8000});
        updateApplicationIcons();
      }
    }finally{iconInFlight=false;}
  }

  function renderTable() {
    const tbody=$id("pa-tbody"), rows=visibleRows(), plan=rowPlan(rows);
    pruneSelection(rows);
    const wrap=tbody.closest(".pa-tbl-wrap"), top=wrap.scrollTop, left=wrap.scrollLeft;
    const focused=document.activeElement?.closest?.("tr[data-row-key]");
    const focusKey=tbody.contains(focused)?focused.dataset.rowKey:null;
    const focusKind=document.activeElement?.matches("button.pa-app-expand")?"button.pa-app-expand":"input";
    tbody.replaceChildren();
    for (const item of plan) {
      const tr=make("tr");
      tr.dataset.rowKey=item.key;
      tr.dataset.iconIdentity=iconKey(item.kind==="app"?item.children[0]:item.p)||"";
      if (item.kind==="app") {
        const {children,applicationKey}=item;
        tr.className="pa-app-parent";
        tr.dataset.children=children.map(p=>p.instance_key).sort().join("|");
        addCheck(tr,children,"选择应用中的已显示实例 "+children[0].name);
        const name=make("td"), expand=make("button",null,"pa-app-expand");
        expand.type="button";
        expand.setAttribute("aria-expanded",String(appExpanded(applicationKey)));
        expand.append(applicationIcon(children[0]),make("span",(appExpanded(applicationKey)?"▾ ":"▸ ")+
          children[0].name+" · "+children.length+" 个实例","pa-app-title"));
        expand.title=state.q?"搜索期间自动展开，清空后恢复原折叠状态。":"展开或折叠应用实例";
        expand.disabled=!!state.q;
        expand.onclick=()=>{
          if(state.q)return;
          expandedApps.has(applicationKey)?expandedApps.delete(applicationKey):expandedApps.add(applicationKey);
          renderTable();
        };
        name.append(expand); tr.append(name);
        const memberships=new Set(children.map(memberOf));
        tr.append(make("td",!membershipKnown?"待核对":memberships.size>1?"混合":
          groupOf([...memberships][0])?.name || "未分组"));
        appendMetrics(tr,aggregate(children));
      } else {
        const p=item.p, key=p.instance_key;
        tr.classList.toggle("sel",!!key && state.sel.has(key));
        tr.classList.toggle("pa-app-child",!!item.child);
        tr.dataset.pid=String(p.pid);
        tr.dataset.instanceKey=verifiedInstance(p)?key:"";
        addCheck(tr,[p],`选择 ${p.name} · PID ${p.pid}`);
        const name=make("td"), pname=make("span",null,"pa-pname");
        const icon=applicationIcon(p);
        const label=make("span");
        label.append(make("b",p.name),make("small","PID "+p.pid+(verifiedInstance(p)?"":" · 身份待核对")));
        pname.append(icon,label);name.append(pname);
        tr.append(name,make("td",!membershipKnown?"待核对":groupOf(memberOf(p))?.name || "未分组"));
        appendMetrics(tr,p);
        if (actionable(p)) tr.onclick=e=>{
          if(e.target.closest("input,button"))return;
          state.sel.has(key)?state.sel.delete(key):state.sel.add(key);renderTable();
        };
      }
      tbody.append(tr);
    }
    $id("pa-empty").hidden=rows.length>0;
    syncHeadCheck(rows); renderBulk();
    for (const th of root.querySelectorAll("thead th[data-k]")) {
      th.textContent=th.textContent.replace(/ [↑↓]$/,"")+(th.dataset.k===state.sort.k?(state.sort.dir<0?" ↓":" ↑"):"");
    }
    wrap.scrollTop=top;wrap.scrollLeft=left;
    void requestApplicationIcons();
    if (focusKey) tbody.querySelector(`[data-row-key="${CSS.escape(focusKey)}"] ${focusKind}`)?.focus({preventScroll:true});
  }
  function syncHeadCheck(rows) {
    const keys=rows.filter(actionable).map(p=>p.instance_key), ck=$id("pa-ck-all");
    const n=keys.filter(k=>state.sel.has(k)).length;
    ck.disabled=!keys.length;ck.checked=!!keys.length && n===keys.length;ck.indeterminate=n>0 && n<keys.length;
  }
  function renderBulk() {
    const targets=selectedRows(), visible=new Set(visibleRows().map(p=>p.instance_key));
    const hidden=targets.filter(p=>!visible.has(p.instance_key)).length;
    $id("pa-bulk").hidden=targets.length===0;
    $id("pa-bulk").classList.toggle("show",targets.length>0);
    $id("pa-bulk-n").textContent=String(targets.length)+(hidden?`（${hidden} 个已筛选隐藏）`:"");
    $id("pa-bulk-move").disabled=!canMove()||!targets.length;
    $id("pa-bulk-remove").disabled=!canMove()||!targets.some(p=>memberOf(p));
    $id("pa-selected-preview").disabled=!targets.length;
    const restore=$id("pa-restore-selected");
    restore.disabled=!canMove()||targets.length!==1||!restoreReadAvailable()||
      !(nativeWriteAvailable("affinity")||nativeWriteAvailable("cpuset"));
    restore.title=restore.disabled?"恢复需单个已核对的运行实例和本机恢复能力":"只读核对可恢复记录";
    const recheck=$id("pa-recheck-selected"), uncertain=targets.length===1&&hasUncertain([targets[0].instance_key]);
    recheck.hidden=!uncertain;
    recheck.disabled=!uncertain||!canMove()||!bridgePreviewAvailable()||
      typeof bridge()?.recheck_process_group_instance_locally!=="function";
  }
  function fillBulkMove() {
    const sel=$id("pa-bulk-move");
    sel.replaceChildren(new Option("移动到分组…",""));
    for (const g of groups) sel.append(new Option(g.name,g.id));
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
    g.topology_snapshot_id=arch.snapshot_id;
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

  function topologyQuickOptions() {
    if(!selectionAvailable())return [];
    const options=[["全部",allLogicalNumbers()]];
    if(arch.sections.length>1)for(const sec of arch.sections){
      if(sec.status!=="confirmed"||arch.classification_status==="conflict")continue;
      options.push(["仅 "+sec.short_label,sectionProcessors(sec)]);
      if(confirmedPartition(sec)&&sec.cores.some(c=>processors(c).length>1))
        options.push([sec.short_label+" · 每核 1 线程",firstThreadPerCore([sec])]);
    }
    if(arch.sections.some(sec=>sec.cores.some(c=>processors(c).length>1)))
      options.push(["每核 1 线程",firstThreadPerCore()]);
    return options;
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
      hint.textContent = "仅使用已核对的运行实例。应用折叠不改变分组；旧版按文件名的关联仅供重新核对。无法确认本机应用图标时使用通用图标。";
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
    const controls = make("div",null,"pa-group-actions");
    const rename=make("button","重命名","pa-btn sm"), remove=make("button","删除分组","pa-btn sm");
    rename.type=remove.type="button"; rename.onclick=()=>openGroupDialog("rename",g,rename);
    remove.onclick=()=>openGroupDialog("delete",g,remove);
    rename.dataset.groupEdit=remove.dataset.groupEdit="true";
    remove.dataset.deleteGroup="true";
    const targetPreview=make("button","查看整组目标","pa-btn sm");
    targetPreview.type="button"; targetPreview.id="pa-group-preview";
    targetPreview.onclick=()=>previewTargets("group",g);
    controls.append(rename,remove,targetPreview);
    head.append(h2, meta, controls);
    const old=unresolved(g.id);
    if(old.length) {
      const info=make("details",null,"pa-topology-evidence");
      info.append(make("summary",`旧关联 ${old.length} 项待重新确认`),
        make("p","旧文件名仅供查找，不会自动匹配任何运行实例。","pa-hint"));
      for(const name of old) info.append(make("p",name,"pa-hint"));
      head.append(info);
    }

    const quick = document.createElement("div");
    quick.className = "pa-quick";
    const quickDefs=topologyQuickOptions();
    if(selectionAvailable())quickDefs.push([currentCoreDraft(g)?"清空":"重新选择核心",[]]);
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
    btnSoft.disabled=btnHard.disabled=!canEditConfig();
    modeSeg.append(btnSoft, btnHard);
    const modeHint = document.createElement("p");
    modeHint.className = "pa-hint";
    modeHint.textContent = MODE_HINT[g.mode] || MODE_HINT.cpuset;
    modeField.append(modeLabel, modeSeg, modeHint);
    initSeg(modeSeg, v => {
      if (!canEditConfig()) return;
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
    const priorities=[...PRIOS];
    if (!priorities.some(([v])=>v===g.prio)) priorities.push([g.prio, "原有配置 · "+g.prio]);
    for (const [v, l] of priorities) prioSel.append(new Option(l, v, false, v === g.prio));
    prioSel.disabled=!canEditConfig();
    prioSel.onchange = () => {
      if (!canEditConfig()) return;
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
    if(group) actions.append(saveBtn);
    const refreshBtn=make("button","刷新分组","pa-btn");
    refreshBtn.id="pa-refresh-groups";refreshBtn.type="button";refreshBtn.onclick=refreshGroups;
    actions.append(refreshBtn);
    foot.append(dirtyEl, statusEl);
    if (group) {
      const writeHint = document.createElement("p");
      writeHint.id = "pa-write-hint";
      writeHint.className = "pa-hint";
      const applyBtn = document.createElement("button");
      applyBtn.type = "button";
      applyBtn.className = "pa-btn";
      applyBtn.disabled = true;
      applyBtn.textContent = "应用到整组";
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
      const count = membershipKnown && processListKnown ? liveMembers(g.id).length : "待核对";
      meta.textContent = `运行实例 ${count} · ${currentCoreDraft(g)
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
    if (saveBtn) saveBtn.disabled = !canEditConfig() || !state.dirty || !bridge()?.edit_process_groups;
    $id("pa-new-group").disabled = !canEditConfig();
    $id("pa-import").disabled = !canEditConfig();
    $id("pa-export").disabled = !canEditConfig();
    const refreshBtn=$id("pa-refresh-groups");
    if (refreshBtn) refreshBtn.disabled = pendingSaves>0 || configLoading || topologyReading;
    const preview=$id("pa-group-preview");
    if(preview) preview.disabled=!g || !membershipKnown || !processListKnown || !liveMembers(g.id).length;
    for(const b of root.querySelectorAll("[data-group-edit],.pa-quick button"))
      b.disabled=!canEditConfig() || (b.dataset.deleteGroup==="true" && (!processListKnown||!membershipKnown||typeof sessionRevision!=="string"));
    renderBulk();
    const writeHint = $id("pa-write-hint");
    if (writeHint && g) {
      const mode = g.mode === "affinity" ? "硬绑定" : "软偏好";
      const reason = writeCapabilities?.reason === "instance_confirmation_required"
        ? "尚不能确认具体进程实例。" : "";
      const text = writeCapabilities?.[g.mode] === "read_only"
        ? `${mode}：当前版本仅支持预览和保存此方案。${reason}`
        : writeCapabilities?.[g.mode]==="available"
          ? `${mode}：可以申请本机确认，必须先核对精确目标；当前尚未应用。`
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
    state.dirty = true;
    setStatus("");
  }

  const errors = {invalid_name:"请输入 1–32 个有效字符。",duplicate_name:"已有同名分组，请换一个名称。",
    reserved_name:"“所有进程”是保留名称。",instance_changed:"进程实例已变化，请重新读取。",
    configuration_changed:"分组配置已变化，请刷新后重新确认。",
    configuration_or_members_changed:"分组或运行实例已变化，请刷新后重新确认。",
    invalid_cores:"核心方案格式无效。",invalid_topology_snapshot:"核心拓扑凭据无效。"};
  function resultMessage(result) {
    return errors[result?.reason] || (result?.status==="invalid" ? "输入无法通过校验，未保存。"
      : "未能确认分组操作结果，请刷新核对。");
  }
  function configValid(data) {
    return ["ready","missing"].includes(data?.status) && typeof data.revision==="string" &&
      Array.isArray(data.groups) && data.groups.every(g=>typeof g.id==="string" &&
        typeof g.name==="string" && Array.isArray(g.cores)) && data.legacy_assignments &&
      typeof data.legacy_assignments==="object" && data.members && typeof data.members==="object" &&
      typeof data.session_revision==="string";
  }
  function restoreGroups(data) {
    groups=data.groups.map(g=>({...g,cores:new Set(g.cores)}));
    legacyAssignments={...data.legacy_assignments};
    procAssignments={...data.members};
    membershipKnown=true;
    sessionRevision=data.session_revision;
    if(state.group!=="all"&&!groupOf(state.group))state.group="all";
  }
  function adoptConfig(data) {
    configRevision=data.revision;
    configSnapshot=structuredClone(data);
    restoreGroups(data);
    refreshRequired=false;
    state.dirty=false;
  }
  function discardPendingDraft() {
    if(!state.dirty)return true;
    if(!confirm("当前核心方案有未保存的修改。放弃这些修改？"))return false;
    if(configSnapshot){
      // Membership may have changed independently while editing a scheme.
      const members=procAssignments, session=sessionRevision, known=membershipKnown;
      restoreGroups(configSnapshot);procAssignments=members;sessionRevision=session;membershipKnown=known;
    }
    state.dirty=false;
    return true;
  }
  function repaintConfig() {
    fillBulkMove(); renderSide(); renderTable(); renderDetail();
  }
  async function refreshGroups() {
    if(pendingSaves||configLoading||topologyReading||!discardPendingDraft())return;
    // The same explicit refresh also re-reads the topology and runtime
    // instances. This is necessary after a CPU-Set mapping/preview conflict.
    const generation=pollGeneration;
    processListKnown=false;refreshRequired=true;
    await readTopology(generation);
    if(generation!==pollGeneration)return;
    await refreshGroupConfig(generation,true);
    if(generation===pollGeneration)await refreshProcesses(generation);
  }
  async function refreshGroupConfig(generation,explicit=false) {
    if (pendingSaves||configLoading||state.dirty)return;
    configLoading=true;configEpoch++;refreshRequired=true;
    const epoch=configEpoch;
    updateDetailMeta();
    let data;
    try {data=await bridge()?.load_process_groups?.();}catch{}
    if(epoch!==configEpoch)return;
    configLoading=false;
    if(generation!==pollGeneration)return;
    if(configValid(data)){
      adoptConfig(data);setStatus(explicit?"已重新读取分组。":"");
    } else {
      membershipKnown=false;
      setStatus("无法读取分组配置，原文件未被覆盖。请刷新分组。");
    }
    repaintConfig();
  }
  async function mutateConfig(execute,field,after,message) {
    if(!canEditConfig())return {status:"unavailable",reason:"refresh_required"};
    pendingSaves++;configEpoch++;
    setStatus("正在核对分组操作…");updateDetailMeta();
    let result;
    try{result=await execute();}catch{}
    pendingSaves--;
    if(result?.[field]===true&&configValid(result)){
      adoptConfig(result);after?.(result);setStatus(message);repaintConfig();
      return result;
    }
    if(result?.status!=="invalid"||result?.reason==="instance_changed"){
      refreshRequired=true;
      membershipKnown=false;
    }
    setStatus(resultMessage(result));updateDetailMeta();
    return result || {status:"unavailable"};
  }
  async function saveDraft() {
    const g=groupOf(state.group);
    if(!g||!state.dirty)return;
    const payload={id:g.id,mode:g.mode,prio:g.prio,cores:[...g.cores].sort((a,b)=>a-b),
      topology_snapshot_id:g.topology_snapshot_id ?? null};
    await mutateConfig(()=>bridge().edit_process_groups(configRevision,"save_scheme",payload),
      "saved",null,"已保存分组方案，未修改系统设置。");
  }

  function openGroupDialog(action,g,trigger) {
    if(!canEditConfig()||dialogBusy||(action==="delete"&&(!processListKnown||!membershipKnown||typeof sessionRevision!=="string"))||!discardPendingDraft())return;
    const dialog=$id("pa-group-dialog"), form=$id("pa-group-form");
    const input=$id("pa-name-input"), error=$id("pa-dialog-error"), submit=$id("pa-dialog-submit");
    const removing=action==="delete";
    $id("pa-preview-config").hidden=$id("pa-preview-results").hidden=true;
    submit.hidden=false;
    $id("pa-apply-result").hidden=true;$id("pa-apply-result").disabled=true;
    $id("pa-write-gate-hint").hidden=true;
    $id("pa-dialog-title").textContent={create:"新建分组",rename:"重命名分组",delete:"删除分组"}[action];
    $id("pa-dialog-description").textContent=removing?
      `将删除“${g.name}”及其核心方案。运行实例：${processListKnown&&membershipKnown?liveMembers(g.id).length:"未知"}；旧关联：${unresolved(g.id).length}。绑定状态无法核对，不会结束进程或恢复系统现值。`
      : action==="create"?"新分组不预选核心；确认后即可添加具体运行实例。":"仅修改分组名称，保留其他设置。";
    $id("pa-name-field").hidden=removing;
    input.disabled=removing;input.value=action==="rename"?g.name:"";
    error.textContent="";submit.textContent=removing?"删除分组":action==="create"?"创建分组":"保存名称";
    submit.classList.toggle("danger",removing);
    let composing=false;
    function validate() {
      if(removing)return null;
      const name=input.value.trim().normalize("NFC");
      if(!name||[...name].length>32||/\p{C}/u.test(name))return errors.invalid_name;
      if(["all","所有进程"].includes(name.toLowerCase()))return errors.reserved_name;
      if(groups.some(other=>other.id!==g?.id&&other.name.normalize("NFC").toLowerCase()===name.toLowerCase()))
        return errors.duplicate_name;
      return null;
    }
    function update() {const reason=validate();error.textContent=reason||"";submit.disabled=!!reason||!canEditConfig();}
    input.oninput=update;
    input.oncompositionstart=()=>{composing=true;};
    input.oncompositionend=()=>{composing=false;update();};
    input.onkeydown=e=>{if(e.key==="Enter"&&(composing||e.isComposing))e.preventDefault();};
    update(); if(action==="create")error.textContent="";
    dialog.oncancel=e=>{if(dialogBusy)e.preventDefault();};
    $id("pa-dialog-cancel").onclick=()=>{if(!dialogBusy)dialog.close();};
    dialog.onclose=()=>{form.onsubmit=null;if(trigger?.isConnected)trigger.focus();
      else root.querySelector(`.pa-grp[data-id="${CSS.escape(state.group)}"]`)?.focus();};
    const capturedRevision=configRevision, capturedSessionRevision=sessionRevision;
    form.onsubmit=async e=>{
      e.preventDefault();if(composing||dialogBusy||!canEditConfig()||validate())return;
      if(capturedRevision!==configRevision){error.textContent=errors.configuration_changed;return;}
      const payload=action==="create"?{name:input.value.trim().normalize("NFC")}
        :removing?{id:g.id,expected_session_revision:capturedSessionRevision}:{id:g.id,name:input.value.trim().normalize("NFC")};
      dialogBusy=true;input.disabled=submit.disabled=$id("pa-dialog-cancel").disabled=true;
      const result=await mutateConfig(()=>bridge().edit_process_groups(capturedRevision,action,payload),"saved",data=>{
        if(action==="create"){state.group=data.affected_id;state.sel.clear();}
        else if(removing&&state.group===g.id){state.group="all";state.sel.clear();}
      },action==="create"?"已创建空分组。":removing?"已删除分组；没有改变进程设置。":"已重命名分组。");
      dialogBusy=false;$id("pa-dialog-cancel").disabled=false;input.disabled=removing;
      if(result?.saved===true&&configValid(result)){dialog.close();root.querySelector(`.pa-grp[data-id="${CSS.escape(state.group)}"]`)?.focus();}
      else{error.textContent=resultMessage(result);submit.disabled=!canEditConfig()||!!validate();}
    };
    dialog.showModal(); (removing?$id("pa-dialog-cancel"):input).focus();
    repaintConfig();
  }

  const previewReasons={
    instance_unavailable:"实例已退出、身份或凭据不可用",original_unavailable:"原设置无法读取",
    other_mode_restriction:"已有另一种核心限制，未自动清除",outside_current_affinity:"超出当前可用亲和性",
    cpu_set_unavailable:"CPU 集合不可用",configuration_or_members_changed:"配置或成员已变化，请重新核对",
    target_scope_changed:"目标清单已变化，请重新核对",topology_changed_or_unavailable:"CPU 拓扑已变化或不可用，请重新读取",
    local_scope_required:"当前不具备本机可见读取条件",instance_snapshot_unavailable:"运行实例尚未读取",
    preview_expired:"预览已过期，请重新读取",native_read_unavailable:"本机设置读取暂不可用",
    no_verified_targets:"没有能够核对的目标",cleanup_unconfirmed:"读取未能安全结束，请关闭后重新打开软件",
  };
  const keyOfTarget=p=>p.instance_key;
  const bridgePreviewAvailable=()=>typeof bridge()?.open_process_preview_view==="function" &&
    typeof bridge()?.preview_process_group_assignment==="function"&&typeof bridge()?.close_process_preview_view==="function";
  const nativeWriteAvailable=mode=>writeCapabilities?.[mode]==="available";
  const writeMethodAvailable=()=>typeof bridge()?.apply_process_group_preview_locally==="function";
  function restoreReadAvailable(){
    return bridgePreviewAvailable()&&typeof bridge()?.read_process_group_restore_candidate_locally==="function"&&
      typeof bridge()?.restore_process_group_instance_locally==="function";
  }
  function hasUncertain(keys){return keys.some(key=>uncertainWrites.has(key));}
  function expireAdmission(ctx) {
    clearTimeout(ctx.expiry);
    ctx.expiry=null;ctx.admission=null;
    const btn=$id("pa-apply-result");
    btn.disabled=true;
  }
  function closePreviewView(token) {
    if(token)Promise.resolve(bridge()?.close_process_preview_view?.(token)).catch(()=>{});
  }
  function invalidatePreview(ctx,message) {
    if(!ctx)return;
    ctx.serial++;
    expireAdmission(ctx);
    closePreviewView(ctx.view);
    ctx.view=null;
    ctx.busy=false;
    if(message&&previewContext===ctx){
      const result=$id("pa-preview-results");result.hidden=false;result.textContent=message;
      ctx.stale=true;$id("pa-dialog-submit").disabled=true;
    }
  }
  function endProcessPreview() {
    const ctx=previewContext;
    if(!ctx)return;
    invalidatePreview(ctx);
    previewContext=null;
    if($id("pa-group-dialog").open)$id("pa-group-dialog").close();
  }
  function previewScopeValid(ctx) {
    if(previewContext!==ctx||!$id("pa-group-dialog").open||ctx.stale||
        !isPageVisible()||!canEditConfig()||!processListKnown||!membershipKnown||
        !selectionAvailable()||arch.snapshot_id!==ctx.snapshot||configRevision!==ctx.revision||
        sessionRevision!==ctx.session||pollGeneration!==ctx.generation)return false;
    if(ctx.purpose==="whole_group"){
      const live=Object.entries(procAssignments).filter(([,v])=>v===ctx.groupId).map(([k])=>k);
      if(live.length!==ctx.keys.length||live.some(k=>!ctx.keys.includes(k)))return false;
    }
    if(ctx.groupId&&ctx.keys.some(k=>procAssignments[k]!==ctx.groupId))return false;
    if(ctx.purpose==="selected"){
      const visible=new Set(selectedRows().map(keyOfTarget));
      if(ctx.keys.some(k=>!visible.has(k)))return false;
    }
    return ctx.keys.length>0&&ctx.keys.length<=32&&ctx.keys.every(key=>allProcs.some(p=>p.instance_key===key&&actionable(p)&&
      p.application_key===ctx.applicationKeys.get(key)));
  }
  function displaySet(values,mode) {
    if(!Array.isArray(values)||values.some(n=>!Number.isInteger(n)||n<0||n>=64)||
       new Set(values).size!==values.length)return "未读取";
    if(!values.length)return mode==="cpuset"?"未设置默认 CPU 集合":"空集合（待核对）";
    return values.join("、");
  }
  function showPreviewResults(ctx,response,rows,requested,expectedHidden) {
    const result=$id("pa-preview-results");result.replaceChildren();result.hidden=false;
    const qualified=receipts?.preview(response,ctx,rows,requested,expectedHidden);
    if(!qualified){
      result.append(make("p", "回执范围或读数不一致，不能确认。没有执行绑定。"));return null;
    }
    if(qualified.blocked){
      if(["configuration_or_members_changed","group_changed","unknown_group","target_scope_changed",
          "topology_changed_or_unavailable","local_scope_required"].includes(response.reason)){
        ctx.stale=true;refreshRequired=true;updateDetailMeta();
      }
      result.append(make("p",(previewReasons[response.reason]||"无法核对本次预览")+"。没有执行绑定。"));return null;
    }
    const title=make("p");
    let verified=0;
    result.append(title,make("p","本次读取完成时间："+new Date().toLocaleTimeString("zh-CN",{hour12:false})+
      "（仅本次读取，不代表当前持续状态）","pa-hint"),
      make("p","以下为观测的原设置及请求值；没有修改进程。不能据此推断实际线程位置或独占核心。","pa-hint"));
    if(hasUncertain(ctx.keys))result.append(make("p","此前操作结果未确认，本次仅核对当前设置，不会重试或恢复。","pa-hint"));
    for(let i=0;i<rows.length;i++){
      const row=rows[i], {receipt,valid}=qualified.evidence[i];
      if(valid)verified++;
      const panel=make("section",null,"pa-preview-result");
      panel.append(make("b",row.name+" · PID "+row.pid),
        make("p",valid?(receipt.status==="unchanged"?"无需更改（只读）":"已核对计划中的变化（只读）"):
          "待核对 / 跳过 · "+(previewReasons[receipt?.reason]||"读取证据不足")));
      panel.append(make("p","原设置："+(valid?displaySet(receipt.original,ctx.mode):"未确认")+
        "；请求："+displaySet(requested,ctx.mode)));
      result.append(panel);
    }
    const titleText=verified===rows.length?"已核对预览":verified?"部分目标已核对":"目标未能核对";
    title.textContent=`${titleText} · ${rows.length} 个目标（${response.hidden_count} 个不在当前筛选结果）`;
    return qualified;
  }

  const writeReasons={...previewReasons,read_only:"当前版本未开放实际写入",
    cancelled:"在本机取消",confirmation_unavailable:"本机确认未完成",confirmation_required:"需要本机确认",
    preview_changed_or_expired:"预览已变化或过期，请重新读取",
    shared_context_changed:"配置、成员或拓扑已变化",instance_or_original_changed:"目标实例或原设置已变化",
    prior_result_unknown_or_mode_conflict:"上次结果未确认或另一模式存在限制",
    write_unconfirmed:"写入结果尚未确认",round_unconfirmed:"操作或清理尚未确认",
    preview_unverified:"目标预览未核对",restore_conflict:"当前状态与可恢复记录冲突",
    target_limit:"超出本机单批写入范围",restore_unavailable:"没有可核对的恢复记录"};
  const blockedWithoutDispatch=new Set(["read_only","busy","target_limit","invalid_preview","invalid_instance",
    "instance_changed","preview_changed_or_expired","restore_unavailable"]);
  function renderWriteOutcome(ctx,response,rows,requested,mode,phase,originals) {
    const result=$id("pa-preview-results");
    const qualified=receipts?.transaction(response,rows,requested,mode,originals);
    const provenNoDispatch=qualified?.blocked&&blockedWithoutDispatch.has(qualified.reason);
    if(provenNoDispatch)for(const row of rows)uncertainWrites.delete(row.instance_key);
    if(qualified&&!qualified.blocked)for(const row of qualified.rows)
      if(row.status!=="unknown")uncertainWrites.delete(row.instance_key);
    renderBulk();
    // Settle the exact-instance disposition even if the dialog has closed.
    // The receipt must never paint or reopen a different operation's dialog.
    if(previewContext!==ctx){
      const unresolved=hasUncertain(rows.map(row=>row.instance_key));
      setStatus(unresolved?"之前的操作结果仍待核对，只允许重新读取。":
        "之前的操作已返回可核对结果，请重新读取目标当前状态。");
      return;
    }
    result.replaceChildren();result.hidden=false;
    if(!qualified||qualified.blocked){
      result.append(make("p",qualified?.reason?(writeReasons[qualified.reason]||"操作未能确认"):"结果未能确认"),
        make("p",provenNoDispatch?"没有发起系统写入，请重新预览。":"状态不确定。只允许重新读取当前设置，不会重复写入。","pa-hint"));
      return;
    }
    const c=qualified.counts;
    result.append(make("p",`${rows.length} 个目标：${c.verified} 个已读回核对，${c.unchanged} 个无需更改，${c.skipped} 个跳过，${c.failed} 个失败，${c.unknown} 个结果待核对。`),
      make("p","当前结果来自本次执行后读回；不保证之后未被系统或其他程序修改。","pa-hint"));
    for(let i=0;i<rows.length;i++){
      const row=rows[i], actual=qualified.rows[i], panel=make("section",null,"pa-preview-result");
      const labels={verified:phase==="restore"?"已核对恢复":"已读回核对",unchanged:"无需更改",skipped:"已跳过",failed:"失败",unknown:"结果待核对"};
      panel.append(make("b",row.name+" · PID "+row.pid),
        make("p",labels[actual.status]+(actual.reason?" · "+(writeReasons[actual.reason]||"未能核对原因"):"")),
        make("p","原设置："+displaySet(actual.original,mode)+"；请求："+displaySet(actual.requested,mode)+
          "；系统读回："+displaySet(actual.readback,mode)));
      result.append(panel);
    }
    if(c.unknown)result.append(make("p","不能重复提交；重新读取用于核对，不授予恢复或重试权限。","pa-hint"));
    if(c.verified&&phase==="apply")result.append(make("p","退出预览后可选中一个实例核对是否存在可恢复的首次原设置。","pa-hint"));
  }
  async function dispatchLocalWrite(ctx,admission,refreshControls) {
    if(admission&&ctx.admission===admission&&Date.now()>=admission.deadline){
      invalidatePreview(ctx);ctx.expired=true;refreshControls();return;
    }
    if(ctx.busy||!admission||ctx.admission!==admission||!previewScopeValid(ctx)||
       !nativeWriteAvailable(ctx.mode)||hasUncertain(ctx.keys)||
       !ctx.view||!writeMethodAvailable())return;
    const nativeView=ctx.view, token=admission.token;
    // Mark uncertainty before sending the single native request: a lost
    // reply is not evidence that the system remained unchanged.
    expireAdmission(ctx);ctx.busy=ctx.inNative=true;
    for(const key of ctx.keys)uncertainWrites.add(key);
    refreshControls();
    $id("pa-preview-results").textContent="正在等待本机确认及逐项系统读回，请勿重复提交。";
    let response;
    try{response=await bridge().apply_process_group_preview_locally(nativeView,token);}catch{}
    finally{
      closePreviewView(nativeView);ctx.view=null;ctx.busy=ctx.inNative=false;
      renderWriteOutcome(ctx,response,admission.rows,admission.requested,admission.mode,"apply",admission.originals);
      if(previewContext===ctx)refreshControls();
    }
  }

  function previewTargets(scope,g) {
    pruneSelection();
    const rows=scope==="group"?liveMembers(g.id):selectedRows();
    if(!rows.length||$id("pa-group-dialog").open)return;
    const visible=new Set(visibleRows().filter(verifiedInstance).map(keyOfTarget));
    const hidden=rows.filter(p=>!visible.has(p.instance_key)).length;
    const title=scope==="group"?`${g.name} · 整组（${rows.length} 个运行实例）`:`已选 ${rows.length} 个运行实例`;
    const dialog=$id("pa-group-dialog"), form=$id("pa-group-form"), submit=$id("pa-dialog-submit"),
      apply=$id("pa-apply-result");
    const ctx={
      purpose:scope==="group"?"whole_group":"selected",groupId:scope==="group"?g.id:state.group==="all"?null:state.group,
      keys:rows.map(keyOfTarget),applicationKeys:new Map(rows.map(p=>[p.instance_key,p.application_key])),
      snapshot:arch?.snapshot_id,revision:configRevision,session:sessionRevision,
      generation:pollGeneration,serial:0,view:null,busy:false,stale:false,admission:null,inNative:false,
      mode:g?.mode||groupOf(state.group)?.mode||"cpuset",
      cores:new Set(),
    };
    const existing=g||groupOf(state.group);
    if(existing&&currentCoreDraft(existing))ctx.cores=new Set(existing.cores);
    previewContext=ctx;
    $id("pa-dialog-title").textContent=title;
    $id("pa-dialog-description").textContent=(hidden?`其中 ${hidden} 个不在当前筛选结果。
`:"")+
      rows.map(p=>`${p.name} · PID ${p.pid}${actionable(p)?"":"（待核对）"}`).join("\n")+
      "\n仅预览；不会修改分组、核心设置或优先级。";
    $id("pa-name-field").hidden=true;$id("pa-dialog-error").textContent="";
    const panel=$id("pa-preview-config"), results=$id("pa-preview-results");
    panel.replaceChildren();panel.hidden=false;results.replaceChildren();results.hidden=true;
    submit.hidden=false;submit.classList.remove("danger");submit.textContent="读取设置并预览";
    apply.hidden=false;apply.disabled=true;
    apply.textContent=scope==="group"?"应用到整组（本机确认）":"应用到已选（本机确认）";
    const mode=make("select",null,"pa-select");
    mode.append(new Option("软偏好（CPU Sets）","cpuset"),new Option("硬绑定","affinity"));
    mode.value=ctx.mode;
    const modeLabel=make("label","本次预览模式","pa-field");modeLabel.append(mode);
    panel.append(modeLabel,make("p",MODE_HINT[ctx.mode],"pa-hint"));
    const hint=panel.lastElementChild;
    const choices=make("div",null,"pa-quick");
    const boxes=make("div",null,"pa-preview-cores");
    const controls=new Map();
    for(const sec of arch?.sections||[]){
      const region=make("fieldset",null,"pa-preview-section");
      region.append(make("legend",sec.short_label));
      if(selectionAvailable())for(const core of sec.cores){
        const pair=make("div",null,"pa-preview-pair");
        for(const coord of processors(core)){
          const n=coord.processor_number, ck=make("input");ck.type="checkbox";ck.checked=ctx.cores.has(n);
          ck.setAttribute("aria-label",`选择逻辑处理器 ${n}`);
          ck.onchange=()=>{ck.checked?ctx.cores.add(n):ctx.cores.delete(n);changed();};
          controls.set(n,ck);
          const label=make("label",null,"pa-preview-thread");label.append(ck,document.createTextNode(String(n)));pair.append(label);
        }
        region.append(pair);
      }
      boxes.append(region);
    }
    function refreshButton() {
      const available=bridgePreviewAvailable()&&previewScopeValid(ctx);
      submit.disabled=ctx.busy||!available||!ctx.cores.size;
      apply.disabled=ctx.busy||!ctx.admission||!available||!nativeWriteAvailable(ctx.mode)||
        !writeMethodAvailable()||Date.now()>=ctx.admission.deadline||hasUncertain(ctx.keys);
      apply.title=hasUncertain(ctx.keys)?"结果待核对，只允许重新读取":
        !nativeWriteAvailable(ctx.mode)?"当前版本仅支持预览，未开放实际写入":
        rows.length>4?"本机一次最多申请 4 个实例写入":
        ctx.expired?"本次预览已过期，请重新读取设置":
        !ctx.admission?"先完成一份可用于本机确认的逐项预览":"需要本机确认";
      $id("pa-write-gate-hint").hidden=false;$id("pa-write-gate-hint").textContent=apply.title;
      $id("pa-dialog-cancel").disabled=!!ctx.inNative;
      mode.disabled=!!ctx.inNative;for(const ck of controls.values())ck.disabled=!!ctx.inNative;
      for(const b of choices.querySelectorAll("button"))b.disabled=!!ctx.inNative;
      $id("pa-dialog-error").textContent=ctx.stale?"目标、拓扑或配置已变化；请返回后重新选择。":
        !bridgePreviewAvailable()?"当前连接仅能查看目标，未开放设置预览。":
        rows.length>32?"一次预览最多支持 32 个实例；请选择较小范围。":
        !available?"当前阅读范围不能核对，请刷新后重试。":"";
    }
    function changed() {
      if(ctx.inNative)return;
      invalidatePreview(ctx);ctx.expired=false;
      results.hidden=true;results.replaceChildren();
      for(const [n,box] of controls)box.checked=ctx.cores.has(n);
      refreshButton();
    }
    mode.onchange=()=>{ctx.mode=mode.value;hint.textContent=MODE_HINT[ctx.mode];changed();};
    for(const [label,nums] of [...topologyQuickOptions(),["清空",[]]]){
      const button=make("button",label,"pa-btn sm");button.type="button";
      button.onclick=()=>{ctx.cores=new Set(nums);changed();};choices.append(button);
    }
    if(selectionAvailable())panel.append(choices,boxes);
    else panel.append(make("p","CPU 拓扑不可用于选核，仅查看目标。","pa-hint"));
    const focused=document.activeElement;
    $id("pa-dialog-cancel").onclick=()=>{if(!ctx.inNative)dialog.close();};
    dialog.oncancel=e=>{if(ctx.inNative)e.preventDefault();};
    dialog.onclose=()=>{invalidatePreview(ctx);if(previewContext===ctx)previewContext=null;
      panel.hidden=results.hidden=true;submit.hidden=false;apply.hidden=true;apply.onclick=null;
      $id("pa-dialog-cancel").disabled=false;$id("pa-write-gate-hint").hidden=true;form.onsubmit=null;focused?.focus();};
    apply.onclick=()=>dispatchLocalWrite(ctx,ctx.admission,refreshButton);
    form.onsubmit=async e=>{
      e.preventDefault();
      if(ctx.busy||!previewScopeValid(ctx)||!bridgePreviewAvailable()||!ctx.cores.size)return;
      invalidatePreview(ctx);ctx.expired=false;
      const serial=++ctx.serial;
      const refs=ctx.keys.map(key=>allProcs.find(p=>p.instance_key===key&&actionable(p)));
      if(refs.some(p=>!p))return;
      const requested=[...ctx.cores].sort((a,b)=>a-b);
      const request={purpose:ctx.purpose,group_id:ctx.groupId,mode:ctx.mode,cores:requested,
        snapshot_id:ctx.snapshot,revision:ctx.revision,session_revision:ctx.session,
        targets:refs.map(({instance_key,operation_token,snapshot_version})=>({instance_key,operation_token,snapshot_version})),
        visible_instance_keys:[...new Set(visibleRows().filter(verifiedInstance).map(keyOfTarget))]};
      const displayed=new Set(request.visible_instance_keys);
      const expectedHidden=request.targets.filter(t=>!displayed.has(t.instance_key)).length;
      ctx.busy=true;refreshButton();
      results.hidden=false;results.textContent="正在读取当前设置；不会写入系统。";
      let view,retain=false;
      const deadline=Date.now()+18000; // shorter than native 20-second receipt lifetime
      try{
        const opened=await bridge().open_process_preview_view();
        view=opened?.view;
        if(serial!==ctx.serial||!previewScopeValid(ctx)){closePreviewView(view);return;}
        if(opened?.status!=="ready"||typeof view!=="string"){
          showPreviewResults(ctx,opened,refs,requested,expectedHidden);return;
        }
        ctx.view=view;
        const response=await bridge().preview_process_group_assignment(view,request);
        if(serial!==ctx.serial||!previewScopeValid(ctx))return;
        const qualified=showPreviewResults(ctx,response,refs,requested,expectedHidden);
        if(qualified?.ready&&nativeWriteAvailable(ctx.mode)&&writeMethodAvailable()&&
           !hasUncertain(ctx.keys)&&Date.now()<deadline){
          ctx.admission={token:response.preview_token,rows:refs,requested,deadline,mode:ctx.mode,
            originals:qualified.evidence.map(row=>[...row.receipt.original])};
          retain=true;
          ctx.expiry=setTimeout(()=>{
            if(previewContext===ctx&&!ctx.inNative){
              invalidatePreview(ctx);ctx.expired=true;
              refreshButton();
            }
          },Math.max(0,deadline-Date.now()));
        }
      }catch{
        if(serial===ctx.serial&&previewContext===ctx)results.textContent="无法完成读取，请重新预览。没有执行绑定。";
      }finally{
        if(!retain)closePreviewView(view);
        if(serial===ctx.serial&&previewContext===ctx){ctx.busy=false;if(!retain)ctx.view=null;refreshButton();}
      }
    };
    dialog.showModal();refreshButton();$id("pa-dialog-cancel").focus();
  }
  function openRestoreCheck() {
    pruneSelection();
    const row=selectedRows()[0];
    if(selectedRows().length!==1||!canMove()||!restoreReadAvailable()||
       !(nativeWriteAvailable("affinity")||nativeWriteAvailable("cpuset")))return;
    const dialog=$id("pa-group-dialog"),form=$id("pa-group-form"),submit=$id("pa-dialog-submit"),
      apply=$id("pa-apply-result"),result=$id("pa-preview-results"),panel=$id("pa-preview-config");
    if(dialog.open)return;
    const ctx={purpose:"selected",groupId:state.group==="all"?null:state.group,keys:[row.instance_key],
      applicationKeys:new Map([[row.instance_key,row.application_key]]),snapshot:arch?.snapshot_id,revision:configRevision,session:sessionRevision,generation:pollGeneration,
      mode:"cpuset",serial:0,view:null,busy:false,stale:false,admission:null,inNative:false};
    const focused=document.activeElement;
    previewContext=ctx;
    $id("pa-dialog-title").textContent="核对恢复 · "+row.name+" · PID "+row.pid;
    $id("pa-dialog-description").textContent="只读取本次运行中的首次原设置、最后核对值和当前实际值。恢复不会删除分组或结束进程。";
    $id("pa-name-field").hidden=true;$id("pa-dialog-error").textContent="";
    panel.hidden=true;result.hidden=false;result.textContent="正在读取本机恢复候选…";
    submit.hidden=false;submit.textContent="重新读取恢复候选";submit.classList.remove("danger");
    apply.hidden=false;apply.textContent="恢复此进程（本机确认）";
    function refreshControls(){
      submit.disabled=ctx.busy||!previewScopeValid(ctx)||!restoreReadAvailable();
      apply.disabled=ctx.busy||!ctx.admission||!previewScopeValid(ctx)||!nativeWriteAvailable(ctx.mode)||
        !restoreReadAvailable()||hasUncertain(ctx.keys)||Date.now()>=ctx.admission.deadline;
      $id("pa-dialog-cancel").disabled=!!ctx.inNative;
      $id("pa-write-gate-hint").hidden=false;
      $id("pa-write-gate-hint").textContent=hasUncertain(ctx.keys)?"上次结果待核对，本次仅允许读取。":
        ctx.expired?"本次恢复候选已过期，请重新读取。":
        apply.disabled?"尚未取得当前值与最后核对值一致的可恢复记录。":"本机确认后只恢复此实例。";
    }
    async function readCandidate(){
      if(ctx.busy||!restoreReadAvailable()||!previewScopeValid(ctx))return;
      invalidatePreview(ctx);ctx.expired=false;
      const serial=++ctx.serial;
      const found=allProcs.find(p=>p.instance_key===row.instance_key&&actionable(p));
      if(!found)return;
      const target={operation_token:found.operation_token,snapshot_version:found.snapshot_version};
      const deadline=Date.now()+18000;
      ctx.busy=true;refreshControls();result.textContent="正在读取当前状态及私有恢复记录…";
      let view,retain=false;
      try{
        const opened=await bridge().open_process_preview_view();view=opened?.view;
        if(serial!==ctx.serial||!previewScopeValid(ctx))return;
        if(opened?.status!=="ready"||typeof view!=="string"){
          result.textContent=previewReasons[opened?.reason]||"本机读取范围不可用。";
          return;
        }
        ctx.view=view;
        const response=await bridge().read_process_group_restore_candidate_locally(view,target);
        if(serial!==ctx.serial||!previewScopeValid(ctx))return;
        const qualified=receipts?.restoreCandidate(response,found);
        if(response?.status==="unknown"&&response.instance_key===found.instance_key&&
           response.pid===found.pid&&response.creation_time===found.creation_time)uncertainWrites.add(found.instance_key);
        const mode=response?.mode==="cpu_sets"?"cpuset":response?.mode;
        result.replaceChildren();
        if(mode==="cpuset"||mode==="affinity"){
          if(response.instance_key===found.instance_key&&response.pid===found.pid&&response.creation_time===found.creation_time){
            result.append(make("p","首次原设置："+displaySet(response.first_original,mode)),
              make("p","最后核对值："+displaySet(response.last_verified,mode)),
              make("p","系统当前："+displaySet(response.current,mode)));
          }
        }
        result.append(make("p",qualified?"当前值与最后核对值一致，可以申请本机恢复确认。":
          (writeReasons[response?.reason]||"没有可核对的恢复记录")+"。"),
          make("p","仅本次读取 · "+new Date().toLocaleTimeString("zh-CN",{hour12:false}),"pa-hint"));
        if(qualified&&nativeWriteAvailable(qualified.mode)&&!hasUncertain(ctx.keys)&&Date.now()<deadline){
          ctx.mode=qualified.mode;ctx.admission={row:found,target,requested:qualified.first,last:qualified.last,deadline};
          retain=true;ctx.expiry=setTimeout(()=>{if(previewContext===ctx&&!ctx.inNative){invalidatePreview(ctx);ctx.expired=true;refreshControls();}},
            Math.max(0,deadline-Date.now()));
        }
      }catch{if(serial===ctx.serial&&previewContext===ctx)result.textContent="无法读取恢复记录，不会执行恢复。";}
      finally{
        if(!retain)closePreviewView(view);
        if(serial===ctx.serial&&previewContext===ctx){ctx.busy=false;if(!retain)ctx.view=null;refreshControls();}
      }
    }
    $id("pa-dialog-cancel").onclick=()=>{if(!ctx.inNative)dialog.close();};
    dialog.oncancel=e=>{if(ctx.inNative)e.preventDefault();};
    dialog.onclose=()=>{invalidatePreview(ctx);if(previewContext===ctx)previewContext=null;
      result.hidden=true;apply.hidden=true;apply.onclick=null;$id("pa-dialog-cancel").disabled=false;
      $id("pa-write-gate-hint").hidden=true;form.onsubmit=null;focused?.focus();};
    form.onsubmit=e=>{e.preventDefault();void readCandidate();};
    apply.onclick=async()=>{
      const admission=ctx.admission,view=ctx.view;
      if(admission&&Date.now()>=admission.deadline){
        invalidatePreview(ctx);ctx.expired=true;refreshControls();return;
      }
      if(ctx.busy||!admission||!view||!previewScopeValid(ctx)||!restoreReadAvailable()||
         !nativeWriteAvailable(ctx.mode)||hasUncertain(ctx.keys))return;
      expireAdmission(ctx);ctx.busy=ctx.inNative=true;uncertainWrites.add(row.instance_key);
      refreshControls();result.textContent="等待本机确认并读回恢复后的实际设置…";
      let response;
      try{response=await bridge().restore_process_group_instance_locally(view,admission.target);}catch{}
      finally{
        closePreviewView(view);ctx.view=null;ctx.busy=ctx.inNative=false;
        renderWriteOutcome(ctx,response,[admission.row],admission.requested,ctx.mode,"restore",[admission.last]);
        if(previewContext===ctx)refreshControls();
      }
    };
    dialog.showModal();refreshControls();$id("pa-dialog-cancel").focus();void readCandidate();
  }
  function openUncertainRecheck() {
    pruneSelection();const rows=selectedRows(),row=rows[0],api=bridge();
    if(rows.length!==1||!hasUncertain([row.instance_key])||!canMove()||!bridgePreviewAvailable()||
       typeof api?.recheck_process_group_instance_locally!=="function")return;
    const dialog=$id("pa-group-dialog"),form=$id("pa-group-form"),result=$id("pa-preview-results"),
      submit=$id("pa-dialog-submit"),apply=$id("pa-apply-result");
    if(dialog.open)return;
    const ctx={purpose:"selected",groupId:state.group==="all"?null:state.group,keys:[row.instance_key],
      applicationKeys:new Map([[row.instance_key,row.application_key]]),snapshot:arch?.snapshot_id,revision:configRevision,session:sessionRevision,generation:pollGeneration,
      mode:"cpuset",serial:0,view:null,busy:false,stale:false,admission:null,inNative:false};
    previewContext=ctx;
    const focused=document.activeElement;
    $id("pa-dialog-title").textContent="重新读取当前状态 · "+row.name+" · PID "+row.pid;
    $id("pa-dialog-description").textContent="核对未确认的操作不会重试写入，也不会授予恢复权限。";
    $id("pa-dialog-error").textContent="";$id("pa-name-field").hidden=true;
    $id("pa-preview-config").hidden=true;$id("pa-write-gate-hint").hidden=true;
    apply.hidden=true;apply.disabled=true;submit.hidden=false;submit.textContent="重新读取";result.hidden=false;
    async function read(){
      if(ctx.busy||!previewScopeValid(ctx))return;
      const found=allProcs.find(p=>p.instance_key===row.instance_key&&actionable(p));
      if(!found)return;
      invalidatePreview(ctx);
      const serial=++ctx.serial;ctx.busy=true;submit.disabled=true;result.textContent="正在读取当前实际值…";
      let view;
      try{
        const opened=await api.open_process_preview_view();view=opened?.view;
        if(serial!==ctx.serial||!previewScopeValid(ctx))return;
        if(opened?.status!=="ready"||typeof view!=="string"){result.textContent="本机读取范围不可用。";return;}
        ctx.view=view;
        const response=await api.recheck_process_group_instance_locally(view,{
          operation_token:found.operation_token,snapshot_version:found.snapshot_version});
        if(serial!==ctx.serial||!previewScopeValid(ctx))return;
        result.replaceChildren();
        const mode=response?.mode==="cpu_sets"?"cpuset":response?.mode;
        if(response?.status==="unknown"&&response.write_available===false&&response.restore_available===false&&
           response.instance_key===found.instance_key&&response.pid===found.pid&&response.creation_time===found.creation_time&&
           ["affinity","cpuset"].includes(mode)){
          result.append(make("p","首次原设置："+displaySet(response.first_original,mode)),
            make("p","请求值："+displaySet(response.requested,mode)),
            make("p","本次读取："+(response.current_status==="available"?displaySet(response.current,mode):"未能确认")),
            make("p","原操作仍未核对，不会重试或恢复。"));
        }else result.append(make("p","无法核对本次实际状态；原操作仍待确认。"));
      }catch{if(serial===ctx.serial&&previewContext===ctx)result.textContent="读取失败，仍不会重试或恢复。";}
      finally{closePreviewView(view);if(serial===ctx.serial&&previewContext===ctx){ctx.view=null;ctx.busy=false;submit.disabled=!previewScopeValid(ctx);}}
    }
    $id("pa-dialog-cancel").onclick=()=>dialog.close();dialog.oncancel=()=>{};
    dialog.onclose=()=>{invalidatePreview(ctx);if(previewContext===ctx)previewContext=null;
      result.hidden=true;form.onsubmit=null;focused?.focus();};
    form.onsubmit=e=>{e.preventDefault();void read();};
    dialog.showModal();$id("pa-dialog-cancel").focus();void read();
  }
  async function moveSelected(target) {
    if(!canMove())return;
    const rows=selectedRows();
    if(!rows.length||rows.length>128){setStatus("请选择 1–128 个已核对的实例。");return;}
    const group=groupOf(target);
    if(target!==null&&!group)return;
    if(!confirm((group?`加入“${group.name}”`:"移出分组")+`：
${rows.map(p=>p.name+" · PID "+p.pid).join("\n")}
仅改变当前运行实例的归属，不改变系统绑定。`))return;
    const targets=rows.map(({instance_key,operation_token,snapshot_version})=>({instance_key,operation_token,snapshot_version}));
    const revision=configRevision, session=sessionRevision;
    // Preserve unsaved scheme: membership mutation only changes session state.
    if(state.dirty&&!discardPendingDraft())return;
    await mutateConfig(()=>bridge().move_process_group_instances(revision,session,target,targets),"moved",
      ()=>state.sel.clear(),group?"已加入分组，尚未应用核心设置。":"已移出分组，系统绑定未改变。");
  }

  /* ---------- Events ---------- */
  $id("pa-q").oninput=e=>{state.q=e.target.value.trim().toLowerCase();renderTable();};
  initSeg($id("pa-seg-filter"),v=>{state.filter=v;renderTable();});
  $id("pa-sys-sw").onclick=()=>{state.showSys=!state.showSys;$id("pa-sys-sw").setAttribute("aria-checked",String(state.showSys));renderSide();renderTable();};
  $id("pa-ck-all").onchange=e=>{
    for(const p of visibleRows().filter(actionable))e.target.checked?state.sel.add(p.instance_key):state.sel.delete(p.instance_key);
    renderTable();
  };
  for(const th of root.querySelectorAll("thead th[data-k]"))th.onclick=()=>{
    const k=th.dataset.k;state.sort={k,dir:state.sort.k===k?-state.sort.dir:(k==="name"||k==="group"?1:-1)};renderTable();
  };
  $id("pa-bulk-clear").onclick=()=>{state.sel.clear();renderTable();};
  $id("pa-bulk-move").onchange=e=>{const value=e.target.value;e.target.value="";if(value)void moveSelected(value);};
  $id("pa-bulk-remove").onclick=()=>moveSelected(null);
  $id("pa-selected-preview").onclick=()=>previewTargets("selected",null);
  $id("pa-restore-selected").onclick=openRestoreCheck;
  $id("pa-recheck-selected").onclick=openUncertainRecheck;
  $id("pa-new-group").onclick=()=>openGroupDialog("create",null,$id("pa-new-group"));
  $id("pa-export").onclick=async()=>{
    if(!canEditConfig())return;
    try{
      const result=await bridge().export_process_groups();
      if(result?.status!=="ready"||!result.config)throw Error("export");
      const blob=new Blob([JSON.stringify(result.config,null,2)],{type:"application/json"});
      const a=document.createElement("a");a.href=URL.createObjectURL(blob);a.download="process-core-groups.json";a.click();
      setTimeout(()=>URL.revokeObjectURL(a.href),1000);
    }catch{setStatus("未能读取已保存的方案，导出失败。");}
  };
  $id("pa-import").onclick=()=>{
    if(!canEditConfig())return;
    const captured=configRevision;
    const input=make("input");input.type="file";input.accept=".json,application/json";
    input.onchange=async()=>{
      const file=input.files?.[0];if(!file)return;
      let parsed;try{if(file.size>256*1024)throw Error("size");parsed=JSON.parse(await file.text());}
      catch{setStatus("导入失败：请选择有效且大小合适的 JSON 方案文件。");return;}
      if(!canEditConfig()||captured!==configRevision){setStatus(errors.configuration_changed);return;}
      if(!confirm("导入将替换已保存方案，并清除当前运行实例的分组关联。不会改变系统设置。继续？")||!discardPendingDraft())return;
      await mutateConfig(()=>bridge().import_process_groups(captured,parsed),"saved",
        ()=>{state.group="all";state.sel.clear();},"方案已导入，核心和旧应用关联仍需重新确认。");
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

  async function readTopology(generation) {
    const api=bridge();
    // Invalidate old controls while a fresh native snapshot is pending.
    topologyReading=true;arch=null;coreUtil=[];painting=null;
    if(groups.length)renderDetail();
    else updateDetailMeta();
    try {
      const result=await api?.get_cpu_architecture?.();
      if(generation===pollGeneration)arch=validatedTopology(result);
    } catch {} finally {
      if(generation===pollGeneration)topologyReading=false;
    }
  }

  async function loadInitial(generation) {
    const api = bridge();
    // Capability reporting must not stall process metrics or draft editing.
    writeCapabilities = null;
    void readWriteCapabilities(api, generation);
    await readTopology(generation);
    if(generation!==pollGeneration)return;
    if(!state.dirty&&!pendingSaves)await refreshGroupConfig(generation);
    if(generation!==pollGeneration)return;
    renderSide();renderDetail();
  }
  function updateSideCountsInPlace() {
    const allBtn=root.querySelector('.pa-grp[data-id=all] .pa-cnt');
    if(allBtn)allBtn.textContent=processListKnown?String(allProcs.filter(p=>state.showSys||!p.system).length):"—";
    for(const g of groups){
      const count=root.querySelector(`.pa-grp[data-id="${CSS.escape(g.id)}"] .pa-cnt`);
      if(count)count.textContent=membershipKnown&&processListKnown?String(liveMembers(g.id).length):"—";
    }
  }

  function updateCoreChipsInPlace() {
    for (const chip of root.querySelectorAll(".pa-chip[data-lp]")) {
      const lp = Number(chip.dataset.lp);
      showCoreReading(chip, {group_id:Number(chip.dataset.processorGroup),processor_number:lp}, coreReading(lp));
    }
  }

  function updateTableSmart() {
    const plan=rowPlan(visibleRows()), existing=[...$id("pa-tbody").children];
    pruneSelection();
    const same=existing.length===plan.length&&existing.every((tr,i)=>tr.dataset.rowKey===plan[i].key&&
      tr.dataset.iconIdentity===(iconKey(plan[i].kind==="app"?plan[i].children[0]:plan[i].p)||"")&&
      (plan[i].kind!=="app"||tr.dataset.children===plan[i].children.map(p=>p.instance_key).sort().join("|")));
    if(!same){renderTable();return;}
    // Keep keyboard focus, expansion and scroll position when just usage changes.
    for(let i=0;i<plan.length;i++){
      const item=plan[i], tr=existing[i];
      if(item.kind==="app"){
        metrics(tr,aggregate(item.children));
        const expand=tr.querySelector(".pa-app-expand");
        expand.querySelector(".pa-app-title").textContent=(appExpanded(item.applicationKey)?"▾ ":"▸ ")+item.children[0].name+" · "+item.children.length+" 个实例";
      }
      else metrics(tr,item.p);
      const td=tr.children[2];
      const matches=item.kind==="app"?new Set(item.children.map(memberOf)):new Set([memberOf(item.p)]);
      td.textContent=!membershipKnown?"待核对":matches.size>1?"混合":groupOf([...matches][0])?.name||"未分组";
      const rows=item.kind==="app"?item.children:[item.p];
      const ck=tr.querySelector("input"), keys=rows.filter(actionable).map(p=>p.instance_key);
      const count=keys.filter(k=>state.sel.has(k)).length;
      ck.disabled=!keys.length;ck.checked=!!keys.length&&count===keys.length;ck.indeterminate=count>0&&count<keys.length;
      // Old event closures may contain a now-stale token. Only the exact key
      // from the live row is used for selection; the current sample freezes targets.
      ck.onchange=()=>{for(const key of keys)ck.checked?state.sel.add(key):state.sel.delete(key);renderTable();};
    }
    syncHeadCheck(visibleRows());renderBulk();
  }

  async function refreshProcesses(generation) {
    if(!isPageVisible())return;
    const api=bridge(), epoch=configEpoch;
    if(!api?.list_process_metrics){showUnavailable();return;}
    try{
      const res=await api.list_process_metrics();
      if(generation!==pollGeneration||!isPageVisible())return;
      if(res?.status!=="available"||!Array.isArray(res.processes)){showUnavailable();return;}
      const seen=new Set();
      allProcs=res.processes.filter(p=>{
        if(!p.instance_key)return true;
        if(seen.has(p.instance_key))return false;
        seen.add(p.instance_key);return true;
      });
      processListKnown=true;
      if(epoch===configEpoch&&!pendingSaves){
        membershipKnown=typeof res.group_session_revision==="string"&&!!res.group_members&&typeof res.group_members==="object";
        sessionRevision=membershipKnown?res.group_session_revision:null;
        if(membershipKnown)procAssignments={...res.group_members};
      }
      const liveKeys=new Set(allProcs.filter(actionable).map(p=>p.instance_key));
      for(const key of state.sel)if(!liveKeys.has(key))state.sel.delete(key);
      if(previewContext&&!previewContext.stale&&!previewScopeValid(previewContext))
        invalidatePreview(previewContext,"实例、配置或拓扑已变化。请返回后重新预览。");
      $id("pa-empty").textContent="没有匹配的进程。可清空搜索或打开“系统进程”。";
      coreUtil=Array.isArray(res.per_core)?res.per_core:[];
      updateCoreChipsInPlace();updateSideCountsInPlace();updateTableSmart();updateDetailMeta();
      updateApplicationIcons();void requestApplicationIcons();
    }catch{if(generation===pollGeneration&&isPageVisible())showUnavailable();}
  }
  function showUnavailable() {
    allProcs=[];processListKnown=false;membershipKnown=false;sessionRevision=null;state.sel.clear();iconCache.clear();
    if(previewContext)invalidatePreview(previewContext,"实例列表无法读取。请返回后重新预览。");
    coreUtil=[];updateCoreChipsInPlace();renderTable();updateSideCountsInPlace();updateDetailMeta();
    $id("pa-empty").textContent="暂时无法读取进程列表。";
  }

  // Schedule after completion so a slow bridge cannot queue overlapping reads.
  async function syncPolling() {
    const generation = ++pollGeneration;
    iconCache.clear();updateApplicationIcons();
    endProcessPreview();
    clearTimeout(pollTimer);
    if(configLoading){configEpoch++;configLoading=false;}
    if (!isPageVisible()) {
      const dialog=$id("pa-group-dialog");
      if(dialog?.open&&!dialogBusy)dialog.close();
      return;
    }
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
  // The native confirmation dialog may blur this WebView. The backend's
  // native visibility/lease fences remain authoritative during that call.
  window.addEventListener("blur",()=>{if(!previewContext?.inNative)endProcessPreview();});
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
