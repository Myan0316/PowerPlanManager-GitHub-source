// Real Chromium with the fixed monitor bridge mocked. Does not load NVML.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const app = pathToFileURL(path.resolve(__dirname, "../../src/web/index.html")).href;

// Accepted only by this test runner: optionally exercise the very same
// serialized packets from mock native NVML -> real Monitor -> PlanApi.
const nativePackets = process.env.PPM_NVML_MOCK_PACKETS
  ? JSON.parse(fs.readFileSync(process.env.PPM_NVML_MOCK_PACKETS, "utf8")) : {};

function fixture(nativePackets) {
  const audit = window.vramAudit = {pending:[], samples:[], pauses:[], session:0};
  window.pywebview = {api:{
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected operation");
      return {value:{Mode:"Light",Accent:"Ocean",Workspace:"normal"}};
    },
    plan_overview: async () => ({status:"ready",plans:[{name:"测试计划",active:true,
      id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30,dc:30},sleep:{ac:60,dc:60}}}]}),
    begin_hardware: async () => ++audit.session,
    hardware_status: (generation, session) => new Promise(resolve => {
      audit.samples.push([generation,session]);
      audit.pending.push(resolve);
    }),
    pause_hardware: async (generation, session) => { audit.pauses.push([generation,session]); },
  }};
  window.vramAnswer = (index, type) => {
    const source = "nvidia.nvml", unit = 2**30;
    const content = (total,used) => ({
      status:"available",reason:null,total_bytes:total,used_bytes:used,free_bytes:total-used,
    });
    const missing = reason => ({
      status:"unavailable",reason,total_bytes:null,used_bytes:null,free_bytes:null,
    });
    const at = Date.now();
    if (nativePackets[type]) {
      const packet = structuredClone(nativePackets[type]);
      const observed = packet.sensorSnapshot;
      packet.sampledAt = observed.observed_at_ms = at;
      packet.expiresAt = at + 5000;
      for (const row of [...observed.metrics, ...(observed.gpu_memory || [])]) {
        if (row.observed_at_ms != null) row.observed_at_ms = at;
      }
      audit.pending[index](packet);
      return;
    }
    let gpu = [
      {name:"测试 NVIDIA A",sources:{vram:source},vram:content(24*unit,0)},
      {name:"测试 NVIDIA B",sources:{vram:source},vram:content(8*unit,8*unit)},
      {name:"测试 Windows C",sources:{usage:"windows.pdh_gpu_engine"},usage:12},
    ];
    let metrics = [{metric:"busiest_engine_utilization",target:"gpu.observation.3",status:"available",
      observed_at_ms:at,source:"windows.pdh_gpu_engine",unit:"%",value:12}];
    if (type === "small") gpu[0].vram = content(24 * unit, 1);
    if (type === "mib") gpu[0].vram = content(512 * 2**20, 15 * 2**20);
    if (type === "fail") {
      gpu[0].vram = missing("read_failed");
      gpu[1].vram = missing("permission_denied");
    }
    if (type === "unsupported") {
      gpu[0].vram = missing("unsupported");
      gpu[1].vram = missing("ambiguous_device");
      gpu[1].possibleDuplicate = true;
    }
    if (type === "duplicate_flag_consistent") {
      gpu[0].possibleDuplicate = true;
      gpu[0].note = "身份未关联，可能与 Windows 读数重复";
      gpu[1].possibleDuplicate = true;
      gpu[1].vram = missing("ambiguous_device");
    }
    if (type === "malformed_duplicate_flag") {
      gpu[0].possibleDuplicate = "false";
      gpu[1].possibleDuplicate = true;
    }
    if (type === "ambiguous_pair") for (const card of gpu.slice(0,2)) {
      card.possibleDuplicate = true;
      card.vram = missing("ambiguous_device");
    }
    if (/^(single|mixed):/.test(type)) {
      gpu[1].vram = missing(type.split(":")[1]);
      gpu = type.startsWith("single:") ? [gpu[1]] : gpu.slice(0,2);
      metrics = [];
    }
    if (type === "legacy") {
      gpu = [{name:"旧版 NVIDIA",temperature:40}];
      metrics = [];
    }
    if (type === "explicit_null_slot") {
      gpu = [{name:"空显存槽",sources:{},vram:null}];
      metrics = [];
    }
    if (["missing_driver","legacy_empty","null_reports","empty_reports","invalid_sample_state"].includes(type)) {
      gpu = [];
      metrics = [];
    }
    const memory = gpu.flatMap((g,i) => g.vram ? [{
      ...g.vram,target:"gpu.observation."+(i+1),observed_at_ms:at,
      source,unit:"B",memory_scope:"device_framebuffer",used_includes_reserved:true,
      free_is_application_budget:false,identity_scope:"snapshot_only",time_basis:"snapshot_read_start",
      possible_duplicate:g.possibleDuplicate === true,
    }] : []);
    if (type === "forged") {
      memory[0] = {...memory[0], ...content(8*unit,8*unit)}; // Another device balance, same target string.
      memory[1].free_is_application_budget = true; // Contradictory provenance.
    }
    if (type === "duplicate_flag_missing_or_mismatch") {
      memory[0].possible_duplicate = true; // Native slot omitted false.
      delete memory[1].possible_duplicate;
    }
    if (type === "malformed_duplicate_flag") memory[1].possible_duplicate = false;
    const contract = type.startsWith("legacy") ? {} : {
      gpuMemoryContractVersion: type === "wrong_contract" ? 2 : 1,
    };
    const report = type === "null_reports" ? {gpu_memory:null}
      : memory.length || type === "empty_reports" ? {gpu_memory:memory} : {};
    audit.pending[index]({gpu,expiresAt:at+5000,...contract,sensorSnapshot:{
      status:type === "invalid_sample_state" ? "unknown" :
        type.startsWith("single:") || !gpu.length ? "unavailable" : "available",
      observed_at_ms:at,metrics,...report,
    }});
  };
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath:process.env.PPM_CHROMIUM_BINARY}
    : {channel:"chrome"};
  const browser = await chromium.launch({...launch,headless:true});
  try {
    const page = await browser.newPage({viewport:{width:364,height:542}, reducedMotion:"reduce", forcedColors:"active"});
    page.setDefaultTimeout(5000);
    const clock = new Date("2026-12-23T10:00:00Z");
    await page.clock.install({time:clock});
    await page.clock.pauseAt(new Date(clock.getTime()+1000));
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    await page.addInitScript(fixture,nativePackets);
    await page.goto(app, {waitUntil:"domcontentloaded",timeout:Number(process.env.PPM_MONITOR_NAVIGATION_MS || 5000)});
    const nav = name => page.getByRole("navigation", {name:"专业模式导航"}).getByRole("button", {name,exact:true});
    const monitor = page.locator("#monitor");
    const card = name => monitor.locator(".hardware-gpu").filter({has:page.getByText(name,{exact:true})});
    const wait = (parent, text) => parent.getByText(text).first().waitFor();
    const count = n => page.waitForFunction(n => vramAudit.samples.length === n,n);
    const answer = (i,t) => page.evaluate(([i,t]) => vramAnswer(i,t),[i,t]);
    const next = async countExpected => {await page.clock.runFor(2000); await count(countExpected);};

    await count(0);
    await page.getByRole("button",{name:"专业模式"}).click();
    await nav("硬件监控").focus();
    await page.keyboard.press("Enter");
    await count(1);
    await answer(0,"valid");
    const a = card("测试 NVIDIA A"), b = card("测试 NVIDIA B"), c = card("测试 Windows C");
    await wait(a,"显存 已用 0.00 GiB / 总计 24.00 GiB · 可用 24.00 GiB");
    await wait(b,"显存 已用 8.00 GiB / 总计 8.00 GiB · 可用 0.00 GiB");
    await wait(c,"显存 — · 读数不可用，来源未核实");
    assert.match(await a.innerText(), /NVIDIA NVML（已用含保留；可用不是应用配额）/);
    assert.equal(await monitor.evaluate(node => node.scrollWidth <= node.clientWidth),true);
    await count(1);

    await next(2);
    await answer(1,"small");
    await wait(a,"显存 已用 < 0.01 GiB / 总计 24.00 GiB · 可用 24.00 GiB");
    await next(3);
    await answer(2,"mib");
    await wait(a,"显存 已用 15.00 MiB / 总计 512.00 MiB · 可用 497.00 MiB");

    await next(4);
    await answer(3,"fail");
    await wait(a,"显存 — · 本次显存读取失败");
    await wait(b,"显存 — · 当前权限无法读取显存");
    assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);
    await next(5);
    await answer(4,"unsupported");
    await wait(a,"显存 — · 当前设备或驱动未提供显存读数");
    await wait(b,"显存 — · 无法核对 GPU 身份");
    await next(6);
    await answer(5,"forged");
    await wait(a,"显存 — · 无法核对读数");
    await wait(b,"显存 — · 无法核对读数");
    assert.doesNotMatch(await a.innerText(), /NVML|GiB|MiB/);
    assert.doesNotMatch(await b.innerText(), /NVML|GiB|MiB/);

    await next(7);
    await answer(6,"ambiguous_pair");
    await wait(a,"显存 — · 无法核对 GPU 身份");
    await wait(b,"显存 — · 无法核对 GPU 身份");
    await wait(a,"此批 GPU 读数可能重复");
    await wait(b,"此批 GPU 读数可能重复");
    assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);

    await next(8);
    await answer(7,"valid");
    await wait(a,"显存 已用 0.00 GiB / 总计 24.00 GiB · 可用 24.00 GiB");
    await page.clock.runFor(5001);
    await count(9); // Existing next request is pending; no extra GPU polling.
    await wait(monitor,"上一批读数已隐藏，正在等待读取。");
    assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);
    await nav("进程工具").click();
    await page.clock.runFor(6000);
    await count(9);
    await nav("硬件监控").click();
    await count(10);
    await answer(8,"valid"); // Old visible generation, not proof of a current GPU.
    assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);
    await answer(9,"missing_driver");
    await wait(monitor,"显存 — · 当前没有 NVIDIA NVML 显存读数");
    assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);
    const cards = monitor.locator(".hardware-gpu");
    let sequence = 10;
    for (const [reason, label] of Object.entries({
      unsupported:"当前设备或驱动未提供显存读数",
      permission_denied:"当前权限无法读取显存",
      read_failed:"本次显存读取失败",
    })) {
      for (const mode of ["single","mixed"]) {
        await next(++sequence);
        await answer(sequence - 1,mode + ":" + reason);
        await wait(cards.last(),"显存 — · " + label);
        assert.equal(await cards.count(),mode === "single" ? 1 : 2);
        assert.doesNotMatch(await cards.last().innerText(), /GiB|MiB/);
        if (mode === "mixed") await wait(cards.first(),"显存 已用 0.00 GiB / 总计 24.00 GiB · 可用 24.00 GiB");
      }
    }
    await next(++sequence);
    await answer(sequence - 1,"legacy");
    await wait(card("旧版 NVIDIA"),"温度 40 ℃ · 来源未标明");
    await wait(card("旧版 NVIDIA"),"显存 — · 读数不可用，来源未核实");
    assert.doesNotMatch(await card("旧版 NVIDIA").innerText(), /NVML|PDH|GiB|MiB/);
    for (const type of ["legacy_empty","null_reports","explicit_null_slot","wrong_contract","invalid_sample_state","empty_reports"]) {
      await next(++sequence);
      await answer(sequence - 1,type);
      const knownEmpty = type === "empty_reports";
      await wait(monitor,knownEmpty ? "显存 — · 当前没有 NVIDIA NVML 显存读数" : "显存 — · 读数不可用，来源未核实");
      assert.doesNotMatch(await monitor.innerText(), /GiB|MiB/);
      if (!knownEmpty) assert.doesNotMatch(await monitor.innerText(), /NVML/);
    }
    for (const type of ["duplicate_flag_missing_or_mismatch","malformed_duplicate_flag"]) {
      await next(++sequence);
      await answer(sequence - 1,type);
      await wait(a,"显存 — · 无法核对读数");
      await wait(b,"显存 — · 无法核对读数");
      if (type === "malformed_duplicate_flag") await wait(b,"此批 GPU 读数可能重复");
      assert.doesNotMatch(await a.innerText(), /NVML|GiB|MiB/);
      assert.doesNotMatch(await b.innerText(), /NVML|GiB|MiB/);
    }
    await next(++sequence);
    await answer(sequence - 1,"duplicate_flag_consistent");
    await wait(a,"显存 已用 0.00 GiB / 总计 24.00 GiB · 可用 24.00 GiB");
    await wait(a,"身份未关联，可能与 Windows 读数重复");
    await wait(b,"显存 — · 无法核对 GPU 身份");
    await wait(b,"此批 GPU 读数可能重复");
    assert.doesNotMatch(await b.innerText(), /GiB|MiB/);
    assert.deepEqual(errors,[]);
    console.log("NVML memory: capacity, failure and duplicate evidence, legacy attribution, staleness, narrow Chromium passed");
    await page.close();
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode=1; });
