// Real Chromium, existing monitor loop, mock Windows bridge. No native writes.
const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const path = require("node:path");
const {chromium} = require("playwright");
const app = pathToFileURL(path.resolve(__dirname, "../../src/web/index.html")).href;

function fixture() {
  const t = window.cpuHistoryAudit = {requests: [], pending: [], paused: [], session: 0, comparisonCalls: []};
  window.pywebview = {api:{
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected operation");
      return {value:{Mode:"Light",Accent:"Ocean",Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    begin_hardware: async () => ++t.session,
    hardware_status: (generation, session) => new Promise(resolve => {
      t.requests.push([generation, session]);
      t.pending.push(resolve);
    }),
    pause_hardware: async (generation, session) => { t.paused.push([generation, session]); },
    begin_monitor_comparison: async (...args) => { t.comparisonCalls.push(args); return null; },
    continue_monitor_comparison: async (...args) => { t.comparisonCalls.push(args); return null; },
    cancel_monitor_comparison: async (...args) => { t.comparisonCalls.push(args); return null; },
  }};
  window.cpuPacket = (value, kind, at = Date.now()) => ({
    cpuHistoryBasis: kind === "legacy" ? undefined : kind === "scope" ? "unverified_scope" : "single_group_system_times",
    sampleMs: 12, expiresAt: at + 5000,
    sensorSnapshot: {
      status:"available", observed_at_ms:at, metrics: [
        {target:"cpu.total",metric:"utilization",source:kind === "source" ? "unverified.other" : "windows.system_times",
          observed_at_ms:at,unit:"%",status:kind === "missing" ? "unavailable" : "available",value},
        {target:"system.thermal_zone",metric:"temperature",status:"available",value:53},
      ]
    },
  });
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch,headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:540}, reducedMotion:"reduce", forcedColors:"active"});
    page.setDefaultTimeout(5000);
    const now = new Date("2026-12-23T10:00:00Z");
    await page.clock.install({time:now});
    await page.clock.pauseAt(new Date(now.getTime() + 2000));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture);
    await page.goto(app, {waitUntil:"domcontentloaded",timeout:Number(process.env.PPM_MONITOR_NAVIGATION_MS || 5000)});
    const nav = name => page.getByRole("navigation", {name:"专业模式导航"}).getByRole("button", {name,exact:true});
    const monitor = nav("硬件监控"), processes = nav("进程工具");
    const article = page.locator("#monitor-view");
    const details = page.locator("#monitor-cpu-history");
    const summary = details.locator("summary");
    const list = details.locator("ol");
    const status = page.locator("#monitor-cpu-history-status");
    const waitStatus = text => status.getByText(text, {exact:true}).waitFor();
    const n = () => page.evaluate(() => cpuHistoryAudit.requests.length);
    const count = expected => page.waitForFunction(value => cpuHistoryAudit.requests.length === value, expected);
    const answer = (index, value, kind, at) => page.evaluate(([i,v,k,t]) =>
      cpuHistoryAudit.pending[i](k === "null" ? null : window.cpuPacket(v,k,t ?? Date.now())), [index,value,kind,at ?? null]);
    const advance = async () => { const expected = await n() + 1; await page.clock.runFor(2000); await count(expected); };
    const rows = () => list.locator("li").allTextContents();
    const empty = async () => { assert.equal(await list.isHidden(), true); assert.deepEqual(await rows(), []); };
    const expand = async () => {
      await summary.focus();
      await page.keyboard.press("Enter");
      assert.equal(await details.evaluate(el => el.open), true);
    };

    assert.equal(await details.isHidden(), true);
    assert.equal(await n(), 0);
    await page.getByRole("button", {name:"专业模式"}).click();
    await monitor.click();
    await count(1);
    assert.equal(await details.evaluate(el => el.open), false);
    await expand();
    await waitStatus("等待本次打开后的有效读数。");
    // Opening this disclosure does not request another sample.
    assert.equal(await n(), 1);
    const first = await page.evaluate(() => Date.now());
    await answer(0, 0, "valid", first);
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /0\.0%/);
    await advance();
    await answer(1, 0, "valid", first);
    await waitStatus("尚无新样本 · 现有 1 条");
    assert.equal((await rows()).length, 1);

    await advance();
    await answer(2, 57.5, "valid");
    await waitStatus("2 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /57\.5%/);
    assert.match((await rows())[1], /0\.0%/);
    assert.equal(await article.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    assert.equal(await summary.evaluate(node => node === document.activeElement), true);

    await advance();
    await answer(3, 73, "legacy");
    await waitStatus("无法核对单处理器组的读数来源，未保留记录。");
    await empty();
    assert.match(await page.locator("#monitor").innerText(), /73%/); // Existing live view unchanged.
    await advance();
    await answer(4, 70, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    await advance();
    await answer(5, 22, "source");
    await waitStatus("无法核对单处理器组的读数来源，未保留记录。");
    await empty();
    await advance();
    await answer(6, 77, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    await page.clock.runFor(5001);
    await count(8);
    await waitStatus("读数已过期，已清空本次记录。");
    await empty();

    await processes.click();
    assert.equal(await details.isHidden(), true);
    await page.clock.runFor(6000);
    assert.equal(await n(), 8);
    await monitor.click();
    await count(9);
    await expand();
    await answer(7, 99, "valid");
    await waitStatus("等待本次打开后的有效读数。");
    await empty();
    await answer(8, 25, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /25\.0%/);
    await advance();
    await page.evaluate(() => {
      Object.defineProperty(document, "hidden", {value:true, configurable:true});
      document.dispatchEvent(new Event("visibilitychange"));
    });
    assert.equal(await details.isHidden(), true);
    await empty();
    await page.evaluate(() => {
      delete document.hidden;
      document.dispatchEvent(new Event("visibilitychange"));
    });
    await count(11);
    await expand();
    await answer(9, 98, "valid");
    await empty();
    await answer(10, 76, "null");
    await waitStatus("当前没有有效 CPU 读数，未补入旧值。");
    await empty();

    await advance();
    await answer(11, 25, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    await advance();
    await page.getByRole("button", {name:"前后对照",exact:true}).click();
    await details.waitFor({state:"hidden"});
    await empty();
    await page.getByRole("button", {name:"返回读数",exact:true}).click();
    await details.waitFor();
    await expand();
    await answer(12, 97, "valid");
    await waitStatus("等待本次打开后的有效读数。");
    await empty();
    await advance();
    await answer(13, 46, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /46\.0%/);
    await advance();
    await answer(14, 46, "valid"); // Stable load with a fresh native timestamp.
    await waitStatus("2 条 · Windows 系统计时（单处理器组）");
    assert.ok((await rows()).every(value => /46\.0%/.test(value)));
    assert.notEqual(await list.locator("time").nth(0).getAttribute("datetime"),
      await list.locator("time").nth(1).getAttribute("datetime"));
    assert.deepEqual(await page.evaluate(() => cpuHistoryAudit.comparisonCalls), []);
    assert.deepEqual(errors, []);
    console.log("CPU history: existing monitor cadence, bounded/cleared readings, and narrow keyboard-only Chromium view passed");
    await page.close();
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
