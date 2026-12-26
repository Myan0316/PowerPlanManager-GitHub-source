// Use the normal desktop HTML entry point with a mocked bridge; no OS writes.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function makeTopology(kind, sectionSizes, {multiGroup=false, smt=true, snapshot=kind, confirmed=true} = {}) {
  const total = sectionSizes.reduce((a,b)=>a+b,0);
  let index = 0;
  const sections = sectionSizes.map((size, i) => {
    const cores = Array.from({length:size}, () => {
      const n = index++;
      const group_id = multiGroup ? i : 0;
      const processor_number = multiGroup ? n-sectionSizes.slice(0,i).reduce((a,b)=>a+b,0) : n;
      const logical_processors = [{group_id,processor_number}];
      if (smt) logical_processors.push({group_id,processor_number:processor_number+total});
      return {core_index:n,smt,logical_processors,processors:multiGroup?[]:logical_processors.map(p=>p.processor_number)};
    });
    const label = {ccx:"CCX",ccd:"CCD",l3_cache:"L3 缓存组",physical_core:"全部核心",efficiency_class:"效率类别"}[kind];
    return {id:`${kind}:${i}`, label:label+" "+i, short_label:label+" "+i,
      partition_kind:kind,status:"confirmed",evidence:["windows","builtin_model_specification"],cores,
      logical_processors:cores.flatMap(c=>c.logical_processors)};
  });
  return {schema_version:2,status:"available", snapshot_id:snapshot,
    vendor:kind==="efficiency_class"?"intel":"amd",
    brand:kind==="ccx"?"AMD Ryzen 7 4800H":"测试处理器",
    layout_kind:{ccx:"amd_ccx",ccd:"amd_multi_ccd",l3_cache:"l3_domains",
      physical_core:"uniform",efficiency_class:"efficiency_classes"}[kind],
    classification_status:confirmed?"confirmed":"partial",
    selection_scope:multiGroup?"read_only":"group0",processor_groups:multiGroup?[0,1]:[0],
    sections, logical_count:total*(smt?2:1),physical_count:total, smt_active:smt,
    relationships:{[kind]:{status:confirmed?"confirmed":"unknown",sections}}};
}

function installBridge(topology) {
  const state = window.processDraftTest = {writes: [], saves: [], topology, saveResult: {saved: false}};
  window.pywebview = {api: {
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "pro"}};
    },
    plan_overview: async () => ({status: "ready", plans: [{
      id: "00000000-0000-4000-8000-000000000001", name: "测试计划", active: true,
    }]}),
    get_cpu_architecture: async () => state.topology,
    list_process_metrics: async () => ({status: "available", processes: [
      {name: "same.exe", pid: 123, cpu: 5, memory_mb: 100, threads: 4},
      {name: "same.exe", pid: 234, cpu: 4, memory_mb: 120, threads: 5},
      {name: "unread.exe", pid: 345, cpu: state.unreadCPU ?? null, memory_mb: state.unreadMem ?? null, threads: null},
      {name: "zero.exe", pid: 456, cpu: 0, memory_mb: 0, threads: 0},
    ],per_core:state.perCore ?? []}),
    get_process_group_write_capabilities: async () => ({
      affinity: "read_only", cpuset: "read_only", reason: "instance_confirmation_required",
    }),
    load_process_groups: async () => ({
      optimizing: true, assignments: {"same.exe": "test"},
      groups: [{id: "test", name: "测试分组", mode: "affinity", prio: "normal", cores: [0],
        topology_snapshot_id: topology.snapshot_id}],
    }),
    apply_process_group_rules: async targets => { state.writes.push(targets); return {applied: 2}; },
    save_process_groups: async draft => {
      state.saves.push(draft);
      return state.saveResult;
    },
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath: process.env.PPM_CHROMIUM_BINARY}
    : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 1000, height: 750}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(installBridge, makeTopology("physical_core",[1],{snapshot:"initial"}));
    await page.goto(url);
    const nav = page.getByRole("navigation", {name: "专业模式导航"});
    await nav.getByRole("button", {name: "进程工具", exact: true}).click();
    await page.getByText("PID 123", {exact: true}).waitFor();
    await page.getByText("PID 234", {exact: true}).waitFor();
    const chooseGroup = page.locator(".pa-grp[data-id=test]");
    await chooseGroup.click();
    const detail = page.locator("#pa-detail");
    const apply = detail.getByRole("button", {name: "应用到此分组"});
    const save = detail.getByRole("button", {name: "保存分组方案"});
    const hint = detail.locator("#pa-write-hint");
    const status = detail.getByRole("status");
    assert.equal(await apply.isDisabled(), true);
    assert.match(await hint.innerText(), /^硬绑定：当前版本仅支持预览和保存此方案/);
    await detail.getByRole("button", {name: "软偏好（推荐）"}).click();
    assert.equal(await apply.isDisabled(), true);
    assert.match(await hint.innerText(), /^软偏好：当前版本仅支持预览和保存此方案/);
    await apply.evaluate(button => button.click());
    await save.click();
    await status.getByText(/未能确认分组方案已保存/).waitFor();
    assert.equal(await detail.locator("#pa-dirty").isVisible(), true);
    await page.evaluate(() => { processDraftTest.saveResult = {saved: true}; });
    await save.click();
    await status.getByText("已保存分组方案，未修改系统设置。", {exact: true}).waitFor();
    assert.equal(await detail.locator("#pa-dirty").isHidden(), true);
    assert.deepEqual(await page.evaluate(() => processDraftTest.saves.map(draft => draft.groups[0])), [
      {id: "test", name: "测试分组", mode: "cpuset", prio: "normal", cores: [0], topology_snapshot_id:"initial"},
      {id: "test", name: "测试分组", mode: "cpuset", prio: "normal", cores: [0], topology_snapshot_id:"initial"},
    ]);
    await page.evaluate(() => { delete window.pywebview.api.get_process_group_write_capabilities; });
    await nav.getByRole("button", {name: "概览", exact: true}).click();
    await nav.getByRole("button", {name: "进程工具", exact: true}).click();
    await hint.getByText(/无法确认写入能力，不会应用到进程/).waitFor();
    assert.equal(await apply.isDisabled(), true);

    const firstChip = detail.locator("[data-lp='0']");
    const secondChip = detail.locator("[data-lp='1']");
    assert.equal(await firstChip.locator(".pa-chip-unknown").isVisible(),true);
    await page.evaluate(()=>{processDraftTest.perCore=[null,0];});
    await page.waitForFunction(()=>document.querySelector('#pa-detail [data-lp="1"]').dataset.utilization==="available");
    assert.equal(await firstChip.locator(".pa-chip-unknown").isVisible(),true);
    assert.equal(await secondChip.locator(".pa-chip-unknown").isVisible(),false);
    assert.match(await secondChip.getAttribute("title"),/占用 0%/);
    // A failed save from the all-processes view must not disappear or look applied.
    await page.setViewportSize({width: 420, height: 490});
    await page.locator(".pa-grp[data-id=all]").click();
    await detail.getByText(/同名进程可能同时出现/).waitFor();
    await page.evaluate(() => { processDraftTest.saveResult = {saved: false}; });
    await page.locator("#pa-tbody tr[data-pid='123'] input[type=checkbox]").check();
    await page.locator("#pa-bulk-move").selectOption("test");
    await status.getByText(/未能确认分组方案已保存/).waitFor();
    assert.equal(await detail.locator("#pa-dirty").isVisible(), true);
    assert.equal(await save.isEnabled(), true);
    assert.deepEqual(await page.evaluate(() => processDraftTest.writes), []);
    assert.deepEqual(errors, []);
    // Actual page: distinguish unknown values from real zeros.
    const unread = page.locator("#pa-tbody tr[data-pid='345']");
    const zero = page.locator("#pa-tbody tr[data-pid='456']");
    await unread.waitFor();
    assert.deepEqual(await unread.locator("td").allTextContents().then(v=>v.slice(3,6)),["—","—","—"]);
    assert.deepEqual(await zero.locator("td").allTextContents().then(v=>v.slice(3,6)),["0","0.0%","0 MB"]);
    await page.evaluate(()=>{processDraftTest.unreadCPU=0; processDraftTest.unreadMem=0;});
    await page.waitForFunction(()=>{
      const tds = document.querySelector("#pa-tbody tr[data-pid='345']").children;
      return tds[4].textContent === "0.0%" && tds[5].textContent === "0 MB";
    });
    await page.evaluate(()=>{processDraftTest.unreadCPU=null; processDraftTest.unreadMem=null;});
    await page.waitForFunction(()=>{
      const tds = document.querySelector("#pa-tbody tr[data-pid='345']").children;
      return tds[4].textContent === "—" && tds[5].textContent === "—";
    });

    for (const [kind,size] of [["ccx",4],["ccd",8]]) {
      const cpu = makeTopology(kind,[size,size]);
      const p = await browser.newPage({viewport:{width:1040,height:760}});
      p.on("pageerror", error => errors.push(error.message));
      await p.addInitScript(installBridge,cpu);
      await p.goto(url);
      const n = p.getByRole("navigation", {name:"专业模式导航"});
      await n.getByRole("button",{name:"进程工具",exact:true}).click();
      const d = p.locator("#pa-detail");
      await d.locator(".pa-chip").first().waitFor();
      await p.locator(".pa-grp[data-id=test]").click();
      const label = kind.toUpperCase();
      const selected = ()=>d.locator(".pa-chip.on").evaluateAll(nodes=>nodes.map(n=>Number(n.dataset.lp)).sort((a,b)=>a-b));
      assert.equal(await d.locator(".pa-chip").count(),size*4);
      await d.getByRole("button",{name:label+" 0 · 每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size},(_,i)=>i));
      await d.getByRole("button",{name:label+" 1 · 每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size},(_,i)=>i+size));
      await d.getByRole("button",{name:"每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size*2},(_,i)=>i));
      assert.equal(await d.getByRole("button",{name:"应用到此分组"}).isDisabled(),true);
      if (kind === "ccx") assert.doesNotMatch(await d.innerText(),/CCD/);
      await p.evaluate(()=>{processDraftTest.saveResult={saved:true};});
      await d.getByRole("button",{name:"保存分组方案"}).click();
      await d.getByText("已保存分组方案，未修改系统设置。").waitFor();
      const saved = await p.evaluate(()=>processDraftTest.saves.at(-1));
      assert.equal(saved.groups[0].topology_snapshot_id,cpu.snapshot_id);
      // A new native snapshot cannot silently reuse a numeric selection.
      await p.evaluate(({cpu,label})=>{
        processDraftTest.oldQuick=[...document.querySelectorAll(".pa-quick button")]
          .find(b=>b.textContent===label+" 0 · 每核 1 线程");
        processDraftTest.topology=cpu;
        window.desktopEvent({type:"wake"});
      },{cpu:makeTopology("l3_cache",[size,size],{snapshot:"changed",confirmed:false}),label});
      await d.getByText("旧分组或拓扑已变化，请重新选择核心。旧配置暂时保留。").waitFor();
      await p.evaluate(()=>processDraftTest.oldQuick.click());
      assert.equal(await d.locator(".pa-chip.on").count(),0);
      assert.equal(await d.getByRole("button",{name:/L3.*每核/}).count(),0);
      await d.getByRole("button",{name:"保存分组方案"}).click();
      await d.getByText("已保存分组方案，未修改系统设置。").waitFor();
      assert.deepEqual((await p.evaluate(()=>processDraftTest.saves.at(-1))).groups[0],saved.groups[0]);
      await p.locator("#pa-new-group").click();
      await d.getByText(/尚未选择核心，至少选择/).waitFor();
      assert.equal(await d.locator(".pa-chip.on").count(),0);
      await p.waitForFunction(()=>processDraftTest.saves.at(-1)?.groups.length===2);
      assert.deepEqual((await p.evaluate(()=>processDraftTest.saves.at(-1))).groups[1].cores,[]);
      assert.deepEqual(await p.evaluate(()=>processDraftTest.writes),[]);
      await p.close();
    }
    for (const cpu of [makeTopology("physical_core",[2,2],{multiGroup:true}),
                       makeTopology("efficiency_class",[2,2],{smt:false}),
                       {...makeTopology("physical_core",[2]),selection_scope:"read_only",
                         selection_reason:"cpu_set_topology_mismatch"}]) {
      const p = await browser.newPage({viewport:{width:1040,height:760}});
      p.on("pageerror", error => errors.push(error.message));
      await p.addInitScript(installBridge,cpu);
      await p.goto(url);
      await p.getByRole("navigation",{name:"专业模式导航"}).getByRole("button",{name:"进程工具",exact:true}).click();
      const d=p.locator("#pa-detail");
      await d.locator(".pa-chip").first().waitFor();
      await p.locator(".pa-grp[data-id=test]").click();
      assert.equal(await d.locator(".pa-chip").count(),cpu.logical_count);
      if (cpu.selection_scope === "read_only") {
        assert.equal(await d.locator("button.pa-chip").count(),0);
        assert.equal(await d.locator(".pa-quick button").count(),0);
        assert.equal(await d.locator("[data-processor-group='0'][data-lp='0']").count(),1);
        if (cpu.processor_groups.includes(1)) {
          assert.equal(await d.locator("[data-processor-group='1'][data-lp='0']").count(),1);
          assert.match(await d.innerText(),/不会截断或映射到组 0/);
        } else {
          assert.match(await d.innerText(),/CPU 集合映射与拓扑无法核对/);
          assert.doesNotMatch(await d.innerText(),/其他处理器组/);
        }
      } else {
        assert.equal(await d.getByRole("button",{name:/每核 1 线程/}).count(),0);
        assert.match(await d.innerText(),/效率类别/);
        assert.doesNotMatch(await d.innerText(),/混合 P\+E/);
      }
      assert.deepEqual(await p.evaluate(()=>processDraftTest.writes),[]);
      await p.close();
    }
    assert.deepEqual(errors, []);
    console.log("Process-group guard, null/zero metrics, CCX/CCD presets, stale draft retention, multi-group read-only display, and no-SMT checks passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
