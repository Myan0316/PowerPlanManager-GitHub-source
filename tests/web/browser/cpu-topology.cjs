// Real Chromium + mocked desktop bridge only; no topology or Windows writes.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function fixture() {
  const payload = {
    schema_version: 1,
    source: "windows.get_logical_processor_information_ex",
    status: "available", reason: null, physical_core_count: 3, logical_processor_count: 4,
    smt_active: true, ccd: {status:"unknown", reason:"not_proven"},
    core_type: {status:"unknown", reason:"not_proven"},
    groups: [
      {group_id:0, logical_processor_count:2, processor_numbers:[0, 63]},
      {group_id:1, logical_processor_count:2, processor_numbers:[0, 7]},
    ],
    cores: [
      {core_index:0, smt:true, efficiency_class:100, logical_processors:[
        {group_id:0, processor_number:0}, {group_id:0, processor_number:63}]},
      {core_index:1, smt:false, efficiency_class:101, logical_processors:[{group_id:1, processor_number:0}]},
      {core_index:2, smt:false, efficiency_class:102, logical_processors:[{group_id:1, processor_number:7}]},
    ],
  };
  const state = window.fixture = {calls:[], operations:[], behavior:"available", pending:[], savedTopology:payload};
  window.pywebview = {api:{
    operation: async (action, options) => {
      state.operations.push([action, options]);
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value:{Mode:"Light", Accent:"Ocean", Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    get_cpu_topology: async (...args) => {
      state.calls.push(args);
      if (state.behavior === "deferred") return new Promise(resolve => {
        state.pending.push(() => resolve(payload));
      });
      if (state.behavior === "rejected") throw Error("private exception not for display");
      if (state.behavior === "malformed") return {...payload, cores:[null, null, null]};
      return state.behavior === "available" ? structuredClone(payload)
        : {...payload, status:"unavailable", reason:state.behavior, groups:[], cores:[],
          physical_core_count:null, logical_processor_count:null, smt_active:null};
    },
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:375,height:520}});
    page.setDefaultTimeout(4000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.clock.install();
    await page.addInitScript(fixture);
    await page.goto(url);
    const more = page.getByRole("button", {name:"工具", exact:true});
    const entry = page.getByRole("button", {name:"CPU 拓扑", exact:true});
    const modal = page.getByRole("dialog", {name:"CPU 拓扑"});
    const heading = modal.getByRole("heading", {name:"CPU 拓扑"});
    const reload = modal.getByRole("button", {name:"重新读取"});
    const result = page.locator("#cpu-topology-result");
    const status = modal.getByRole("status");
    const expectStatus = async (message) => status.getByText(message, {exact:true}).waitFor();
    const calls = () => page.evaluate(() => window.fixture.calls);
    const behavior = value => page.evaluate(v => { window.fixture.behavior = v; }, value);
    const open = async () => {
      await more.focus();
      await page.keyboard.press("Enter");
      await entry.focus();
      await page.keyboard.press("Enter");
      await modal.waitFor();
      assert.equal(await heading.evaluate(element => element === document.activeElement), true);
    };
    const expectCleared = async () => {
      assert.equal(await result.isHidden(), true);
      assert.equal(await result.textContent(), "");
    };

    assert.equal(await more.isHidden(), true);
    assert.equal(await entry.isHidden(), true);
    // A hidden professional tool cannot be opened programmatically in normal mode.
    await page.evaluate(() => document.getElementById("show-cpu-topology").click());
    assert.deepEqual(await calls(), []);
    await page.getByRole("button", {name:"专业模式"}).click();
    await page.getByRole("navigation", {name:"专业模式导航"}).getByRole("button", {name:"电源计划"}).click();
    await page.getByRole("button", {name:"计划与工具"}).click();
    await open();
    await expectStatus("已读取 CPU 拓扑。");
    assert.deepEqual(await calls(), [[]]);
    assert.match(await result.innerText(), /3 个核心 · 4 个逻辑处理器 · 2 个处理器组/);
    assert.match(await result.innerText(), /SMT：存在多线程核心/);
    assert.match(await result.innerText(), /CCD：未知 · P\/E 核心类型：未知/);
    assert.doesNotMatch(await result.textContent(), /100|101|102/);
    assert.equal(await modal.getByRole("checkbox").count(), 0);
    assert.deepEqual(await modal.getByRole("button").allTextContents(), ["关闭", "重新读取"]);

    const groups = result.locator("details");
    for (const i of [0, 1]) {
      const group = groups.nth(i);
      const expander = group.locator("summary");
      assert.match(await expander.innerText(), new RegExp("处理器组 " + i));
      await expander.focus();
      await page.keyboard.press("Space");
      assert.equal(await group.evaluate(element => element.open), true);
      await group.getByText(i === 0 ? "核心 0：逻辑处理器 0、63" : "核心 1：逻辑处理器 0", {exact:true}).waitFor();
    }
    assert.equal(await modal.evaluate(element => {
      const rect = element.getBoundingClientRect();
      return rect.left >= 0 && rect.right <= innerWidth && element.scrollWidth <= element.clientWidth;
    }), true);
    await page.clock.fastForward(6000);
    assert.deepEqual(await calls(), [[]]);

    await behavior("deferred");
    await reload.click();
    await expectStatus("正在读取 CPU 拓扑…");
    await expectCleared();
    await page.keyboard.press("Escape");
    await modal.waitFor({state:"hidden"});
    await page.waitForFunction(() => document.activeElement.id === "more-tools");
    await behavior("invalid_topology");
    await open();
    await expectStatus("Windows 返回的拓扑不完整或不一致，未显示结果。");
    await page.evaluate(() => window.fixture.pending.shift()());
    await expectCleared();
    await expectStatus("Windows 返回的拓扑不完整或不一致，未显示结果。");
    await behavior("deferred");
    await reload.click();
    await expectStatus("正在读取 CPU 拓扑…");
    // Reopen in the same task before HTML dispatches the old close event.
    await page.evaluate(() => {
      window.fixture.behavior = "invalid_topology";
      document.getElementById("cpu-topology-dialog").close();
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-cpu-topology").click();
    });
    await expectStatus("Windows 返回的拓扑不完整或不一致，未显示结果。");
    await page.evaluate(() => window.fixture.pending.shift()());
    await expectCleared();
    await expectStatus("Windows 返回的拓扑不完整或不一致，未显示结果。");
    for (const [mode, message] of [
      ["unsupported_process_width", "当前程序不是 64 位，无法可靠读取处理器组。"],
      ["rejected", "暂时无法读取 CPU 拓扑，请重新读取。"],
      ["malformed", "暂时无法读取 CPU 拓扑，请重新读取。"],
    ]) {
      await behavior(mode);
      await reload.click();
      await expectStatus(message);
      await expectCleared();
    }
    assert.doesNotMatch(await modal.innerText(), /private exception/);
    assert.deepEqual(await calls(), [[], [], [], [], [], [], [], []]);
    await page.evaluate(() => { delete window.pywebview.api.get_cpu_topology; });
    await reload.click();
    await expectStatus("当前桌面连接不支持读取 CPU 拓扑。");
    await expectCleared();
    assert.deepEqual(await calls(), [[], [], [], [], [], [], [], []]);
    await page.keyboard.press("Escape");
    await modal.waitFor({state:"hidden"});
    await page.evaluate(() => {
      window.fixture.behavior = "available";
      window.fixture.checks = [];
      window.fixture.checkResolvers = [];
      window.fixture.coordinateTopologyReads = 0;
      window.pywebview.api.get_cpu_topology = async () => {
        window.fixture.coordinateTopologyReads++;
        return window.fixture.savedTopology;
      };
      window.pywebview.api.preview_cpu_coordinates = (shown, selected) => {
        window.fixture.checks.push([shown, selected]);
        return new Promise(resolve => window.fixture.checkResolvers.push(resolve));
      };
    });
    await open();
    const check = modal.getByRole("button", {name:"核对所选逻辑处理器"});
    const box = group => modal.getByRole("checkbox", {name:`组 ${group} · 逻辑处理器 0`});
    const checkStatus = modal.locator("#cpu-coordinate-status");
    const expand = async () => {
      await groups.nth(0).locator("summary").click();
      await groups.nth(1).locator("summary").click();
    };
    const resolveCheck = (index, response) => page.evaluate(([i, value]) => window.fixture.checkResolvers[i](value),
                                                           [index, response]);
    await expectStatus("已读取 CPU 拓扑。");
    await expand();
    assert.equal(await check.isDisabled(), true);
    await box(0).focus();
    await page.keyboard.press("Space");
    await box(1).focus();
    await page.keyboard.press("Space");
    assert.equal(await page.evaluate(() => window.fixture.checks.length), 0);
    assert.equal(await page.evaluate(() => window.fixture.coordinateTopologyReads), 1);
    await check.focus();
    await page.keyboard.press("Enter");
    assert.deepEqual(await page.evaluate(() => window.fixture.checks[0][1]), [[0,0],[1,0]]);
    await box(0).uncheck();
    await check.click();
    assert.deepEqual(await page.evaluate(() => window.fixture.checks[1][1]), [[1,0]]);
    await resolveCheck(1, {status:"verified", count:1});
    await checkStatus.getByText("已核对 1 个当前可见的逻辑处理器。未分配给任何程序。").waitFor();
    await resolveCheck(0, {status:"unverified", reason:"topology_changed"});
    assert.match(await checkStatus.textContent(), /已核对 1 个/);
    await check.click();
    await page.evaluate(() => {
      document.getElementById("cpu-topology-dialog").close();
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-cpu-topology").click();
    });
    await expectStatus("已读取 CPU 拓扑。");
    await resolveCheck(2, {status:"verified", count:1});
    assert.equal(await checkStatus.textContent(), "");
    await expand();
    await box(0).check();
    await check.click();
    await resolveCheck(3, {status:"unverified", reason:"topology_changed"});
    await checkStatus.getByText("无法核对选择，请重新读取拓扑并选择。").waitFor();
    assert.equal(await box(0).isDisabled(), true);
    assert.equal(await check.isDisabled(), true);
    assert.equal(await modal.evaluate(element => element.scrollWidth <= element.clientWidth), true);
    await page.clock.fastForward(6000);
    assert.equal(await page.evaluate(() => window.fixture.checks.length), 4);
    assert.equal(await page.evaluate(() => window.fixture.coordinateTopologyReads), 2);
    await page.keyboard.press("Escape");
    await modal.waitFor({state:"hidden"});
    await page.evaluate(() => {
      const audit = window.priorityAudit = {lists:0, reads:[], closes:[], pending:[], tickets:0, cancelled:[],
                                            setReads:[], setPending:[]};
      window.pywebview.api.prepare_priority_scan = async () => ({status:"ready", ticket:`ticket${++audit.tickets}`});
      window.pywebview.api.cancel_priority_scan = async ticket => { audit.cancelled.push(ticket); };
      window.pywebview.api.list_priority_apps = async () => ({status:"ready", view:`view${++audit.lists}`, limit:32,
        choices:[{index:0, name:"same.exe", title:"窗口 A", readable:true},
                 {index:1, name:"same.exe", title:"窗口 A", readable:true},
                 {index:2, name:"protected.exe", title:"受保护窗口", readable:false}]});
      window.pywebview.api.read_app_priority = (...args) => new Promise(resolve => {
        audit.reads.push(args);
        audit.pending.push(resolve);
      });
      window.pywebview.api.read_app_default_cpu_sets = (...args) => new Promise((resolve, reject) => {
        audit.setReads.push(args);
        audit.setPending.push({resolve, reject});
      });
      window.pywebview.api.close_priority_view = async view => { audit.closes.push(view); };
    });
    const priorityPanel = page.getByRole("dialog", {name:"应用进程信息"});
    const priorityEntry = page.getByRole("button", {name:"应用进程信息",exact:true});
    const priorityList = priorityPanel.getByRole("combobox");
    const priorityRead = priorityPanel.getByRole("button", {name:"读取当前优先级"});
    const setRead = priorityPanel.getByRole("button", {name:"读取默认 CPU Set"});
    const priorityStatus = priorityPanel.getByRole("status");
    await more.focus();
    await page.keyboard.press("Enter");
    await priorityEntry.focus();
    await page.keyboard.press("Enter");
    await priorityStatus.getByText("选择窗口后，再点击读取。").waitFor();
    assert.deepEqual((await priorityList.getByRole("option").allTextContents()).slice(1, 3),
                     ["1. 窗口 A (same.exe)", "2. 窗口 A (same.exe)"]);
    assert.ok(await priorityList.getByRole("option", {name:/受保护窗口/}).isDisabled());
    await priorityList.selectOption("0");
    assert.equal(await page.evaluate(() => priorityAudit.reads.length), 0);
    await priorityRead.focus();
    await page.keyboard.press("Enter");
    await priorityList.selectOption("1");
    await priorityRead.click();
    assert.deepEqual(await page.evaluate(() => priorityAudit.reads), [["view1", 0], ["view1", 1]]);
    await page.evaluate(() => priorityAudit.pending[1]({status:"available", priority:"normal"}));
    await priorityStatus.getByText("当前进程优先级：正常。").waitFor();
    await page.evaluate(() => priorityAudit.pending[0]({status:"available", priority:"high"}));
    assert.match(await priorityStatus.textContent(), /正常/);
    await priorityRead.click();
    await page.evaluate(() => priorityAudit.pending[2]({status:"unavailable"}));
    await priorityStatus.getByText("优先级未知。窗口可能已关闭或无法读取，请重新扫描。").waitFor();
    await priorityRead.click();
    await page.evaluate(() => {
      document.getElementById("app-priority-dialog").close();
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-app-priority").click();
    });
    await priorityStatus.getByText("选择窗口后，再点击读取。").waitFor();
    await page.evaluate(() => priorityAudit.pending[3]({status:"available", priority:"high"}));
    assert.doesNotMatch(await priorityStatus.textContent(), /优先级：高/);
    assert.match(await priorityPanel.textContent(), /不是硬锁/);
    assert.equal(await setRead.isDisabled(), true);
    await priorityList.selectOption("0");
    assert.deepEqual(await page.evaluate(() => priorityAudit.setReads), []);
    await setRead.focus();
    await page.keyboard.press("Enter");
    await priorityList.selectOption("1");
    await setRead.click();
    assert.deepEqual(await page.evaluate(() => priorityAudit.setReads), [["view2", 0], ["view2", 1]]);
    await page.evaluate(() => priorityAudit.setPending[1].resolve({status:"available", selection:"selected", coordinates:[
      {group_id:0, processor_number:4}, {group_id:1, processor_number:4}]}));
    await priorityStatus.getByText(/组 0 · 逻辑处理器 4；组 1 · 逻辑处理器 4/).waitFor();
    await page.evaluate(() => priorityAudit.setPending[0].resolve({status:"available", selection:"unselected", coordinates:[]}));
    assert.match(await priorityStatus.textContent(), /组 1 · 逻辑处理器 4/);
    await setRead.click();
    await page.evaluate(() => priorityAudit.setPending[2].resolve({status:"available", selection:"unselected", coordinates:[]}));
    await priorityStatus.getByText("此进程未设置默认 CPU Set。").waitFor();
    await setRead.click();
    await page.evaluate(() => priorityAudit.setPending[3].resolve({status:"unavailable"}));
    await priorityStatus.getByText(/默认 CPU Set 未知/).waitFor();
    await setRead.click();
    await page.evaluate(() => priorityAudit.setPending[4].reject(new Error("unavailable")));
    await priorityStatus.getByText(/默认 CPU Set 未知/).waitFor();
    await setRead.click();
    await page.evaluate(() => priorityAudit.setPending[5].resolve({status:"available", selection:"selected", coordinates:[
      {group_id:0, processor_number:4}, {group_id:0, processor_number:4}]}));
    await priorityStatus.getByText(/默认 CPU Set 未知/).waitFor();
    await page.clock.fastForward(6000);
    assert.equal(await page.evaluate(() => priorityAudit.reads.length), 4);
    assert.equal(await page.evaluate(() => priorityAudit.setReads.length), 6);
    assert.equal(await priorityPanel.evaluate(element => element.scrollWidth <= element.clientWidth), true);
    await setRead.click();
    await page.keyboard.press("Escape");
    await priorityPanel.waitFor({state:"hidden"});
    await page.evaluate(() => priorityAudit.setPending[6].resolve({status:"available", selection:"unselected", coordinates:[]}));
    await page.waitForFunction(() => priorityAudit.closes.length === 2);
    assert.equal(await page.locator("#app-priority-status").textContent(), "");
    assert.deepEqual(await page.evaluate(() => priorityAudit.closes), ["view1", "view2"]);
    // A is issued but held before entering the host. Reopen B first in the
    // renderer; B must not enter the host while A is still outstanding.
    await page.evaluate(() => {
      const audit = window.priorityAudit;
      const listApps = window.pywebview.api.list_priority_apps;
      audit.attempts = 0;
      window.pywebview.api.list_priority_apps = () => {
        audit.attempts++;
        if (audit.attempts === 1) return new Promise(resolve => { audit.enterA = () => listApps().then(resolve); });
        return listApps();
      };
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-app-priority").click();
    });
    await page.waitForFunction(() => priorityAudit.attempts === 1);
    await page.evaluate(() => {
      document.getElementById("app-priority-dialog").close();
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-app-priority").click();
    });
    await priorityStatus.getByText(/等待上次扫描结束/).waitFor();
    await page.clock.fastForward(61_000);
    assert.deepEqual(await page.evaluate(() => [priorityAudit.attempts, priorityAudit.lists]), [1, 2]);
    await page.evaluate(() => priorityAudit.enterA());
    await priorityStatus.getByText("选择窗口后，再点击读取。").waitFor();
    await priorityList.selectOption("0");
    await priorityRead.click();
    assert.deepEqual(await page.evaluate(() => priorityAudit.reads.at(-1)), ["view4", 0]);
    await page.evaluate(() => priorityAudit.pending[4]({status:"available", priority:"normal"}));
    await priorityStatus.getByText("当前进程优先级：正常。").waitFor();
    await page.evaluate(() => window.desktopEvent({type:"visibility", visible:false}));
    await priorityPanel.waitFor({state:"hidden"});
    await page.waitForFunction(() => priorityAudit.closes.includes("view4"));
    // A write-free native scan might arrive after the bridge reports failure.
    // Reopening must not dispatch another prepare or scan on this renderer.
    await page.evaluate(() => {
      window.desktopVisible = true;
      const audit = window.priorityAudit, old = window.pywebview.api.list_priority_apps;
      window.pywebview.api.list_priority_apps = ticket => {
        audit.enterRejected = () => old(ticket);
        return Promise.reject(new Error("lost scan reply"));
      };
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-app-priority").click();
    });
    await priorityStatus.getByText(/无法确认上次操作已结束/).waitFor();
    const tickets = await page.evaluate(() => priorityAudit.tickets);
    await page.evaluate(() => {
      document.getElementById("app-priority-dialog").close();
      document.getElementById("tools-menu").showModal();
      document.getElementById("show-app-priority").click();
      return priorityAudit.enterRejected();
    });
    await priorityStatus.getByText(/无法确认上次操作已结束/).waitFor();
    assert.equal(await priorityPanel.getByRole("button", {name:"重新扫描窗口"}).isDisabled(), true);
    assert.equal(await page.evaluate(() => priorityAudit.tickets), tickets);
    assert.ok(await page.evaluate(() => priorityAudit.cancelled.includes(`ticket${priorityAudit.tickets}`)));
    assert.deepEqual(await page.evaluate(() => window.fixture.operations.map(item => item[0])), ["appearance"]);
    assert.deepEqual(errors, []);
    const direct = await browser.newPage({viewport:{width:420,height:460}});
    await direct.addInitScript(fixture);
    await direct.goto(url);
    await direct.getByRole("button", {name:"专业模式"}).click();
    await direct.getByRole("navigation", {name:"专业模式导航"}).getByRole("button", {name:"进程工具"}).click();
    assert.deepEqual(await direct.evaluate(() => fixture.calls), []);
    const directTopology = direct.getByRole("button", {name:"查看 CPU 拓扑"});
    await directTopology.focus();
    await direct.keyboard.press("Enter");
    await direct.getByText("已读取 CPU 拓扑。", {exact:true}).waitFor();
    await direct.keyboard.press("Escape");
    await direct.waitForFunction(() => document.activeElement.id === "process-cpu-topology");
    assert.deepEqual(await direct.evaluate(() => fixture.calls), [[]]);
    await direct.evaluate(() => {
      fixture.priority = [];
      fixture.priorityCloseRequests = [];
      window.pywebview.api.prepare_priority_scan = async () => {
        fixture.priority.push("prepare");
        return {status:"ready",ticket:"direct-ticket"};
      };
      window.pywebview.api.list_priority_apps = async ticket => {
        fixture.priority.push(ticket);
        return {status:"ready",view:"direct-view",choices:[{index:0, name:"app.exe", title:"测试应用", readable:true}]};
      };
      window.pywebview.api.close_priority_view = async view => {
        fixture.priorityCloseRequests.push(view);
        await new Promise(resolve => { fixture.releasePriorityClose = resolve; });
        fixture.priority.push(view);
        return {status:"closed"};
      };
    });
    await direct.getByRole("button", {name:"读取应用进程信息"}).click();
    await direct.getByRole("option", {name:/测试应用/}).waitFor({state:"attached"});
    await direct.keyboard.press("Escape");
    await direct.getByRole("dialog", {name:"应用进程信息"}).waitFor({state:"hidden"});
    // DOM focus can return before the queued dialog close has crossed the
    // bridge. Wait for the exact native request, then allow its reply.
    await direct.waitForFunction(() => typeof fixture.releasePriorityClose === "function", null, {timeout:4000});
    assert.deepEqual(await direct.evaluate(() => fixture.priorityCloseRequests), ["direct-view"]);
    assert.deepEqual(await direct.evaluate(() => fixture.priority), ["prepare","direct-ticket"]);
    await direct.evaluate(() => fixture.releasePriorityClose());
    await direct.waitForFunction(() => fixture.priority.includes("direct-view"), null, {timeout:4000});
    await direct.waitForFunction(() => document.activeElement.id === "process-app-priority");
    assert.deepEqual(await direct.evaluate(() => fixture.priority), ["prepare","direct-ticket","direct-view"]);
    assert.deepEqual(await direct.evaluate(() => fixture.priorityCloseRequests), ["direct-view"]);
    assert.deepEqual(await direct.evaluate(() => fixture.operations.map(item => item[0])), ["appearance"]);
    await direct.close();
    console.log("Read-only CPU topology UI: keyboard, narrow layout, multi-group, unknown labels, reload and stale/failure checks passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
