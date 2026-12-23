// Real Chromium interaction with the shipped renderer and a mocked Windows preview bridge.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

function mockDesktop() {
  const id = "00000000-0000-4000-8000-000000000001";
  const group_id = "54533251-82be-4824-96c1-47b60b740d00";
  const max = "bc5038f7-23e0-4960-96da-33abaf5935ec";
  const min = "893dee8e-2bef-41e0-89c6-b55d0929964c";
  const known = {[max]: "最大处理器状态", [min]: "最小处理器状态"};
  const state = window.testDraft = {calls: [], operations: [], id, group_id, max, min};
  Object.defineProperty(navigator, "clipboard", {get() { throw Error("clipboard must not be accessed"); }});
  window.pywebview = {api: {
    operation: async (...args) => {
      state.operations.push(args);
      if (args[0] !== "appearance") throw Error("unexpected native operation");
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "normal"}};
    },
    plan_overview: async () => ({status: "ready", plans: [{id, name: "测试计划", active: true,
      timeouts: {display: {ac: 30, dc: 30}, sleep: {ac: 60, dc: 60}}}]}),
    list_draft_parameters_locally: async () => ({
      status: "available", plan_id: id, settings: Object.entries(known).map(([setting_id, name]) => ({
        group_id, setting_id, name, value_status: "available", unit: "%", ac_value: 50, dc_value: 60,
        allowed_values: {kind: "range", minimum: 0, maximum: 100, step: 1}
      }))
    }),
    preview_pasted_draft: raw => new Promise((resolve, reject) => {
      state.calls.push({
        raw,
        accept() {
          if ((raw.match(/"schema_version"\s*:/g) || []).length !== 1) {
            reject(Error("duplicate field rejected by strict Windows backend"));
            return;
          }
          const draft = JSON.parse(raw);
          resolve({status: "preview_only", plan_id: draft.plan_id, supply: draft.supply, issues: [], skipped: [],
            changes: draft.changes.map((entry, input_index) => ({
              name: known[entry.setting_id], input_index, before: draft.supply === "ac" ? 50 : 60,
              after: entry.value, unit: entry.unit
            }))});
        },
        reject() { reject(Error("private backend fault not for display")); }
      });
    })
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath: process.env.PPM_CHROMIUM_BINARY}
    : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 475, height: 620}});
    page.setDefaultTimeout(5000);
    const errors = [];
    page.on("pageerror", error => errors.push(error.message));
    const web = path.resolve(__dirname, "../../src/web");
    await page.addInitScript(mockDesktop);
    await page.goto(pathToFileURL(path.join(web, "index.html")).href);
    if (!await page.evaluate(() => typeof appendPersonalDraftPreview === "function"))
      await page.addScriptTag({path: path.join(web, "personal-draft.js")});
    const draftButton = page.getByRole("button", {name: "辅助定制", exact: true});
    const dialog = page.locator("#panel");
    const output = dialog.locator(".draft-assistant-result");
    const keep = dialog.locator("summary").filter({hasText: "保留这份草案"});
    const form = dialog.getByRole("textbox", {name: "草案 JSON", exact: true});
    const formTab = dialog.getByRole("button", {name: "粘贴助手草案"});
    const guidedTab = dialog.getByRole("button", {name: "在本机填写"});
    const source = dialog.getByRole("combobox", {name: "供电方式"});
    const parameter = dialog.getByRole("combobox", {name: "要调整的参数"});
    const target = dialog.getByRole("spinbutton", {name: /目标值/});
    const preview = dialog.getByRole("button", {name: "核对并预览"});
    const {id, group_id, max, min} = await page.evaluate(() => {
      const {id, group_id, max, min} = testDraft;
      return {id, group_id, max, min};
    });
    const setting = setting_id => ({group_id, setting_id, value: 75, unit: "%"});
    const proposal = changes => ({schema_version: 1, plan_id: id, supply: "ac", changes});
    const draftA = JSON.stringify(proposal([setting(max)]));
    const draftB = JSON.stringify(proposal([setting(min)]));
    const duplicate = draftA.replace('"schema_version":1', '"schema_version":1,"schema_version":1');
    let call = 0;
    async function submit(expected) {
      const current = call++;
      await preview.click();
      await page.waitForFunction(i => testDraft.calls.length > i, current);
      assert.equal(await page.evaluate(i => testDraft.calls[i].raw, current), expected);
      assert.equal(await keep.count(), 0);
      return current;
    }
    function answer(i, method = "accept") {
      return page.evaluate(([index, action]) => testDraft.calls[index][action](), [i, method]);
    }
    async function readExport(expected) {
      await keep.waitFor();
      await keep.focus();
      await page.keyboard.press("Space");
      const json = dialog.getByRole("textbox", {name: "已核对的草案 JSON", exact: true});
      const select = dialog.getByRole("button", {name: "选中草案 JSON"});
      assert.equal(await json.isEditable(), false);
      assert.deepEqual(JSON.parse(await json.inputValue()), JSON.parse(expected));
      await select.focus();
      await page.keyboard.press("Enter");
      assert.equal(await json.evaluate(box => document.activeElement === box &&
        box.selectionStart === 0 && box.selectionEnd === box.value.length), true);
    }
    await draftButton.click();
    await source.selectOption("ac");
    await parameter.selectOption("0");
    await target.fill("75");
    const gA = await submit(draftA);
    await parameter.selectOption("1");
    await target.fill("75");
    const gB = await submit(draftB);
    await answer(gA);
    assert.equal(await keep.count(), 0, "same amount in a different guided parameter cannot consume A");
    await answer(gB);
    await readExport(draftB);
    await target.fill("76");
    assert.equal(await keep.count(), 0, "editing clears the rendered export");
    await target.fill("75");
    const gOld = await submit(draftB);
    await formTab.click();
    await answer(gOld);
    assert.equal(await keep.count(), 0, "switching tabs invalidates guided pending work");

    await form.fill(draftA);
    const old = await submit(draftA);
    await form.fill(draftB);
    await form.fill(draftA);
    await answer(old);
    assert.equal(await keep.count(), 0, "A → B → A is still a new revision");
    const pastA = await submit(draftA);
    await form.fill(duplicate);
    const bad = await submit(duplicate);
    await answer(pastA);
    assert.equal(await keep.count(), 0, "an accepted A must not lend approval to duplicate-key JSON");
    await answer(bad);
    await output.getByText(/无法核对草案/).waitFor();
    assert.equal(await keep.count(), 0);
    await form.fill(draftB);
    const oldSameValue = await submit(draftB);
    await form.fill(draftA);
    const good = await submit(draftA);
    await answer(good);
    await readExport(draftA);
    await answer(oldSameValue, "reject");
    assert.equal(await keep.count(), 1, "stale failure must not repaint or erase current export");
    assert.doesNotMatch(await output.textContent(), /private backend fault|无法核对草案/);

    const both = JSON.stringify(proposal([setting(max), setting(min)]));
    await form.fill(both);
    await answer(await submit(both));
    await keep.waitFor();
    await output.getByRole("button", {name: "移除：最大处理器状态"}).click();
    await page.waitForFunction(i => testDraft.calls.length > i, call);
    assert.equal(await keep.count(), 0, "removing an item clears prior export before fresh verification");
    const reduced = call++;
    assert.equal(await page.evaluate(i => testDraft.calls[i].raw, reduced), draftB);
    await answer(reduced);
    await readExport(draftB);
    await output.getByRole("button", {name: "移除：最小处理器状态"}).click();
    await output.getByText(/已移除最后一项/).waitFor();
    assert.equal(await keep.count(), 0);
    await form.fill(draftA);
    await answer(await submit(draftA));
    await keep.waitFor();
    await page.keyboard.press("Escape");
    await dialog.waitFor({state: "hidden"});
    assert.equal(await keep.count(), 0, "Escape clears rendered JSON");
    await draftButton.click();
    await formTab.click();
    await form.fill(draftA);
    const inClosed = await submit(draftA);
    await dialog.getByRole("button", {name: "关闭", exact: true}).click();
    await draftButton.click();
    await formTab.click();
    await form.fill(draftB);
    const reopened = await submit(draftB);
    await answer(inClosed);
    assert.equal(await keep.count(), 0, "old dialog callback cannot populate reopened dialog");
    await answer(reopened);
    await readExport(draftB);
    await guidedTab.click();
    assert.equal(await keep.count(), 0, "switching tabs clears the rendered export");
    assert.deepEqual(await page.evaluate(() => testDraft.operations.map(args => args[0])), ["appearance"]);
    assert.deepEqual(errors, []);
    console.log("Personal draft UI: exact requests, both modes, manual selection, stale/rejection and no-side-effect guards passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
