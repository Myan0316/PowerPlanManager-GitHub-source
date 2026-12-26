// Real Chromium with a fake WinForms host; no Windows writes or sensors.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch, headless:true});
  try {
    const page = await browser.newPage({viewport:{width:348,height:440}});
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.clock.install();
    await page.addInitScript(() => {
      const host = window.trayHost = {actions:[], pins:[], polls:0, pending:[]};
      window.pywebview = {api:{
        operation: async () => ({value:{Mode:"Light"}}),
        tray_card_snapshot: () => new Promise(resolve => { host.polls++; host.pending.push(resolve); }),
        tray_card_set_pinned: async value => { host.pins.push(value); },
        tray_card_action: async (action,payload) => {
          host.actions.push(action);
          if (action === "activate") {
            host.activation = payload;
            return new Promise(resolve => { host.finishActivation = resolve; });
          }
          return {ok:true};
        },
      }};
    });
    await page.goto(pathToFileURL(path.resolve(__dirname,"../../../src/web/tray-card.html")).href);
    await page.evaluate(() => window.dispatchEvent(new Event("pywebviewready")));
    assert.deepEqual(await page.evaluate(() => trayHost.actions), ["card-state"]);
    assert.equal(await page.evaluate(() => trayHost.polls), 0);
    const state = (visible,pinned) => page.evaluate(([visible,pinned]) => window.trayCardState({visible,pinned}), [visible,pinned]);
    const answer = (index,cpu,temperature) => page.evaluate(([index,cpu,temperature]) => {
      const time = Date.now();
      trayHost.pending[index]({activePlan:"平衡", power:"接通电源", cpu,
        plans:[{id:"current",name:"平衡",active:true},{id:"target",name:"高性能",active:false}],
        gpu:[{name:"验证显卡",usage:27,sources:{usage:"windows.pdh_gpu_engine"}}],
        sensorSnapshot:{status:"available", observed_at_ms:time, metrics:[
          {target:"cpu.package",metric:"temperature",status:"unavailable",unit:"°C",value:null},
          {target:"system.thermal_zone",metric:"temperature",status:"available",unit:"°C",value:temperature},
          {target:"gpu.observation.1",metric:"busiest_engine_utilization",source:"windows.pdh_gpu_engine",
            status:"available",unit:"%",value:27,observed_at_ms:time},
        ]}});
    },[index,cpu,temperature]);
    await state(true,false);
    const pin = page.locator("#tc-pin");
    await pin.click();
    assert.deepEqual(await page.evaluate(() => trayHost.pins), [true]);
    assert.equal(await pin.getAttribute("aria-pressed"), "false");
    await state(true,true);
    assert.equal(await pin.getAttribute("aria-pressed"), "true");
    assert.equal(await page.evaluate(() => trayHost.polls), 1);
    await answer(0,30,87);
    await page.getByText("系统热区",{exact:true}).waitFor();
    assert.match(await page.locator("#tc-temp").textContent(), /87\.0 °C/);
    assert.match(await page.locator("#tc-temp-src").textContent(), /封装温度不可用/);
    assert.equal(await page.locator("#tc-temp-box").evaluate(n => n.classList.contains("hot")),false);
    assert.equal(await page.locator("#sp-temp").getAttribute("points"),null);

    await page.clock.runFor(2000);
    assert.equal(await page.evaluate(() => trayHost.polls), 2);
    await page.getByRole("button",{name:"关闭监控卡片"}).click();
    assert.deepEqual(await page.evaluate(() => trayHost.actions), ["card-state","close-card"]);
    await state(false,false);
    await state(true,true);
    await answer(1,99,98); // old in-flight reply cannot fill the reopened view
    await page.clock.runFor(10);
    assert.equal(await page.evaluate(() => trayHost.polls), 3);
    assert.doesNotMatch(await page.locator("#tc-temp").textContent(), /98/);
    await answer(2,45,40);
    await page.waitForFunction(() => document.querySelector("#tc-cpu").textContent === "45%");
    assert.equal(await page.locator("#tc-gpu").textContent(),"27%");
    assert.equal(await page.locator("#tc-gpu-src").textContent(),"Windows 最忙引擎");
    await page.clock.runFor(5100);
    assert.equal(await page.evaluate(() => trayHost.polls), 4); // held, no parallel replacement
    for (const key of ["cpu","freq","gpu","temp"]) {
      assert.equal(await page.locator("#tc-" + key).textContent(),"不可用");
    }
    assert.equal(await page.locator("#sp-gpu").count(),0);
    await answer(3,46,41);
    const current = page.getByRole("button",{name:"平衡",exact:true});
    const target = page.getByRole("button",{name:"高性能",exact:true});
    await target.click();
    assert.deepEqual(await page.evaluate(() => trayHost.activation), {plan:"target",expected:"current"});
    assert.equal(await current.getAttribute("aria-pressed"),"true");
    assert.equal(await target.getAttribute("aria-pressed"),"false");
    await page.evaluate(() => trayHost.finishActivation({ok:false,unconfirmed:true}));
    await page.getByText("结果待核对，请打开主窗口刷新",{exact:true}).waitFor();
    assert.equal(await page.locator("#tc-plans [aria-pressed=true]").count(),0);
    assert.equal(await page.evaluate(() => trayHost.actions.filter(a => a === "activate").length),1);
    assert.deepEqual(errors,[]);
    console.log("Tray card: host pin/close state, shared temperature provenance, and stale reply rejection passed");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
