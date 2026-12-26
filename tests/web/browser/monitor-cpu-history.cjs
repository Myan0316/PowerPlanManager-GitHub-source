// Real Chromium, existing monitor loop, mock Windows bridge. No native writes.
const assert = require("node:assert/strict");
const {pathToFileURL} = require("node:url");
const path = require("node:path");
const {chromium} = require("playwright");
const app = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function fixture() {
  const t = window.cpuHistoryAudit = {requests: [], pending: [], paused: [], session: 0, comparisonCalls: [], beginAttempts:0, beginBlocked:false};
  window.pywebview = {api:{
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected operation");
      return {value:{Mode:"Light",Accent:"Ocean",Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready", plans:[{name:"测试计划", active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30, dc:30}, sleep:{ac:60, dc:60}}}]}),
    begin_hardware: async () => {t.beginAttempts++;return t.beginBlocked?null:++t.session;},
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
    const monitor = nav("实时监控"), processes = nav("进程工具");
    const article = page.locator("#monitor-view");
    const details = page.locator("#monitor-cpu-history");
    const summary = details.locator("summary");
    const list = details.locator("ol");
    const status = page.locator("#monitor-cpu-history-status");
    const chart = page.locator("#monitor-cpu-history-chart");
    const marks = chart.locator("#monitor-cpu-history-marks path");
    const times = chart.locator("time");
    const dots = () => marks.evaluateAll(nodes => nodes.map(node => node.getAttribute("d")));
    const waitStatus = text => status.getByText(text, {exact:true}).waitFor();
    const n = () => page.evaluate(() => cpuHistoryAudit.requests.length);
    const count = expected => page.waitForFunction(value => cpuHistoryAudit.requests.length === value, expected);
    const answer = (index, value, kind, at) => page.evaluate(([i,v,k,t]) =>
      cpuHistoryAudit.pending[i](k === "null" ? null : window.cpuPacket(v,k,t ?? Date.now())), [index,value,kind,at ?? null]);
    const advance = async () => { const expected = await n() + 1; await page.clock.runFor(2000); await count(expected); };
    const rows = () => list.locator("li").allTextContents();
    const empty = async () => {
      assert.equal(await list.isHidden(), true);
      assert.deepEqual(await rows(), []);
      assert.equal(await chart.isHidden(), true);
      assert.deepEqual(await dots(), []);
      assert.deepEqual(await times.allTextContents(), ["", ""]);
      assert.equal(await times.first().getAttribute("datetime"), null);
    };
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
    await empty();
    // Opening this disclosure does not request another sample.
    assert.equal(await n(), 1);
    const first = await page.evaluate(() => Date.now());
    await answer(0, 0, "valid", first);
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /0\.0%/);
    assert.deepEqual(await dots(), ["M160.00 53.00h0"]);
    assert.equal(await chart.getByText("仅一条读数，暂无趋势").isVisible(), true);
    await advance();
    await answer(1, 0, "valid", first);
    await waitStatus("尚无新样本 · 现有 1 条");
    assert.equal((await rows()).length, 1);
    assert.deepEqual(await dots(), ["M160.00 53.00h0"]);

    await advance();
    await answer(2, 57.5, "valid");
    await waitStatus("2 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /57\.5%/);
    assert.match((await rows())[1], /0\.0%/);
    assert.deepEqual(await dots(), ["M4.00 53.00h0", "M316.00 26.55h0"]);
    assert.equal(await chart.getByText("仅一条读数，暂无趋势").isHidden(), true);
    assert.equal(await chart.locator("svg").evaluate(n => getComputedStyle(n).animationName),"none");
    assert.equal(await chart.getAttribute("aria-hidden"), "true");
    assert.equal(await article.evaluate(node => node.scrollWidth <= node.clientWidth), true);
    assert.equal(await summary.evaluate(node => node === document.activeElement), true);

    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await waitStatus("2 条 · Windows 系统计时（单处理器组）");
    assert.equal(await n(), 3);
    assert.deepEqual(await page.evaluate(() => cpuHistoryAudit.paused), []);
    assert.match(await page.locator("#monitor").innerText(), /57.5%|58%/);

    await advance();
    await answer(3, 73, "legacy");
    await waitStatus("无法核对单处理器组的读数来源，未保留记录。");
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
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
    assert.notEqual(await page.evaluate(()=>cpuHistoryAudit.requests[11][1]),await page.evaluate(()=>cpuHistoryAudit.requests[10][1]));
    assert.equal(await details.evaluate(n=>n.open),true);
    await answer(11, 25, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    await advance();
    await page.getByRole("button", {name:"前后对照",exact:true}).click();
    await details.waitFor({state:"hidden"});
    await answer(12, 97, "valid");
    await page.evaluate(() => window.dispatchEvent(new Event("blur")));
    await details.waitFor();
    assert.equal(await details.evaluate(el => el.open), true);
    await waitStatus("2 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /97\.0%/);
    await page.evaluate(() => window.dispatchEvent(new Event("focus")));
    assert.equal(await n(), 13);
    await advance();
    await answer(13, 46, "valid");
    await waitStatus("3 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[0], /46\.0%/);
    await advance();
    await answer(14, 46, "valid"); // Stable load with a fresh native timestamp.
    await waitStatus("4 条 · Windows 系统计时（单处理器组）");
    assert.ok((await rows()).slice(0,2).every(value => /46\.0%/.test(value)));
    assert.notEqual(await list.locator("time").nth(0).getAttribute("datetime"),
      await list.locator("time").nth(1).getAttribute("datetime"));
    // The last sample arrives later than the regular cadence. Its real
    // timestamp, not sample index, sets the middle dot's horizontal position.
    await page.clock.runFor(2600);
    await count(16);
    await page.evaluate(() => {
      cpuHistoryAudit.cores = [];
      window.pywebview.api.get_per_core_utilization = () =>
        new Promise(resolve => cpuHistoryAudit.cores.push(resolve));
    });
    await answer(15, 100, "valid");
    await waitStatus("5 条 · Windows 系统计时（单处理器组）");
    const points = await dots();
    const timesNewestFirst = await list.locator("time").evaluateAll(nodes => nodes.map(node => Date.parse(node.dateTime)));
    const [lastAt, middleAt] = timesNewestFirst;
    const firstAt = timesNewestFirst.at(-1);
    const middleX = (4 + 312 * (middleAt - firstAt) / (lastAt - firstAt)).toFixed(2);
    assert.notEqual(middleX, "160.00");
    assert.equal(points.at(-2), "M"+middleX+" 31.84h0");
    assert.equal(points.at(-1), "M316.00 7.00h0");
    assert.deepEqual(await times.evaluateAll(nodes => nodes.map(n => Date.parse(n.dateTime))), [firstAt,lastAt]);
    assert.equal(await chart.evaluate(n => n.scrollWidth <= n.clientWidth),true);

    // At a short zoomed layout, graph and text share local scroll while
    // live readings and the keyboard-operable disclosure remain available.
    for (const [width,height] of [[364,361],[604,301]]) {
      await page.setViewportSize({width,height});
      const compact = await article.evaluate(n => {
        const graph = n.querySelector("#monitor-cpu-history-chart");
        const body = n.querySelector("#monitor-cpu-history-body");
        const summary = n.querySelector("summary");
        const monitor = n.querySelector("#monitor");
        const reading = monitor.querySelector("div:nth-child(2) span");
        const back = n.querySelector("#back-monitor");
        const bounds = n.getBoundingClientRect(), live = monitor.getBoundingClientRect();
        const hit = el => {
          const r = el.getBoundingClientRect();
          return el.contains(document.elementFromPoint(r.x+r.width/2,r.y+r.height/2));
        };
        return {fits:n.scrollWidth<=n.clientWidth && n.scrollHeight<=n.clientHeight+1,
          live:live.height>=33 && live.bottom<=bounds.bottom && hit(reading), controls:hit(summary) && hit(back),
          scroll:body.scrollHeight>body.clientHeight && graph.getBoundingClientRect().height<=body.clientHeight};
      });
      assert.deepEqual(compact,{fits:true,live:true,controls:true,scroll:true},`${width}×${height}`);
    }
    const body = page.locator("#monitor-cpu-history-body");
    const clip = await body.boundingBox(), figure = await chart.boundingBox();
    await page.mouse.move(clip.x+clip.width/2,clip.y+clip.height/2);
    await page.mouse.wheel(0, Math.ceil(figure.y-clip.y));
    await page.waitForFunction(() => {
      const body = document.querySelector("#monitor-cpu-history-body").getBoundingClientRect();
      const graph = document.querySelector("#monitor-cpu-history-chart").getBoundingClientRect();
      return graph.top >= body.top - 1 && graph.bottom <= body.bottom + 1;
    }, null, {polling:100});
    await summary.focus();
    await page.keyboard.press("Shift");
    assert.equal(await summary.evaluate(n => n.matches(":focus-visible") &&
      getComputedStyle(n).outlineStyle !== "none" && getComputedStyle(n).outlineOffset === "-2px"),true);
    if (process.env.PPM_CPU_PLOT_SCREENSHOT) await page.screenshot({path:process.env.PPM_CPU_PLOT_SCREENSHOT});
    assert.equal(await n(),16);
    await summary.focus();
    await page.keyboard.press("Enter");
    await chart.waitFor({state:"hidden"});
    await page.waitForFunction(() => !document.querySelector("#monitor-cpu-history-marks").childElementCount);
    await empty();
    await expand();
    await page.waitForFunction(() => document.querySelector("#monitor-cpu-history-marks").childElementCount === 5);
    assert.deepEqual(await dots(),points);
    assert.equal(await n(),16);
    // Changing views must not reuse an old per-core reply or sample in the background.
    await page.setViewportSize({width:924,height:581});
    assert.equal(await page.evaluate(() => cpuHistoryAudit.cores.length), 0);
    const cores = page.locator("[data-cpu-view=cores]");
    await cores.click();
    await page.locator("[data-cpu-view=overall]").click();
    await cores.click();
    await page.evaluate(() => {
      cpuHistoryAudit.cores[1]({per_core:[15,25]});
      cpuHistoryAudit.cores[0]({per_core:[95,95]});
    });
    assert.deepEqual(await page.locator(".tm-core-val").allTextContents(), ["15%", "25%"]);
    assert.equal(await n(),16);
    assert.deepEqual(await page.evaluate(() => cpuHistoryAudit.comparisonCalls), []);
    // Re-entering the view restores the desktop samples without another poll.
    await page.locator("[data-cpu-view=overall]").click();
    await processes.click();
    await monitor.click();
    await count(17);
    await page.evaluate(() => {
      const packet = window.cpuPacket(45);
      packet.cpuHistory = [8000, 4000, 2000].map((age, i) => {
        const at = Date.now() - age;
        const prior = window.cpuPacket(10 + i, i === 0 ? "source" : "valid", at);
        return {at, basis:prior.cpuHistoryBasis, metrics:prior.sensorSnapshot.metrics};
      });
      cpuHistoryAudit.pending[16](packet);
    });
    await waitStatus("3 条 · Windows 系统计时（单处理器组）");
    assert.match((await rows())[2], /11\.0%/);
    assert.equal(await n(),17);
    // A native lock retires the current session without an intervening JS
    // visibility event. A rejected re-handshake must not spin or sample using
    // the old token, and an eventual unlock resumes the existing open view.
    await advance();
    const oldSession=await page.evaluate(()=>cpuHistoryAudit.requests.at(-1)[1]);
    await page.evaluate(()=>{cpuHistoryAudit.beginBlocked=true;});
    await answer(17, 0, "null");
    const beforeRetry=await page.evaluate(()=>cpuHistoryAudit.beginAttempts);
    await page.clock.runFor(1999);
    assert.equal(await page.evaluate(()=>cpuHistoryAudit.beginAttempts),beforeRetry);
    await page.clock.runFor(1);
    assert.equal(await page.evaluate(()=>cpuHistoryAudit.beginAttempts),beforeRetry+1);
    assert.equal(await n(),18);
    await page.evaluate(()=>{cpuHistoryAudit.beginBlocked=false;});
    await page.clock.runFor(2000); await count(19);
    assert.notEqual(await page.evaluate(()=>cpuHistoryAudit.requests.at(-1)[1]),oldSession);
    await answer(18, 33, "valid");
    await waitStatus("1 条 · Windows 系统计时（单处理器组）");
    assert.deepEqual(errors, []);
    console.log("CPU history: existing monitor cadence, bounded/cleared readings, and narrow keyboard-only Chromium view passed");
    await page.close();
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
