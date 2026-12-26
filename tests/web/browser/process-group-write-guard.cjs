// Use the normal desktop HTML entry point with a mocked bridge; no OS writes.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function installBridge() {
  const state = window.processDraftTest = {writes: [], saves: [], saveResult: {saved: false}};
  window.pywebview = {api: {
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "pro"}};
    },
    plan_overview: async () => ({status: "ready", plans: [{
      id: "00000000-0000-4000-8000-000000000001", name: "测试计划", active: true,
    }]}),
    get_cpu_architecture: async () => ({
      status: "available", physical_count: 1, logical_count: 2, smt_active: true,
      sections: [{cores: [{core_index: 0, processors: [0, 1]}], label: "测试核心", short_label: "核心"}],
    }),
    list_process_metrics: async () => ({status: "available", processes: [
      {name: "same.exe", pid: 123, cpu: 5, memory_mb: 100, threads: 4},
      {name: "same.exe", pid: 234, cpu: 4, memory_mb: 120, threads: 5},
    ]}),
    get_process_group_write_capabilities: async () => ({
      affinity: "read_only", cpuset: "read_only", reason: "instance_confirmation_required",
    }),
    load_process_groups: async () => ({
      optimizing: true, assignments: {"same.exe": "test"},
      groups: [{id: "test", name: "测试分组", mode: "affinity", prio: "normal", cores: [0]}],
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
    await page.addInitScript(installBridge);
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
      {id: "test", name: "测试分组", mode: "cpuset", prio: "normal", cores: [0]},
      {id: "test", name: "测试分组", mode: "cpuset", prio: "normal", cores: [0]},
    ]);
    await page.evaluate(() => { delete window.pywebview.api.get_process_group_write_capabilities; });
    await nav.getByRole("button", {name: "概览", exact: true}).click();
    await nav.getByRole("button", {name: "进程工具", exact: true}).click();
    await hint.getByText(/无法确认写入能力，不会应用到进程/).waitFor();
    assert.equal(await apply.isDisabled(), true);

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
    console.log("Process-group write guard: read-only modes, unknown capability, and draft save verified.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
