// Real Chromium with mocked Windows bridge. No writes or native access.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function fixture(affinityEnabled) {
  const state = window.priorityResultsAudit = {calls:[], pending:[], closes:[], operations:[], views:0};
  const reply = name => (...args) => new Promise(resolve => {
    state.calls.push([name, ...args]);
    state.pending.push(resolve);
  });
  window.pywebview = {api:{
    operation: async (action, options) => {
      state.operations.push([action, options]);
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value:{Mode:"Light", Accent:"Ocean", Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    prepare_priority_scan: async () => ({status:"ready", ticket:"ticket"}),
    list_priority_apps: async () => ({status:"ready", view:"view" + (++state.views), limit:32,
      manual_hard_affinity:affinityEnabled ? "local_confirmation" : "read_only",
      manual_cpu_sets:affinityEnabled ? "local_confirmation" : "read_only",
      choices:[{index:0,name:"same.exe",title:"测试窗口",readable:true},
               {index:1,name:"same.exe",title:"测试窗口",readable:true}]}),
    close_priority_view: async view => { state.closes.push(view); },
    read_app_priority: reply("priority"),
    read_app_default_cpu_sets: reply("cpu-set"),
    read_app_hard_affinity: reply("hard-mask"),
    ...(affinityEnabled ? {
      restrict_app_hard_affinity_locally: reply("restrict"),
      restore_app_hard_affinity_locally: reply("restore"),
      prepare_app_cpu_sets_locally: reply("prepare-sets"),
      set_app_cpu_sets_locally: reply("apply-sets"),
      restore_app_cpu_sets_locally: reply("restore-sets"),
      leave_app_priority_adjustment: async () => ({status:"closed"}),
    } : {}),
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:490}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture);
    await page.goto(url);
    await page.getByRole("button", {name:"专业模式"}).click();
    await page.getByRole("navigation", {name:"专业模式导航"})
      .getByRole("button", {name:"进程工具",exact:true}).click();
    const entry = page.getByRole("button", {name:"读取应用进程信息"});
    const dialog = page.getByRole("dialog", {name:"应用进程信息"});
    const select = dialog.getByRole("combobox");
    const priority = dialog.getByRole("button", {name:"读取当前优先级"});
    const sets = dialog.getByRole("button", {name:"读取默认 CPU Set"});
    const affinity = dialog.getByRole("button", {name:"读取硬亲和性"});
    const results = page.locator("#app-priority-results");
    const p = results.locator("#app-priority-result");
    const s = results.locator("#app-default-cpu-sets-result");
    const h = results.locator("#app-hard-affinity-result");
    const hardMask = {status:"available", scope:"single_group_process_mask", group_id:0,
      active_logical_processor_count:3, allowed_logical_processors:[0, 63]};
    const hiddenByHost = shown => page.evaluate(visible => {
      window.desktopVisible = visible;
      window.dispatchEvent(new CustomEvent("ppm-desktop-visibility", {detail:visible}));
    }, shown);
    const calls = () => page.evaluate(() => priorityResultsAudit.calls);
    const resolve = (n, result) => page.evaluate(([index, outcome]) => priorityResultsAudit.pending[index](outcome),
                                                  [n, result]);
    async function open() {
      await entry.focus();
      await page.keyboard.press("Enter");
      await dialog.waitFor();
      await dialog.getByRole("status").getByText(/选择窗口后/).waitFor();
      assert.equal(await page.evaluate(() => document.activeElement.id), "app-priority-title");
    }
    async function cleared() {
      assert.equal(await results.isHidden(), true);
      assert.equal(await p.textContent(), "");
      assert.equal(await s.textContent(), "");
      assert.equal(await h.textContent(), "");
    }
    await open();
    await cleared();
    await select.selectOption("0");
    assert.deepEqual(await calls(), []);
    await priority.focus();
    await page.keyboard.press("Enter");
    assert.equal(await sets.isDisabled(), true);
    assert.equal(await affinity.isDisabled(), true);
    assert.equal(await p.textContent(), "正在读取…");
    assert.equal(await s.textContent(), "未读取");
    await resolve(0, {status:"available",priority:"normal"});
    await p.getByText("正常", {exact:true}).waitFor();
    await sets.click();
    assert.equal(await p.textContent(), "正常");
    await resolve(1, {status:"available",selection:"selected",coordinates:[
      {group_id:0,processor_number:4}, {group_id:1,processor_number:4}]});
    await s.getByText(/组 1 · 逻辑处理器 4/).waitFor();
    assert.equal(await p.textContent(), "正常");
    assert.match(await results.innerText(), /非实时/);
    assert.match(await dialog.innerText(), /不是硬锁.*不代表独占、物理核心编号或各线程的位置/);
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await sets.click();
    await resolve(2, {status:"available",selection:"unselected",coordinates:[]});
    await s.getByText("未设置", {exact:true}).waitFor();
    await sets.click();
    await resolve(3, {status:"unavailable"});
    await s.getByText("未知（未能核对）", {exact:true}).waitFor();
    assert.equal(await p.textContent(), "正常");

    await priority.click();
    await select.selectOption("1");
    await cleared();
    await sets.click();
    await resolve(4, {status:"available",priority:"high"});
    assert.equal(await p.textContent(), "未读取");
    await resolve(5, {status:"available",selection:"unselected",coordinates:[]});
    await s.getByText("未设置", {exact:true}).waitFor();
    await dialog.getByRole("button", {name:"重新扫描窗口"}).click();
    await dialog.getByRole("status").getByText(/选择窗口后/).waitFor();
    await cleared();
    await select.selectOption("0");
    await priority.click();
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.waitForFunction(() => document.activeElement.id === "process-app-priority");
    await resolve(6, {status:"available",priority:"high"});
    await cleared();

    await page.evaluate(() => { delete window.pywebview.api.read_app_default_cpu_sets; });
    await open();
    await select.selectOption("0");
    assert.equal(await sets.isDisabled(), true);
    await priority.click();
    await resolve(7, {status:"available",priority:"below_normal"});
    await p.getByText("低于正常", {exact:true}).waitFor();
    assert.equal(await s.textContent(), "当前连接不支持");
    assert.equal(await h.textContent(), "未读取");
    await affinity.click();
    await resolve(8, hardMask);
    await h.getByText("组 0 · 逻辑处理器 0、63（允许 2 / 3 个）", {exact:true}).waitFor();
    assert.equal(await p.textContent(), "低于正常");
    assert.equal(await s.textContent(), "当前连接不支持");
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await affinity.focus();
    await page.keyboard.press("Enter");
    assert.equal(await h.textContent(), "正在读取…");
    await resolve(9, {status:"unavailable", reason:"multiple_groups"});
    await h.getByText("当前不支持多处理器组", {exact:true}).waitFor();

    await affinity.click();
    await resolve(10, {...hardMask, allowed_logical_processors:[63, 63]});
    await h.getByText("未知（未能核对）", {exact:true}).waitFor();
    await affinity.click();
    await select.selectOption("1");
    await cleared();
    await affinity.click();
    await resolve(11, hardMask);
    assert.equal(await h.textContent(), "正在读取…");
    await resolve(12, {...hardMask, allowed_logical_processors:[17]});
    await h.getByText("组 0 · 逻辑处理器 17（允许 1 / 3 个）", {exact:true}).waitFor();

    // A fresh view stays independent of an old successful hidden receipt.
    await affinity.click();
    await hiddenByHost(false);
    await dialog.waitFor({state:"hidden"});
    await cleared();
    await hiddenByHost(true);
    await open();
    await select.selectOption("0");
    await affinity.click();
    await resolve(13, hardMask);
    assert.equal(await h.textContent(), "正在读取…");
    await resolve(14, {status:"unavailable", reason:"process_unavailable"});
    await h.getByText("未知（未能核对）", {exact:true}).waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.evaluate(() => { delete window.pywebview.api.read_app_hard_affinity; });
    await open();
    await select.selectOption("0");
    assert.equal(await affinity.isDisabled(), true);
    await priority.click();
    await resolve(15, {status:"available", priority:"normal"});
    await p.getByText("正常", {exact:true}).waitFor();
    assert.equal(await h.textContent(), "当前连接不支持");

    assert.deepEqual(await calls(), [
      ["priority","view1",0], ["cpu-set","view1",0], ["cpu-set","view1",0], ["cpu-set","view1",0],
      ["priority","view1",0], ["cpu-set","view1",1], ["priority","view2",0], ["priority","view3",0],
      ...Array.from({length:4}, () => ["hard-mask","view3",0]),
      ["hard-mask","view3",1], ["hard-mask","view3",1], ["hard-mask","view4",0], ["priority","view5",0],
    ]);
    assert.equal(await page.evaluate(() => priorityResultsAudit.operations.some(([action]) => action !== "appearance")), false);
    // A preset changes only the owned local collection; applying or restoring
    // a process must still be a separate, admitted native action.
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.evaluate(() => {
      const api = window.pywebview.api, audit = priorityResultsAudit;
      audit.presetActions = [];
      let preset, imported, revision = "empty";
      audit.presetTransfers = [];
      api.export_cpu_scheduling_preset_file_locally = async (...args) => {
        audit.presetTransfers.push(["export", ...args]);
        return {status:"exported"};
      };
      api.import_cpu_scheduling_preset_file_locally = async (...args) => {
        audit.presetTransfers.push(["import", ...args]);
        imported = {id:"b".repeat(32), app:"other.exe", name:"迁入预设", kind:"cpu_sets", processors:[0]};
        revision = "4".repeat(64);
        return {status:"imported", revision};
      };
      audit.externalPresetUpdate = (name, next) => { preset = {...preset, name}; revision = next; };
      const snapshot = "2".repeat(64);
      api.cpu_scheduling_preset_target_locally = async (view, index) => {
        audit.presetActions.push(["target", view, index]);
        return {status:"available", app:"same.exe", allowed:[0, 63], priority:"normal", snapshot};
      };
      api.list_cpu_scheduling_presets_locally = async () =>
        ({status:"ready", revision, items:[preset, imported].filter(Boolean)});
      api.save_cpu_scheduling_preset_locally = async (view, index, seen, value) => {
        audit.presetActions.push(["save", view, index, seen, value]);
        if (seen !== revision) return {status:"changed"};
        preset = {id:"a".repeat(32), app:"same.exe", name:value.name, kind:value.kind, processors:value.processors};
        revision = "1".repeat(64);
        return {status:"saved", revision};
      };
      api.remove_cpu_scheduling_preset_locally = async () => { throw Error("unexpected preset deletion"); };
      api.review_cpu_scheduling_preset_locally = async (view, index, id, seen) => {
        audit.presetActions.push(["review", view, index, id, seen]);
        return {status:"reviewed", preset, allowed:[0, 63], selection:"manual_only"};
      };
    });
    await open();
    await dialog.locator("#priority-app").selectOption("1");
    const library = dialog.locator("#cpu-scheduling-presets");
    await library.getByText("CPU 调度预设（仅本机）", {exact:true}).click();
    await library.getByRole("button", {name:"查看已存预设"}).click();
    await library.getByRole("button", {name:"为所选应用新建预设"}).click();
    await library.getByLabel("预设名称").fill("后台编译");
    await library.getByRole("checkbox", {name:"63",exact:true}).check();
    await library.getByRole("button", {name:"保存 CPU 调度预设"}).click();
    await library.getByRole("button", {name:"核对并载入选择 后台编译"}).click();
    await library.getByText(/已核对当前窗口与 CPU 拓扑：逻辑处理器 63/).waitFor();
    assert.deepEqual(await page.evaluate(() => priorityResultsAudit.presetActions), [
      ["target","view6",1], ["save","view6",1,"empty",
        {id:null,name:"后台编译",kind:"affinity",processors:[63],snapshot:"2".repeat(64)}],
      ["review","view6",1,"a".repeat(32),"1".repeat(64)],
    ]);
    await library.getByRole("button", {name:"导出预设文件 后台编译"}).click();
    await library.getByText("已导出一个预设文件，未修改本机预设。", {exact:true}).waitFor();
    await library.getByRole("button", {name:"导入 CPU 调度预设文件"}).click();
    await library.getByText("已新增未绑定的 CPU 调度预设，没有调整进程。", {exact:true}).waitFor();
    await library.getByText("迁入预设 · other.exe · 默认 CPU Set 0", {exact:true}).waitFor();
    assert.equal(await library.getByRole("button", {name:"启用本次自动调度 迁入预设"}).count(), 0);
    assert.deepEqual(await page.evaluate(() => priorityResultsAudit.presetTransfers), [
      ["export","a".repeat(32),"1".repeat(64)], ["import","1".repeat(64)],
    ]);
    assert.equal(await page.evaluate(() => priorityResultsAudit.presetActions.length), 3);
    // An explicit list refresh must not upgrade a stale editor's write
    // revision, even when the same preset ID and process are still present.
    const nameField = library.getByLabel("预设名称");
    const savePreset = library.getByRole("button", {name:"保存 CPU 调度预设"});
    await library.getByRole("button", {name:"编辑预设 后台编译"}).click();
    await nameField.fill("本机未保存的修改");
    assert.equal(await library.getByRole("button", {name:"导入 CPU 调度预设文件"}).isDisabled(), true);
    await page.evaluate(() => priorityResultsAudit.externalPresetUpdate("另一个窗口的修改", "2".repeat(64)));
    await library.getByRole("button", {name:"查看已存预设"}).click();
    await library.locator("#cpu-scheduling-preset-status").getByText(/本次输入已保留，不能保存/).waitFor();
    assert.equal(await nameField.inputValue(), "本机未保存的修改");
    assert.equal(await savePreset.isDisabled(), true);
    assert.equal(await page.evaluate(() => priorityResultsAudit.presetActions.filter(a => a[0] === "save").length), 1);

    // A change not yet seen by explicit refresh is rejected by the writer,
    // because reopening the new row bound revision 2, not later revision 3.
    await library.getByRole("button", {name:"编辑预设 另一个窗口的修改"}).click();
    await nameField.fill("第二次本机修改");
    await page.evaluate(() => priorityResultsAudit.externalPresetUpdate("第三次独立保存", "3".repeat(64)));
    await savePreset.click();
    await library.locator("#cpu-scheduling-preset-status").getByText(/列表已变更/).waitFor();
    assert.equal(await nameField.inputValue(), "第二次本机修改");
    assert.equal(await savePreset.isDisabled(), true);
    assert.deepEqual(await page.evaluate(() => priorityResultsAudit.presetActions.at(-1)), [
      "save","view6",1,"2".repeat(64),
      {id:"a".repeat(32),name:"第二次本机修改",kind:"affinity",processors:[63],snapshot:"2".repeat(64)},
    ]);
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    assert.deepEqual(errors, []);
    await page.close();
    const enabled = await browser.newPage({viewport:{width:364,height:490}});
    enabled.setDefaultTimeout(5000);
    enabled.on("pageerror", error => errors.push(error.message));
    await enabled.addInitScript(fixture, true);
    await enabled.goto(url);
    await enabled.getByRole("button", {name:"专业模式"}).click();
    await enabled.getByRole("navigation", {name:"专业模式导航"})
      .getByRole("button", {name:"进程工具",exact:true}).click();
    await enabled.getByRole("button", {name:"读取应用进程信息"}).click();
    const local = enabled.getByRole("dialog", {name:"应用进程信息"});
    await local.getByRole("combobox").selectOption("0");
    const apply = local.getByRole("button", {name:"限制使用所选处理器"});
    const restore = local.getByRole("button", {name:"恢复原进程掩码"});
    const finish = (n, reply) => enabled.evaluate(([i, result]) => priorityResultsAudit.pending[i](result), [n, reply]);
    assert.equal(await apply.isDisabled(), true);
    await local.getByRole("button", {name:"读取硬亲和性"}).click();
    await finish(0, hardMask);
    await local.getByRole("checkbox", {name:"逻辑处理器 63"}).uncheck();
    await apply.click();
    assert.equal(await restore.isDisabled(), true);
    await finish(1, {status:"applied"});
    await local.getByText(/已核对所选进程掩码/).waitFor();
    await restore.click();
    await finish(2, {status:"restored"});
    await local.getByText("已核对恢复原进程掩码。").waitFor();
    assert.equal(await local.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.calls), [
      ["hard-mask","view1",0], ["restrict","view1",0,[0,63],[0]], ["restore","view1",0],
    ]);
    await local.getByRole("button", {name:"重新扫描窗口"}).click();
    await local.getByRole("combobox").selectOption("1");
    const prepareSets = local.getByRole("button", {name:"读取可选 CPU Set"});
    const applySets = local.getByRole("button", {name:"应用所选默认 CPU Set"});
    const restoreSets = local.getByRole("button", {name:"恢复原默认 CPU Set"});
    assert.equal(await applySets.isDisabled(), true);
    await prepareSets.click();
    const witness = "b".repeat(64);
    await finish(3, {status:"available", snapshot:witness, available:[0,63], selected:[]});
    await local.locator("#app-cpu-sets-manual-title").waitFor();
    await local.getByRole("group", {name:"组 0 · 可选逻辑处理器"})
      .getByRole("checkbox", {name:"逻辑处理器 63"}).check();
    await applySets.click();
    assert.equal(await apply.isDisabled(), true);
    await finish(4, {status:"applied"});
    await local.getByText(/已读回确认所选默认 CPU Set/).waitFor();
    await restoreSets.click();
    await finish(5, {status:"restored"});
    await local.getByText("已读回确认恢复原默认 CPU Set。").waitFor();
    assert.deepEqual((await enabled.evaluate(() => priorityResultsAudit.calls)).slice(-3), [
      ["prepare-sets","view2",1], ["apply-sets","view2",1,witness,[63]], ["restore-sets","view2",1],
    ]);
    // The manual writer receives the preset proof only on a separate click.
    // Loading and editing alone must not run any native operation.
    await enabled.keyboard.press("Escape");
    await local.waitFor({state:"hidden"});
    await enabled.evaluate(() => {
      const api = window.pywebview.api;
      const preset = {id:"a".repeat(32), app:"same.exe", name:"后台编译", kind:"affinity", processors:[63]};
      let revision = "1".repeat(64);
      priorityResultsAudit.applicationBindings = [];
      api.bind_cpu_scheduling_preset_application_locally = async (view, index, id, seen, bind) => {
        priorityResultsAudit.applicationBindings.push([view, index, id, seen, bind]);
        preset.application_bound = true;
        revision = "2".repeat(64);
        return {status:"saved", revision};
      };
      api.cpu_scheduling_preset_target_locally = async () => ({status:"unavailable"});
      api.list_cpu_scheduling_presets_locally = async () => ({status:"ready", revision, items:[preset]});
      api.save_cpu_scheduling_preset_locally = api.remove_cpu_scheduling_preset_locally =
        async () => { throw Error("unexpected preset file write"); };
      api.review_cpu_scheduling_preset_locally = async () =>
        ({status:"reviewed", preset, allowed:[0, 7, 63], selection:"manual_only"});
    });
    await enabled.getByRole("button", {name:"读取应用进程信息"}).click();
    await local.locator("#priority-app").selectOption("0");
    const presets = local.locator("#cpu-scheduling-presets");
    await presets.getByText("CPU 调度预设（仅本机）", {exact:true}).click();
    await presets.getByRole("button", {name:"查看已存预设"}).click();
    await presets.getByRole("button", {name:"核对并载入选择 后台编译"}).click();
    await local.getByText(/已载入预设的逻辑处理器/).waitFor();
    assert.equal(await local.getByRole("checkbox", {name:"逻辑处理器 63"}).isChecked(), true);
    assert.equal(await local.getByRole("checkbox", {name:"逻辑处理器 0"}).isChecked(), false);
    await local.getByRole("checkbox", {name:"逻辑处理器 7"}).check();
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length), 6);
    await apply.click();
    await finish(6, {status:"cancelled"});
    await local.getByText(/已取消，没有执行这次调整/).waitFor();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.calls.at(-1)), [
      "restrict","view3",0,[0,7,63],[7,63],{id:"a".repeat(32),revision:"1".repeat(64)},
    ]);
    // Binding and loading a persistent exact-application rule remain
    // nonmutating. Only a separate native confirmed action uses its mask.
    await local.getByRole("button", {name:"重新扫描窗口"}).click();
    await local.locator("#priority-app").selectOption("0");
    await presets.getByRole("button", {name:"绑定所选程序 后台编译"}).click();
    await presets.getByText(/已绑定本机程序（手动应用）/).waitFor();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.applicationBindings), [
      ["view4",0,"a".repeat(32),"1".repeat(64),true],
    ]);
    await presets.getByRole("button", {name:"核对并载入选择 后台编译"}).click();
    await local.getByText(/已载入此程序的绑定规则/).waitFor();
    const pinned = local.getByRole("checkbox", {name:"逻辑处理器 63"});
    assert.equal(await pinned.isChecked(), true);
    assert.equal(await pinned.isDisabled(), true);
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length), 7);
    await apply.click();
    await finish(7, {status:"applied"});
    await local.getByText(/已核对所选进程掩码/).waitFor();
    await restore.click();
    await finish(8, {status:"restored"});
    await local.getByText("已核对恢复原进程掩码。").waitFor();
    assert.deepEqual((await enabled.evaluate(() => priorityResultsAudit.calls)).slice(-2), [
      ["restrict","view4",0,[0,7,63],[63],{id:"a".repeat(32),revision:"2".repeat(64)}],
      ["restore","view4",0],
    ]);
    // New automatic policy has its own truthful release gate and explicit
    // local enable/stop controls. No renderer timer or manual write dispatch.
    await enabled.evaluate(() => {
      const api = window.pywebview.api, audit = priorityResultsAudit;
      audit.policyCalls = [];
      audit.policyState = {status:"disabled", available:false, active:false, restore:false};
      api.cpu_scheduling_policy_status_locally = async () => audit.policyState;
      api.enable_cpu_scheduling_policy_locally = async (...args) => {
        audit.policyCalls.push(["enable", ...args]);
        return audit.policyState = {status:"waiting", available:true, active:true, restore:false};
      };
      api.stop_cpu_scheduling_policy_locally = async restore => {
        audit.policyCalls.push(["stop", restore]);
        return audit.policyState = {status:"restored", available:true, active:false, restore:false};
      };
    });
    await presets.getByRole("button", {name:"查看已存预设"}).click();
    await presets.getByText(/当前版本尚未开放自动调度/).waitFor();
    const activatePolicy = presets.getByRole("button", {name:"启用本次自动调度 后台编译"});
    assert.equal(await activatePolicy.isDisabled(), true);
    await enabled.evaluate(() => { priorityResultsAudit.policyState.available = true; });
    await local.getByRole("button", {name:"重新扫描窗口"}).click();
    await local.locator("#priority-app").selectOption("0");
    await presets.getByRole("button", {name:"查看自动调度状态"}).click();
    await activatePolicy.click();
    await presets.getByText(/已启用，等待唯一匹配/).waitFor();
    assert.equal(await activatePolicy.isDisabled(), true);
    await enabled.evaluate(() => { Object.assign(priorityResultsAudit.policyState, {status:"applied", restore:true}); });
    await presets.getByRole("button", {name:"查看自动调度状态"}).click();
    await presets.getByText(/已核对自动应用成功/).waitFor();
    await presets.getByRole("button", {name:"停止并恢复原进程掩码"}).click();
    await presets.getByText(/已核对恢复并停止/).waitFor();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.policyCalls), [
      ["enable","view5",0,"a".repeat(32),"2".repeat(64)], ["stop",true],
    ]);
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length), 9);

    // Fixed multi-program session: stage distinct windows in one view and
    // source revision, then one explicit native group request.
    await enabled.evaluate(() => {
      const api = window.pywebview.api, audit = priorityResultsAudit;
      const entries = [
        {id:"a".repeat(32), app:"same.exe", name:"前台", kind:"affinity", processors:[63], application_bound:true},
        {id:"b".repeat(32), app:"other.exe", name:"后台", kind:"affinity", processors:[0], application_bound:true}
      ];
      audit.groupCalls = [];
      audit.groupState = {status:"disabled", available:false, active:false, frozen:false, members:[]};
      api.list_cpu_scheduling_presets_locally = async () => ({status:"ready", revision:"3".repeat(64), items:entries});
      api.review_cpu_scheduling_preset_locally = async (view,index,id,revision) =>
        ({status:"reviewed", preset:entries[index], allowed:[0,63], selection:"manual_only"});
      api.cpu_scheduling_group_status_locally = async () => audit.groupState;
      api.enable_cpu_scheduling_group_locally = async (...args) => {
        audit.groupCalls.push(["group", ...args]);
        return audit.groupState = {status:"running", available:true, active:true, frozen:false,
          members:entries.map(({id,name,app}) => ({id,name,app,status:"applied",restore:true}))};
      };
      api.restore_cpu_scheduling_group_member_locally = async id => {
        audit.groupCalls.push(["restore", id]);
        const member = audit.groupState.members.find(m => m.id === id);
        Object.assign(member, {status:"restored",restore:false});
        return Object.assign(audit.groupState,{status:"stopping",frozen:true});
      };
      api.stop_cpu_scheduling_group_keep_locally = async () => {
        audit.groupCalls.push(["keep"]);
        return {status:"stopped_keep",available:true,active:false,frozen:true,
          members:audit.groupState.members.map(m => ({...m,status:m.restore?"kept":m.status,restore:false}))};
      };
    });
    await presets.getByRole("button", {name:"查看已存预设"}).click();
    await presets.getByText(/当前版本尚未开放多程序自动调度/).waitFor();
    const addFront = presets.getByRole("button", {name:"加入本次多程序调度 前台"});
    assert.equal(await addFront.isDisabled(), true);
    await enabled.evaluate(() => { priorityResultsAudit.groupState.available = true; });
    await presets.getByRole("button", {name:"查看多程序调度状态"}).click();
    await addFront.click();
    await presets.getByRole("list", {name:"本次拟启用的程序"}).getByText(/前台/).waitFor();
    await local.locator("#priority-app").selectOption("1");
    await presets.getByRole("button", {name:"加入本次多程序调度 后台"}).click();
    await presets.getByRole("list", {name:"本次拟启用的程序"}).getByText(/后台/).waitFor();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.groupCalls), []);
    await presets.getByRole("button", {name:"确认并启用本组自动调度"}).click();
    const restoredOne = presets.getByRole("button", {name:"恢复此程序并停止后续应用 前台"});
    await restoredOne.click();
    await presets.getByText(/已停止本组后续应用/).waitFor();
    await presets.getByRole("button", {name:"停止整组并保留当前掩码"}).click();
    await presets.getByText(/已停止，保留进程当前掩码/).waitFor();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.groupCalls), [
      ["group","view5",[{id:"a".repeat(32),index:0},{id:"b".repeat(32),index:1}],"3".repeat(64)],
      ["restore","a".repeat(32)], ["keep"]
    ]);
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length), 9);

    // CPU Set presets save only group-zero logical coordinates, then use a
    // newly reviewed native mapping witness when the user explicitly applies.
    await enabled.evaluate(() => {
      const api = window.pywebview.api;
      let record, revision = "empty";
      api.list_cpu_scheduling_presets_locally = async () => ({status:"ready",revision,items:record?[record]:[]});
      api.cpu_scheduling_preset_target_locally = async (_view,_index,kind) => ({
        status:"available",app:"same.exe",allowed:[0,63],priority:"normal",snapshot:(kind==="cpu_sets"?"d":"c").repeat(64),
        ...(kind==="cpu_sets"?{selected:[]}:{}),
      });
      api.save_cpu_scheduling_preset_locally = async (_view,_index,seen,value) => {
        priorityResultsAudit.savedSets = [seen,value];
        record = {id:"c".repeat(32),app:"same.exe",name:value.name,kind:value.kind,processors:value.processors};
        return {status:"saved",revision:revision="4".repeat(64)};
      };
      api.bind_cpu_scheduling_preset_application_locally = async () => {
        record.application_bound = true;
        return {status:"saved",revision:revision="5".repeat(64)};
      };
      api.review_cpu_scheduling_preset_locally = async () => ({status:"reviewed",preset:record,selection:"manual_only",
        snapshot:"e".repeat(64),allowed:[0,63],selected:[]});
    });
    await local.getByRole("button",{name:"重新扫描窗口"}).click();
    await local.locator("#priority-app").selectOption("0");
    await presets.getByRole("button",{name:"查看已存预设"}).click();
    await presets.getByRole("button",{name:"为所选应用新建预设"}).click();
    await presets.getByLabel("预设名称").fill("软调度");
    await presets.getByLabel("预设类型").selectOption("cpu_sets");
    await presets.getByText(/仅保存组 0 逻辑处理器选择/).waitFor();
    await presets.getByRole("checkbox",{name:"63",exact:true}).check();
    await presets.getByRole("button",{name:"保存 CPU 调度预设"}).click();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.savedSets), ["empty",
      {id:null,name:"软调度",kind:"cpu_sets",processors:[63],snapshot:"d".repeat(64)}]);
    await presets.getByRole("button",{name:"绑定所选程序 软调度"}).click();
    await presets.getByText(/软调度 · same.exe · 默认 CPU Set 63 · 已绑定本机程序/).waitFor();
    await presets.getByRole("button",{name:"核对并载入选择 软调度"}).click();
    await local.getByText(/已载入预设默认 CPU Set/).waitFor();
    const softChoice = local.getByRole("group",{name:"组 0 · 可选逻辑处理器"}).getByRole("checkbox",{name:"逻辑处理器 63"});
    assert.equal(await softChoice.isChecked(),true);
    assert.equal(await softChoice.isDisabled(),true);
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length),9);
    await applySets.click();
    await finish(9,{status:"applied"});
    await local.getByText(/已读回确认所选默认 CPU Set/).waitFor();
    await restoreSets.click();
    await finish(10,{status:"restored"});
    await local.getByText("已读回确认恢复原默认 CPU Set。").waitFor();
    assert.deepEqual((await enabled.evaluate(() => priorityResultsAudit.calls)).slice(-2), [
      ["apply-sets","view6",0,"e".repeat(64),[63],{id:"c".repeat(32),revision:"5".repeat(64)}],
      ["restore-sets","view6",0]
    ]);

    // Fixed priority preset uses its own exact source proof on the old
    // explicit BelowNormal button, never a new priority value or setter.
    await enabled.evaluate(() => {
      const api = window.pywebview.api, audit = priorityResultsAudit;
      const scan = api.list_priority_apps;
      api.list_priority_apps = async (...args) => ({...await scan(...args), manual_priority:"local_confirmation"});
      api.lower_app_priority_locally = (...args) => new Promise(resolve => {audit.calls.push(["lower",...args]);audit.pending.push(resolve);});
      api.restore_app_priority_locally = (...args) => new Promise(resolve => {audit.calls.push(["restore-priority",...args]);audit.pending.push(resolve);});
      let record, revision = "empty";
      api.list_cpu_scheduling_presets_locally = async () => ({status:"ready",revision,items:record?[record]:[]});
      api.cpu_scheduling_preset_target_locally = async () => ({status:"available",app:"same.exe",allowed:[0,63],priority:"normal",snapshot:"6".repeat(64)});
      api.save_cpu_scheduling_preset_locally = async (_v,_i,seen,value) => {
        audit.savedPriority = [seen,value];
        record = {id:"f".repeat(32),app:"same.exe",name:value.name,kind:value.kind,processors:value.processors};
        return {status:"saved",revision:revision="7".repeat(64)};
      };
      api.bind_cpu_scheduling_preset_application_locally = async () => {
        record.application_bound = true;
        return {status:"saved",revision:revision="8".repeat(64)};
      };
      api.review_cpu_scheduling_preset_locally = async () => ({status:"reviewed",preset:record,selection:"manual_only",allowed:[0,63]});
    });
    await local.getByRole("button",{name:"重新扫描窗口"}).click();
    await local.locator("#priority-app").selectOption("0");
    await presets.getByRole("button",{name:"查看已存预设"}).click();
    await presets.getByRole("button",{name:"为所选应用新建预设"}).click();
    await presets.getByLabel("预设名称").fill("后台优先级");
    await presets.getByLabel("预设类型").selectOption("priority");
    await presets.getByRole("button",{name:"保存 CPU 调度预设"}).click();
    assert.deepEqual(await enabled.evaluate(() => priorityResultsAudit.savedPriority), ["empty",
      {id:null,name:"后台优先级",kind:"priority",processors:[],snapshot:"6".repeat(64)}]);
    await presets.getByRole("button",{name:"绑定所选程序 后台优先级"}).click();
    await presets.getByText(/后台优先级 · same.exe · 低于正常优先级 · 已绑定本机程序/).waitFor();
    await presets.getByRole("button",{name:"核对并载入选择 后台优先级"}).click();
    await local.getByText(/已载入优先级预设，尚未调整进程/).waitFor();
    assert.equal(await enabled.evaluate(() => priorityResultsAudit.calls.length),11);
    await local.getByRole("button",{name:"调为低于正常",exact:true}).click();
    await finish(11,{status:"applied"});
    await local.getByText(/已核对为低于正常/).waitFor();
    await local.getByRole("button",{name:"恢复为正常",exact:true}).click();
    await finish(12,{status:"restored"});
    await local.getByText("已核对为正常。",{exact:true}).waitFor();
    assert.deepEqual((await enabled.evaluate(() => priorityResultsAudit.calls)).slice(-2), [
      ["lower","view7",0,{id:"f".repeat(32),revision:"8".repeat(64)}], ["restore-priority","view7",0]
    ]);

    // Combination UI: release-disabled preflight cannot dispatch either
    // domain; partial and complete native receipts remain distinguishable.
    await enabled.keyboard.press("Escape");
    await local.waitFor({state:"hidden"});
    await enabled.evaluate(() => {
      const api=window.pywebview.api,audit=priorityResultsAudit;
      let items=[], revision="empty";
      const chosen={id:"f".repeat(32),app:"same.exe",name:"后台优先级",kind:"priority",processors:[],application_bound:true};
      const plans=[{id:"00000000-0000-4000-8000-000000000001",name:"日常",active:true},
                   {id:"00000000-0000-4000-8000-000000000002",name:"游戏",active:false}];
      audit.comboCalls=[];audit.comboAllowed=false;audit.comboPartial=true;
      api.list_performance_combinations_locally=async()=>({status:"ready",revision,items,plans,presets:[chosen],cpu_revision:"8".repeat(64)});
      api.save_performance_combination_locally=async (...args)=>{
        audit.comboCalls.push(["save",...args]);
        items=[{id:"9".repeat(32),name:args[1],plan_id:args[2],preset_id:args[3]}];
        return {status:"saved",revision:revision="9".repeat(64)};
      };
      api.remove_performance_combination_locally=async()=>({status:"cancelled"});
      api.preview_performance_combination_locally=async (...args)=>{
        audit.comboCalls.push(["preview",...args]);
        return {status:audit.comboAllowed?"reviewed":"blocked",available:audit.comboAllowed,
          review_id:audit.comboAllowed?"review-token":null,power_from:"日常",power_to:"游戏",preset:chosen};
      };
      api.apply_performance_combination_locally=async token=>{
        audit.comboCalls.push(["apply",token]);
        return audit.comboReceipt=audit.comboPartial?{status:"partial",power:"verified",cpu:"cancelled"}:
          {status:"completed",power:"already_active",cpu:"applied",kind:"priority",view:"view8",index:0,original:[],selected:[]};
      };
      api.latest_performance_combination_locally=async()=>audit.comboReceipt;
    });
    await enabled.getByRole("button",{name:"读取应用进程信息"}).click();
    await local.locator("#priority-app").selectOption("0");
    const combo=local.locator("#performance-combinations");
    await combo.getByText("组合性能预设",{exact:true}).click();
    await combo.getByRole("button",{name:"读取组合与现有计划"}).click();
    await combo.getByLabel("组合名称").fill("游戏组合");
    await combo.getByLabel("电源计划").selectOption("00000000-0000-4000-8000-000000000002");
    await combo.getByLabel("CPU 调度预设").selectOption("f".repeat(32));
    await combo.getByRole("button",{name:"保存组合",exact:true}).click();
    await combo.getByRole("button",{name:"核对组合 游戏组合"}).click();
    await combo.getByText(/整个组合未开放/).waitFor();
    const combinedApply=combo.getByRole("button",{name:"依序应用组合（两次本机确认）"});
    assert.equal(await combinedApply.isDisabled(),true);
    await enabled.evaluate(()=>{priorityResultsAudit.comboAllowed=true;});
    await combo.getByRole("button",{name:"核对组合 游戏组合"}).click();
    await combinedApply.click();
    await combo.getByText(/电源：已读回确认切换。CPU：已取消。/).waitFor();
    assert.equal(await enabled.evaluate(()=>priorityResultsAudit.calls.length),13);
    await enabled.evaluate(()=>{priorityResultsAudit.comboPartial=false;});
    await combo.getByRole("button",{name:"核对组合 游戏组合"}).click();
    await combinedApply.click();
    await combo.getByText(/两步各自已确认/).waitFor();
    await local.getByRole("button",{name:"恢复为正常",exact:true}).click();
    await finish(13,{status:"restored"});
    await local.getByText("已核对为正常。",{exact:true}).waitFor();
    assert.deepEqual(await enabled.evaluate(()=>priorityResultsAudit.calls.at(-1)),["restore-priority","view8",0]);
    assert.deepEqual(await enabled.evaluate(()=>priorityResultsAudit.comboCalls.filter(a=>a[0]==="apply")),[
      ["apply","review-token"],["apply","review-token"]
    ]);
    assert.deepEqual(errors, []);
    await enabled.close();
    console.log("Independent process reads and separately gated hard-affinity UI passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
