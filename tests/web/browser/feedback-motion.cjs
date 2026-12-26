// Real Chromium renderer; all operations and progress receipts use a gated test bridge.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function installBridge() {
  const key = i => "00000000-0000-4000-8000-" + String(i).padStart(12, "0");
  const plan = (id, name, active = false) => ({
    id: key(id), name, active, timeouts: {display: {ac: 600, dc: 180}, sleep: {ac: 900, dc: 600}}
  });
  const fixture = window.fixture = {
    plans: [plan(1, "日常计划", true), plan(2, "备用计划")],
    row: {GroupId: key(12), SettingId: key(13), Name: "参数夹具", GroupName: "测试参数",
      AcValue: 20, DcValue: 10, Min: 0, Max: 100, Increment: 5, Unit: "%", Choices: []},
    calls: [], animations: [], transitions: [], gates: {},
  };
  const copy = value => structuredClone(value);
  const wait = name => !Object.hasOwn(fixture.gates, name) ? Promise.resolve() :
    new Promise(resolve => { fixture.gates[name] = resolve; });
  const calls = fixture.calls;
  document.addEventListener("animationstart", event => fixture.animations.push({
    name: event.animationName, id: event.target.dataset.id,
  }));
  document.addEventListener("transitionrun", event => fixture.transitions.push({
    property: event.propertyName, id: event.target.id || event.target.parentElement?.id,
  }));
  window.pywebview = {api: {
    plan_overview: async () => {
      calls.push("plans");
      await wait("plans");
      return {plans: copy(fixture.plans), status: "ready"};
    },
    mark_draft: (flag) => calls.push(flag ? "draft-edited" : "draft-cleared"),
    authorization_status: async () => { calls.push("authorization"); return {}; },
    operation: async (name, v) => {
      calls.push(name);
      if (name === "appearance") return {value: {Mode: "Light", Accent: "Ocean", Workspace: "pro"}};
      if (name === "copy") {
        fixture.plans.push(plan(3, v.name));
        return {value: {Id: key(3)}};
      }
      if (name === "delete") {
        fixture.plans = fixture.plans.filter(p => p.id !== v.id);
        return {value: "test backup", backup: "test backup"};
      }
      if (name === "snapshot") {
        await wait("snapshot");
        return {value: {PlanId: v.id, Settings: [copy(fixture.row)]}};
      }
      if (name === "saveBatch") {
        fixture.batch = v;
        await wait("saveBatch");
        const items = v.items.map(({groupId, settingId, expected, target}) => {
          const reply = {groupId, settingId};
          for (const [side, field] of [["ac", "AcValue"], ["dc", "DcValue"]]) {
            const before = expected[side], value = target[side] ?? before;
            fixture.row[field] = value;
            reply[side] = {before, target: value, observed: value, state: before === value ? "unchanged" : "verified"};
          }
          return reply;
        });
        return {value: {requestId: v.requestId, planId: v.id, status: "verified", items}};
      }
      throw Error("Unexpected operation: " + name);
    }
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY ? {executablePath: process.env.PPM_CHROMIUM_BINARY} : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  try {
    for (const [reducedMotion, forcedColors, width] of [
      ["no-preference", "none", 924], ["no-preference", "none", 420],
      ["reduce", "none", 420], ["no-preference", "active", 420],
    ]) {
      const enabled = reducedMotion === "no-preference" && forcedColors === "none";
      const visibleCreation = enabled && width >= 720; // Compact copy runs from the details pane.
      const p = await browser.newPage({viewport: {width, height: width < 620 ? 490 : 581}});
      const errors = [];
      p.on("pageerror", err => errors.push(err.message));
      p.on("dialog", dialog => { void (dialog.type() === "prompt" ? dialog.accept("新副本夹具") : dialog.accept()); });
      p.setDefaultTimeout(12_000);
      await p.emulateMedia({reducedMotion, forcedColors});
      await p.addInitScript(installBridge);
      await p.goto(url);
      const waitIdle = () => p.waitForFunction(() => !busy && !working && el("plans").dataset.status === "ready");
      const press = async selector => { await p.locator(selector).focus(); await p.keyboard.press("Enter"); };
      const gate = name => p.evaluate(name => { fixture.gates[name] = null; }, name);
      const waitGate = name => p.waitForFunction(name => typeof fixture.gates[name] === "function", name);
      const release = name => p.evaluate(name => { const complete = fixture.gates[name]; delete fixture.gates[name]; complete(); }, name);
      const frames = () => p.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
      const actions = () => p.evaluate(() => fixture.calls.filter(name => ["plans", "snapshot", "copy", "delete", "saveBatch"].includes(name)));
      const change = () => p.locator("#plans button[data-id$='000000000003']");
      const rowAnimation = () => p.evaluate(() => fixture.animations.filter(e => e.name === "ppm-confirmed-plan"));
      await waitIdle();
      await p.waitForFunction(() => document.documentElement.dataset.mode === "pro");
      await press('#workspace-nav [data-workspace="plans"]');
      await p.locator("#pro-view").waitFor();
      const browsePlans = p.locator("#browse-plans");
      if (await browsePlans.isVisible()) await press("#browse-plans");

      await gate("plans");
      await press("#refresh");
      await waitGate("plans");
      assert.equal(await p.locator("#message").textContent(), "正在读取…");
      assert.equal(await p.locator("#plans").getAttribute("data-reading"), "true");
      if (enabled) await p.waitForFunction(() =>
        fixture.transitions.some(e => e.id === "message" && e.property === "background-color") &&
        fixture.transitions.some(e => e.id === "plans" && e.property === "box-shadow")).catch(async error => {
        console.error(await p.evaluate(() => ({transitions: fixture.transitions, section: el("pro-view").checkVisibility(),
          message: getComputedStyle(el("message")).backgroundColor, effect: getComputedStyle(el("message")).transition,
          shadow: getComputedStyle(el("plans")).boxShadow, effect2: getComputedStyle(el("plans")).transition})));
        throw error;
      });
      await frames();
      assert.deepEqual(await actions(), ["plans", "plans"]);
      await release("plans");
      await waitIdle();
      assert.equal(await p.locator("#plans").getAttribute("data-reading"), "false");
      assert.deepEqual(await rowAnimation(), []);

      const back = p.locator("#back-to-plan");
      if (await back.isVisible()) await press("#back-to-plan");
      await press("#manage-plan");
      await press("#management [data-tool=copy]");
      await waitIdle();
      assert.equal(await change().count(), 1);
      const receipt = await p.locator("#message").textContent();
      assert.match(receipt, /操作完成/);
      await p.waitForFunction(() => !el("plans").querySelector("[data-created-feedback]"));
      if (visibleCreation) {
        const animation = await rowAnimation();
        assert.equal(animation.length, 1);
        assert.match(animation[0].id, /000000000003$/);
      } else assert.deepEqual(await rowAnimation(), []);

      if (await browsePlans.isVisible()) await press("#browse-plans");
      await press("#refresh");
      await waitIdle();
      await frames();
      assert.equal((await rowAnimation()).length, visibleCreation ? 1 : 0);
      if (await back.isVisible()) await press("#back-to-plan");
      await press("#manage-plan");
      await press("[data-tool=delete]");
      await waitIdle();
      assert.equal(await change().count(), 0);
      assert.equal((await rowAnimation()).length, visibleCreation ? 1 : 0);
      assert.deepEqual(await actions(), ["plans", "plans", "copy", "plans", "plans", "delete", "plans"]);

      await gate("snapshot");
      await press("[data-tool=advanced]");
      await waitGate("snapshot");
      assert.equal(await p.locator("#setting-list").getAttribute("aria-busy"), "true");
      await release("snapshot");
      await p.waitForFunction(() => !el("setting-list").hasAttribute("aria-busy"));
      if (width === 420) {
        const category = p.locator("#category-select");
        const original = await category.inputValue();
        const supportsPicker = await p.evaluate(() =>
          CSS.supports("appearance: base-select") && CSS.supports("selector(::picker(select))") &&
          CSS.supports("overlay: auto") && CSS.supports("transition-behavior: allow-discrete"));
        if (enabled && supportsPicker) {
          assert.equal(await category.evaluate(n => getComputedStyle(n).appearance), "base-select");
          // Chromium does not always bubble picker pseudo-element transition events.
          // Observe the actual painted intermediate and terminal computed styles.
          const trackPicker = () => p.evaluate(() => {
            const samples = window.pickerSamples = [];
            const collect = () => {
              if (window.pickerSamples !== samples || samples.length >= 120) return;
              const n = el("category-select");
              const css = getComputedStyle(n, "::picker(select)");
              samples.push({open:n.matches(":open"), opacity:Number(css.opacity),
                display:css.display, pointer:css.pointerEvents});
              requestAnimationFrame(collect);
            };
            requestAnimationFrame(collect);
          });
          await trackPicker();
          await category.click();
          await p.waitForFunction(() => pickerSamples.some(s => s.open && s.opacity > 0 && s.opacity < 1) &&
            pickerSamples.some(s => s.open && s.opacity === 1));
          await trackPicker();
          await p.keyboard.press("Escape");
          await p.waitForFunction(() => pickerSamples.some(s => !s.open && s.opacity > 0 && s.opacity < 1 &&
            s.pointer === "none") && pickerSamples.some(s => !s.open && s.display === "none")).catch(async err => { console.error(await p.evaluate(() => pickerSamples.slice(0,40))); throw err; });
          assert.equal(await category.evaluate(n => n.matches(":open")), false);
          assert.equal(await category.inputValue(), original);
        } else {
          assert.notEqual(await category.evaluate(n => getComputedStyle(n).appearance), "base-select");
        }
      }
      const ac = p.locator("#setting-list input[data-side=ac]");
      const dc = p.locator("#setting-list input[data-side=dc]");
      const ranges = p.locator("#setting-list input[type=range]");
      assert.equal(await ranges.count(), 0);
      await press("#setting-list .parameter-name");
      const acSlider = ranges.nth(0), dcSlider = ranges.nth(1);
      assert.equal(await acSlider.inputValue(), "20");
      assert.equal(await dcSlider.inputValue(), "10");
      await acSlider.press("End");
      assert.equal(await ac.inputValue(), "100");
      await acSlider.press("ArrowLeft");
      assert.equal(await ac.inputValue(), "95");
      await ac.fill("101");
      assert.equal(await ac.inputValue(), "101");
      assert.equal(await acSlider.isDisabled(), true);
      assert.equal(await acSlider.isVisible(), false);
      assert.equal(await dc.inputValue(), "10");
      await ac.fill("25");
      assert.equal(await acSlider.inputValue(), "25");
      await acSlider.scrollIntoViewIfNeeded();
      const box = await acSlider.boundingBox();
      const y = box.y + box.height / 2;
      await p.mouse.move(box.x + box.width * .25, y);
      await p.mouse.down();
      await p.mouse.move(box.x + box.width * .75, y, {steps:6});
      assert.equal(await ac.inputValue(), await acSlider.inputValue());
      assert.ok(Number(await ac.inputValue()) > 60);
      assert.equal(await dc.inputValue(), "10");
      assert.ok(!(await actions()).includes("saveBatch"));
      await p.mouse.up();
      await ac.fill("25");
      await dc.fill("15");
      await press("#save-all");
      await p.waitForFunction(() => !el("confirm-drafts").disabled);
      await gate("saveBatch");
      await press("#confirm-drafts");
      await waitGate("saveBatch");

      const progress = p.locator("#draft-progress");
      const track = p.locator("#draft-write-step");
      const notify = (stage, current, total, stale = false) => p.evaluate(({stage, current, total, stale}) => {
        window.desktopEvent({type: "batch-progress", requestId: stale ? "stale" : fixture.batch.requestId, stage, current, total});
      }, {stage, current, total, stale});
      assert.match(await progress.textContent(), /正在核对/);
      assert.equal(await track.isVisible(), false);
      await notify("writing", 1, 2, true);
      assert.match(await progress.textContent(), /正在核对/);
      await notify("writing", 1, 2);
      assert.equal(await progress.textContent(), "正在写入 1/2 个值");
      assert.equal(await track.isVisible(), enabled);
      assert.equal(await track.evaluate(node => node.style.getPropertyValue("--completed-writes")), "0");
      assert.equal(await track.getAttribute("aria-hidden"), "true");
      await frames();
      await notify("writing", 2, 2);
      assert.equal(await progress.textContent(), "正在写入 2/2 个值");
      assert.equal(await track.evaluate(node => node.style.getPropertyValue("--completed-writes")), "0.5");
      if (enabled) {
        await p.waitForFunction(() => fixture.transitions.some(e => e.id === "draft-write-step" && e.property === "transform"));
        const out = process.env.PPM_BROWSER_OUTPUT;
        if (out) {
          fs.mkdirSync(out, {recursive: true});
          await p.screenshot({path: path.join(out, `feedback-real-write-step-${width}.png`), animations: "disabled"});
        }
      }
      assert.deepEqual(await actions(), ["plans", "plans", "copy", "plans", "plans", "delete", "plans", "snapshot", "saveBatch"]);
      await notify("readback");
      assert.equal(await progress.textContent(), "正在读回核对");
      assert.equal(await track.isVisible(), false);
      assert.equal(await track.evaluate(node => node.style.getPropertyValue("--completed-writes")), "");
      await release("saveBatch");
      await p.locator("#draft-review").waitFor({state: "hidden"});
      assert.match(await p.locator("#editor-notice").textContent(), /已保存并核对/);
      assert.deepEqual(await actions(), ["plans", "plans", "copy", "plans", "plans", "delete", "plans",
        "snapshot", "saveBatch", "plans", "snapshot"]);
      assert.equal(await p.evaluate(() => el("editor-view").contains(document.activeElement)), true);
      assert.equal(await p.evaluate(() => document.body.scrollWidth <= innerWidth), true);
      if (!enabled) {
        const relevant = await p.evaluate(() => fixture.transitions.filter(e =>
          ["message", "plans", "setting-list", "draft-write-step"].includes(e.id)));
        assert.deepEqual(relevant, []);
      }
      assert.deepEqual(errors, []);
      await p.close();
      console.log("PASS", {reducedMotion, forcedColors, width});
    }
    console.log("Chromium", browser.version());
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
