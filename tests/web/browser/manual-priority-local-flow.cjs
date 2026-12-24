// Real Chromium and a mocked local desktop bridge; no Windows or OS writes.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;
function fixture() {
  const audit = window.manualPriorityAudit = {capability:"read_only", read:[], calls:[], pending:[], closes:[], views:0};
  const action = label => (...args) => new Promise((resolve, reject) => {
    audit.calls.push([label, ...args]);
    audit.pending.push({resolve, reject});
  });
  window.pywebview = {api:{
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected native operation");
      return {value:{Mode:"Light", Accent:"Ocean", Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    prepare_priority_scan: async () => ({status:"ready", ticket:"ticket"}),
    list_priority_apps: async () => ({status:"ready", view:"manual" + (++audit.views), limit:32,
      manual_priority:audit.capability,
      choices:[{index:0,name:"app.exe",title:"测试窗口 A",readable:true},
               {index:1,name:"app.exe",title:"测试窗口 B",readable:true}]}),
    close_priority_view: async view => { audit.closes.push(view); return {status:"closed"}; },
    read_app_priority: async (view, index) => {
      audit.read.push([view,index]);
      return {status:"available",priority:"normal"};
    },
    read_app_default_cpu_sets: async () => ({status:"available",selection:"unselected",coordinates:[]}),
    lower_app_priority_locally: action("lower"),
    restore_app_priority_locally: action("restore"),
    leave_app_priority_adjustment: async (...args) => { audit.calls.push(["leave", ...args]); return {status:"closed"}; },
  }};
}

async function hiddenRound(browser, source) {
  const page = await browser.newPage({viewport:{width:364,height:490}});
  page.setDefaultTimeout(12000);
  try {
    await page.addInitScript(fixture);
    await page.goto(url, {waitUntil:"domcontentloaded", timeout:25000});
    await page.evaluate(() => { manualPriorityAudit.capability = "local_confirmation"; });
    await page.getByRole("button", {name:"专业模式"}).click();
    await page.getByRole("navigation", {name:"专业模式导航"})
      .getByRole("button", {name:"进程工具",exact:true}).click();
    const entry = page.getByRole("button", {name:"读取应用进程信息"});
    const dialog = page.getByRole("dialog", {name:"应用进程信息"});
    const ready = () => dialog.getByRole("status").getByText(/选择窗口后/).waitFor();
    const visibility = hidden => page.evaluate(([origin, value]) => {
      if (origin === "document") {
        Object.defineProperty(document, "hidden", {configurable:true, value});
        document.dispatchEvent(new Event("visibilitychange"));
      } else {
        window.desktopVisible = !value;
        window.dispatchEvent(new Event("ppm-desktop-visibility"));
      }
    }, [source, hidden]);

    await entry.click();
    await ready();
    await dialog.getByRole("combobox").selectOption("0");
    await dialog.getByRole("button", {name:"调为低于正常"}).click();
    await page.waitForFunction(() => manualPriorityAudit.pending.length === 1);
    await visibility(true);
    await dialog.waitFor({state:"hidden"});
    await page.waitForFunction(() => manualPriorityAudit.closes.includes("manual1"));
    await page.evaluate(() => document.getElementById("process-app-priority").click());
    assert.equal(await dialog.isHidden(), true);
    await page.evaluate(() => { manualPriorityAudit.pending[0].resolve({status:"applied"}); });
    await visibility(false);
    await entry.click();
    await ready();
    await dialog.getByRole("combobox").selectOption("0");
    assert.equal(await dialog.getByRole("button", {name:"恢复为正常"}).isDisabled(), true);
    assert.equal(await page.locator("#app-priority-result").textContent(), "");
    assert.doesNotMatch(await page.locator("#app-priority-manual-status").textContent(), /已核对|已恢复/);
    await dialog.getByRole("button", {name:"读取当前优先级"}).click();
    await page.locator("#app-priority-result").getByText("正常", {exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(() => [manualPriorityAudit.calls, manualPriorityAudit.read]),
                     [[["lower","manual1",0]], [["manual2",0]]]);
  } finally {
    await page.close();
  }
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:490}});
    page.setDefaultTimeout(12000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture);
    await page.goto(url, {waitUntil:"domcontentloaded", timeout:25000});
    await page.getByRole("button", {name:"专业模式"}).click();
    await page.getByRole("navigation", {name:"专业模式导航"})
      .getByRole("button", {name:"进程工具",exact:true}).click();
    const entry = page.getByRole("button", {name:"读取应用进程信息"});
    const dialog = page.getByRole("dialog", {name:"应用进程信息"});
    const windowSelect = dialog.getByRole("combobox");
    const lower = page.locator("#lower-app-priority-locally");
    const restore = page.locator("#restore-app-priority-locally");
    const status = page.locator("#app-priority-manual-status");
    const values = page.locator("#app-priority-result");
    const read = dialog.getByRole("button", {name:"读取当前优先级"});
    const reload = dialog.getByRole("button", {name:"重新扫描窗口"});
    const ready = () => dialog.getByRole("status").getByText(/选择窗口后/).waitFor();
    const resolve = (index, value) => page.evaluate(([i, status]) =>
      manualPriorityAudit.pending[i].resolve({status}), [index, value]);
    await entry.focus();
    await page.keyboard.press("Enter");
    await ready();
    assert.equal(await lower.isHidden(), true);
    assert.equal(await restore.isHidden(), true);
    await dialog.getByText(/当前版本只读，尚未开放优先级调整/).waitFor();
    await windowSelect.selectOption("0");
    await read.click();
    await values.getByText("正常", {exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(() => manualPriorityAudit.calls), []);

    await page.evaluate(() => { manualPriorityAudit.capability = "local_confirmation"; });
    await reload.click();
    await ready();
    assert.equal(await lower.isDisabled(), true);
    await windowSelect.selectOption("0");
    await lower.focus();
    await page.keyboard.press("Enter");
    await status.getByText(/等待本机确认/).waitFor();
    assert.equal(await windowSelect.isDisabled(), true);
    assert.equal(await restore.isDisabled(), true);
    await resolve(0, "cancelled");
    await status.getByText(/已取消/).waitFor();
    await lower.click();
    await resolve(1, "applied");
    await values.getByText("低于正常", {exact:true}).waitFor();
    assert.equal(await lower.isDisabled(), true);
    assert.equal(await restore.isDisabled(), false);
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await restore.click();
    await resolve(2, "restored");
    await values.getByText("正常", {exact:true}).waitFor();
    assert.equal(await restore.isDisabled(), true);

    await reload.click();
    await ready();
    await windowSelect.selectOption("0");
    await lower.click();
    await resolve(3, "applied");
    await values.getByText("低于正常", {exact:true}).waitFor();
    await windowSelect.selectOption("1");
    await status.getByText(/不会自动恢复它的优先级/).waitFor();
    await lower.click();
    await page.evaluate(() => { manualPriorityAudit.pending[4].reject(Error("lost reply")); });
    await status.getByText(/未确认/).waitFor();
    assert.equal(await lower.isDisabled(), true);
    assert.equal(await restore.isDisabled(), true);
    await read.click();
    await values.getByText("正常", {exact:true}).waitFor();
    await reload.click();
    await ready();
    await windowSelect.selectOption("0");
    assert.equal(await lower.isDisabled(), true);
    assert.deepEqual(await page.evaluate(() => manualPriorityAudit.calls), [
      ["lower","manual2",0], ["lower","manual2",0], ["restore","manual2",0],
      ["lower","manual3",0], ["leave","manual3",0], ["lower","manual3",1],
    ]);
    assert.deepEqual(errors, []);
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.waitForFunction(() => document.activeElement.id === "process-app-priority");
    await page.close();
    await hiddenRound(browser, "document");
    await hiddenRound(browser, "native");
    console.log("Manual priority UI: default read-only, explicit confirm/recovery, invalidation and unknown fencing passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
