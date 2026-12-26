// Real Chromium with a mocked Windows event bridge. The OS is never changed.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function fixture() {
  const state = window.sleepTimelineAudit = {reads:[], pending:[], operations:[]};
  window.pywebview = {api:{
    operation: async (action, options) => {
      state.operations.push([action, options]);
      if (action === "appearance") return {value:{Mode:"Light", Accent:"Ocean", Workspace:"normal"}};
      if (action === "diagnostics") return {value:Object.fromEntries(
        ["a", "lastwake", "waketimers", "requests"].map(name => [name, {lines:["原体检保留"], raw:""}]))};
      throw Error("unexpected native operation");
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    get_sleep_wake_timeline_locally: (...args) => new Promise((resolve, reject) => {
      state.reads.push(args);
      state.pending.push({resolve, reject});
    }),
  }};
}

const NOW = Date.parse("2026-12-23T10:00:00Z");
const WHEN = NOW - 60_000;
function snapshot(status, records = [], extra = {}) {
  return {schema_version:1, source:"windows.event_log.system", status, reason:null,
    observed_at_ms:NOW, window_ms:604800000, limited:false, records, ...extra};
}
const timeRow = (kind, wake_source = null, logged_at_ms = WHEN) => ({kind, wake_source, logged_at_ms});
const sample = snapshot("available", [
  timeRow("observe_wake", "reported_timer"), timeRow("observe_wake", "unknown"),
  timeRow("enter_modern_standby", null, WHEN - 10000), timeRow("enter_sleep", null, WHEN - 20000),
]);

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:505}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture);
    await page.goto(url, {waitUntil:"domcontentloaded", timeout:Number(process.env.PPM_TIMELINE_NAVIGATION_MS || 5000)});
    const start = page.getByRole("button", {name:"睡眠和唤醒记录", exact:true});
    const dialog = page.getByRole("dialog", {name:"睡眠和唤醒记录"});
    const status = page.locator("#sleep-wake-status");
    const rows = page.locator("#sleep-wake-records");
    const reload = dialog.getByRole("button", {name:"重新读取"});
    const answer = (n, value) => page.evaluate(([i, data]) => sleepTimelineAudit.pending[i].resolve(data), [n, value]);
    const reads = () => page.evaluate(() => sleepTimelineAudit.reads);
    const notice = (text) => status.getByText(text, {exact:true}).waitFor();
    const cleared = async () => {
      assert.equal(await rows.isHidden(), true);
      assert.equal(await rows.textContent(), "");
    };
    await page.evaluate(() => document.getElementById("open-sleep-wake-timeline").click());
    assert.deepEqual(await reads(), []);
    await page.getByRole("button", {name:"专业模式"}).click();
    await page.getByRole("navigation", {name:"专业模式导航"})
      .getByRole("button", {name:"进程工具",exact:true}).click();
    assert.deepEqual(await reads(), []);
    await start.focus();
    await page.keyboard.press("Enter");
    await notice("正在读取 Windows 系统日志…");
    assert.equal(await page.evaluate(() => document.activeElement.id), "sleep-wake-title");
    // Bypass the visual disabled state to verify the logic rejects a double read.
    await reload.dispatchEvent("click");
    assert.deepEqual(await reads(), [[]]);
    await answer(0, sample);
    await notice("已读取 4 条记录。");
    assert.match(await dialog.innerText(), /相邻事件不代表因果/);
    assert.match(await rows.innerText(), /Windows 报告：唤醒定时器/);
    assert.match(await rows.innerText(), /唤醒来源未知/);
    assert.match(await rows.innerText(), /进入现代待机/);
    assert.equal(await rows.locator("time").first().getAttribute("datetime"), "2026-12-23T09:59:00.000Z");
    assert.equal(await dialog.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    await reload.click();
    await cleared();
    await answer(1, snapshot("empty"));
    await notice("近 7 天未找到匹配日志。不代表设备未睡眠或不支持睡眠。");
    for (const [index, reason, message] of [
      [2, "permission_denied", "当前权限无法读取 Windows 系统日志，未请求提升权限。"],
      [3, "log_unavailable", "当前设备未提供所需的 Windows 系统日志。"],
      [4, "invalid_observation_time", "无法核对系统时间，未显示记录。"],
      [5, "timeout", "等待 Windows 日志超时。可以重新读取。"],
    ]) {
      await reload.click();
      await answer(index, snapshot("unavailable", [], {reason}));
      await notice(message);
      await cleared();
    }
    await reload.click();
    await answer(6, snapshot("partial", [timeRow("observe_wake", "unknown")], {limited:true}));
    await notice("部分日志无法核对。已读取 1 条记录。还有匹配记录未显示。");
    await reload.click();
    await answer(7, snapshot("available", [timeRow("observe_wake", "reported_timer", NOW + 1)]));
    await notice("暂时无法读取睡眠和唤醒记录。");
    await cleared();

    await reload.click();
    await page.keyboard.press("Escape");
    await dialog.waitFor({state:"hidden"});
    await page.waitForFunction(() => document.activeElement.id === "open-sleep-wake-timeline");
    await start.click();
    await answer(8, sample);
    await notice("正在读取 Windows 系统日志…");
    await cleared();
    await answer(9, snapshot("empty"));
    await notice("近 7 天未找到匹配日志。不代表设备未睡眠或不支持睡眠。");
    await reload.click();
    await page.evaluate(() => {
      window.desktopVisible = false;
      window.dispatchEvent(new Event("ppm-desktop-visibility"));
      window.desktopVisible = true;
      window.dispatchEvent(new Event("ppm-desktop-visibility"));
    });
    await dialog.waitFor({state:"hidden"});
    await answer(10, sample);
    await cleared();
    await start.click();
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {configurable:true, value:true});
      document.dispatchEvent(new Event("visibilitychange"));
      delete document.hidden;
    });
    await dialog.waitFor({state:"hidden"});
    await answer(11, sample);
    await cleared();

    await start.click();
    await answer(12, snapshot("unavailable", [], {reason:"cleanup_unconfirmed"}));
    await notice("Windows 日志读取未正常结束，未显示记录。");
    await cleared();
    await dialog.getByRole("button", {name:"关闭", exact:true}).click();
    await page.evaluate(() => { delete window.pywebview.api.get_sleep_wake_timeline_locally; });
    await start.click();
    await notice("当前桌面连接不能读取历史。仍可使用“浏览诊断信息”。");
    await dialog.getByRole("button", {name:"关闭", exact:true}).click();
    await page.getByRole("button", {name:"浏览诊断信息", exact:true}).click();
    await page.getByRole("dialog", {name:"睡眠问题诊断"}).getByText("原体检保留").first().waitFor();
    assert.deepEqual(await reads(), Array.from({length:13}, () => []));
    assert.deepEqual(await page.evaluate(() => sleepTimelineAudit.operations.filter(([action]) => action !== "appearance")),
      [["diagnostics", {}]]);
    assert.deepEqual(errors, []);
    await page.close();
    console.log("Sleep/wake timeline: Chromium read-only interaction passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
