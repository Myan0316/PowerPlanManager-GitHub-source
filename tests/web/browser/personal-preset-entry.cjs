// Real Chromium + shipped screen; local store and Windows evidence are mocked.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

function desktop() {
  const plan = "00000000-0000-4000-8000-000000000001";
  const originalBase = "aaaaaaaa-aaaa-4aaa-8aaa-aaaaaaaaaaaa";
  const group_id = "7516b95a-f776-4464-8c53-06167f40cc99";
  const setting_id = "3c0bc021-c8a8-4e07-a973-6b14cbcB2b7e".toLowerCase();
  const state = window.testPersonal = {reads: [], saves: [], loads: [], operations: [], lists: 0,
    key: "a".repeat(64), keepKey: "b".repeat(64), originalBase, deletes: [],
    draft: {schema_version: 1, plan_id: originalBase, supply: "dc", changes: [{group_id, setting_id, value: 30, unit: "s"}]}};
  Object.defineProperty(navigator, "clipboard", {get() { throw Error("must not use clipboard"); }});
  window.pywebview = {api: {
    operation: async (...args) => {
      state.operations.push(args);
      if (args[0] !== "appearance") throw Error("unexpected native operation");
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "normal"}};
    },
    plan_overview: async () => ({status: "ready", plans: [{id: plan, name: "当前计划", active: true,
      timeouts: {display: {ac: 30, dc: 30}, sleep: {ac: 60, dc: 60}}}]}),
    list_draft_parameters_locally: async () => ({status: "available", plan_id: plan, settings: [
      {group_id, setting_id, name: "关闭显示器", value_status: "available", unit: "s", ac_value: 60, dc_value: 120,
       allowed_values: {kind: "range", minimum: 0, maximum: 600, step: 5}}
    ]}),
    preview_pasted_draft: async raw => {
      state.reads.push(JSON.parse(raw));
      const parsed = state.reads.at(-1);
      return {status: "preview_only", plan_id: parsed.plan_id, supply: parsed.supply, issues: [], skipped: [],
        changes: [{input_index: 0, name: "关闭显示器", before: 120, after: parsed.changes[0].value, unit: "s"}]};
    },
    save_personal_preset_locally: async (raw, name) => {
      const index = state.saves.push({draft: JSON.parse(raw), name}) - 1;
      if (index === 0) return {status: "cancelled"};
      if (index === 1) return {status: "saved", id: state.key};
      return new Promise(resolve => {
        state.saves[index].answer = status => resolve({status, id: state.key});
      });
    },
    list_personal_presets_locally: async () => {
      state.lists++;
      const saved = state.saves[1];
      const items = saved && !state.removed ? [{id: state.key, name: saved.name,
        plan_id: saved.draft.plan_id, supply: saved.draft.supply, count: 1}] : [];
      if (state.deletionEnabled) {
        if (items.length) items[0].delete_ticket = String(state.lists).padStart(32, "0");
        items.push({id: state.keepKey, name: "不可删除的条目",
          plan_id: originalBase, supply: "dc", count: 1});
      }
      return {status: "ready", items};
    },
    delete_personal_preset_locally: ticket => new Promise(resolve => state.deletes.push({
      ticket, answer: (status, applied = false) => { if (applied) state.removed = true; resolve({status}); },
    })),
    load_personal_preset_locally: id => new Promise(resolve => state.loads.push({
      id, answer: () => resolve({status: "draft_only", draft: state.saves[1].draft})
    })),
    create_local_draft_copy: async () => { throw Error("must not create a power plan"); },
  }};
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY ? {executablePath: process.env.PPM_CHROMIUM_BINARY} : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 420, height: 600}});
    page.setDefaultTimeout(5000);
    const errors = [], network = [];
    page.on("pageerror", e => errors.push(e.message));
    page.on("request", r => { if (/^https?:/.test(r.url())) network.push(r.url()); });
    await page.addInitScript(desktop);
    await page.goto(pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href);
    const panel = page.locator("#panel");
    const open = page.getByRole("button", {name: "辅助定制", exact: true});
    const paste = panel.getByRole("button", {name: "粘贴助手草案"});
    const input = panel.getByRole("textbox", {name: "草案 JSON", exact: true});
    const preview = panel.getByRole("button", {name: "核对并预览"});
    const preserve = panel.locator("summary").getByText("保留这份草案");
    const library = panel.locator("summary").getByText("本机个人预设");
    const name = panel.getByRole("textbox", {name: "个人预设名称"});
    const save = panel.getByRole("button", {name: "保存为本机个人预设"});
    const list = panel.getByRole("button", {name: "查看已保存的个人预设"});
    const choose = panel.getByRole("combobox", {name: "要载入的个人预设"});
    const load = panel.getByRole("button", {name: "载入为草案"});
    const calls = () => page.evaluate(() => ({
      reads: testPersonal.reads.length, saves: testPersonal.saves.length,
      lists: testPersonal.lists, loads: testPersonal.loads.length,
    }));
    const {draft, key, originalBase} = await page.evaluate(() =>
      ({draft: testPersonal.draft, key: testPersonal.key, originalBase: testPersonal.originalBase}));

    await open.click();
    await library.click();
    assert.deepEqual(await calls(), {reads: 0, saves: 0, lists: 0, loads: 0});
    await list.click();
    await panel.getByText("还没有保存的个人预设。", {exact: true}).waitFor();
    await paste.click();
    await input.fill(JSON.stringify(draft));
    assert.equal(await save.count(), 0, "a raw draft is not savable");
    await preview.click();
    await preserve.click();
    await name.fill("电池办公");
    await save.focus();
    await page.keyboard.press("Enter");
    await panel.getByText("已取消，未保存个人预设。", {exact: true}).waitFor();
    assert.equal(await calls().then(x => x.saves), 1);
    await save.click();
    await panel.getByText("个人预设已保存。没有创建、启用或更改电源计划。", {exact: true}).waitFor();
    assert.deepEqual(await page.evaluate(() => testPersonal.saves[1]), {draft, name: "电池办公"});

    await page.keyboard.press("Escape");
    await panel.waitFor({state: "hidden"});
    await open.click();
    await library.click();
    assert.equal(await calls().then(x => x.lists), 1, "opening never reads storage automatically");
    await list.click();
    await choose.selectOption(key);
    await panel.getByText("原基底 GUID：" + originalBase, {exact: true}).waitFor();
    const side = panel.getByRole("combobox", {name: "供电方式"});
    await side.selectOption("ac");
    await load.click();
    await panel.getByText("已有未保存的输入。请先保留或清空草案，再载入。", {exact: true}).waitFor();
    assert.equal(await side.inputValue(), "ac", "a partial guided form must be preserved");
    assert.equal(await calls().then(x => x.loads), 0);
    await side.selectOption("");
    await load.click();
    await page.waitForFunction(() => testPersonal.loads.length === 1);
    await choose.selectOption("");
    await page.evaluate(() => testPersonal.loads[0].answer());
    assert.equal(await input.count(), 0, "stale receipt must not replace the current editor");
    await choose.selectOption(key);
    await load.click();
    await page.waitForFunction(() => testPersonal.loads.length === 2);
    await page.evaluate(async () => {
      await window.desktopEvent({type: "visibility", visible: false});
      await window.desktopEvent({type: "visibility", visible: true});
      testPersonal.loads[1].answer();
    });
    assert.equal(await input.count(), 0, "hide/show must invalidate a pending load");
    await list.click();
    await choose.selectOption(key);
    await load.click();
    await page.waitForFunction(() => testPersonal.loads.length === 3);
    await paste.click();
    const userInput = JSON.stringify({...draft, changes: [{...draft.changes[0], value: 55}]});
    await input.fill(userInput);
    await page.evaluate(() => testPersonal.loads[2].answer());
    await panel.getByText("草案编辑已变化，未载入。请先处理当前草案，再重试。", {exact: true}).waitFor();
    assert.equal(await input.inputValue(), userInput, "an old load must never overwrite a newer editor");
    await load.click();
    await panel.getByText("已有未保存的输入。请先保留或清空草案，再载入。", {exact: true}).waitFor();
    assert.equal(await input.inputValue(), userInput);
    assert.equal(await calls().then(x => x.loads), 3, "dirty editor prevents dispatch");

    await input.fill("");
    await load.click();
    await page.waitForFunction(() => testPersonal.loads.length === 4);
    // Even edits reverted before the reply invalidate the original permit.
    await input.fill(userInput);
    await input.fill("");
    await page.evaluate(() => testPersonal.loads[3].answer());
    await panel.getByText("草案编辑已变化，未载入。请先处理当前草案，再重试。", {exact: true}).waitFor();
    assert.equal(await input.inputValue(), "");

    await load.click();
    await page.waitForFunction(() => testPersonal.loads.length === 5);
    await page.evaluate(() => testPersonal.loads[4].answer());
    await panel.getByText("已载入草案，未预览或应用。下一步点击“核对并预览”。", {exact: true}).waitFor();
    assert.deepEqual(JSON.parse(await input.inputValue()), draft);
    assert.equal(await input.evaluate(el => document.activeElement === el), true);
    assert.deepEqual(await calls(), {reads: 1, saves: 2, lists: 3, loads: 5});
    await panel.getByText("已载入草案，未预览或应用。下一步点击“核对并预览”。", {exact: true}).waitFor();
    await preview.click();
    await preserve.waitFor();
    assert.deepEqual(await page.evaluate(() => testPersonal.reads[1]), draft);

    await preserve.click();
    const waiting = panel.getByText("请在本机确认保存草案。", {exact: true});
    const uncertain = panel.getByText("暂时无法确认保存结果。请到个人预设列表核对，不要重复保存。", {exact: true});
    const savedReceipt = panel.getByText("个人预设已保存。没有创建、启用或更改电源计划。", {exact: true});
    const beginSave = async value => {
      const index = (await calls()).saves;
      await name.fill(value);
      await save.click();
      await waiting.waitFor();
      await page.waitForFunction(i => Boolean(testPersonal.saves[i]?.answer), index);
      return index;
    };
    const answer = (i, status = "saved") => page.evaluate(([index, outcome]) =>
      testPersonal.saves[index].answer(outcome), [i, status]);
    const desktopVisible = value => page.evaluate(visible => window.desktopEvent({type: "visibility", visible}), value);
    const documentVisible = visible => page.evaluate(value => {
      Object.defineProperty(document, "hidden", {configurable: true, get: () => !value});
      document.dispatchEvent(new Event("visibilitychange"));
    }, visible);
    for (const visibility of [desktopVisible, documentVisible]) {
      let index = await beginSave("隐藏时返回");
      await visibility(false);
      await answer(index);
      await visibility(true);
      await uncertain.waitFor();
      assert.equal(await waiting.count(), 0);
      assert.equal(await savedReceipt.count(), 0);
      assert.equal((await calls()).saves, index + 1, "hide/show may not retry");

      index = await beginSave("重显后返回");
      await visibility(false);
      await visibility(true);
      await answer(index);
      await uncertain.waitFor();
      assert.equal(await waiting.count(), 0);
      assert.equal(await savedReceipt.count(), 0);
      assert.equal((await calls()).saves, index + 1);
    }

    let index = await beginSave("折叠前");
    await preserve.click();
    await preserve.click();
    await answer(index);
    await uncertain.waitFor();
    assert.equal(await savedReceipt.count(), 0);

    index = await beginSave("改名之前");
    await name.fill("新名字");
    await uncertain.waitFor();
    await answer(index);
    assert.equal(await savedReceipt.count(), 0);

    index = await beginSave("编辑之前");
    await input.fill(userInput);
    await answer(index);
    assert.equal(await waiting.count(), 0);
    assert.equal(await savedReceipt.count(), 0);
    assert.equal(await input.inputValue(), userInput);
    assert.equal((await calls()).saves, index + 1);

    await preview.click();
    await preserve.click();
    index = await beginSave("关窗之前");
    await page.keyboard.press("Escape");
    await panel.waitFor({state: "hidden"});
    await open.click();
    await paste.click();
    await input.fill(userInput);
    await preview.click();
    await preserve.click();
    const newer = await beginSave("新一轮");
    await answer(index);
    await waiting.waitFor();
    assert.equal(await save.isEnabled(), false, "old finally cannot release a newer confirmation");
    assert.equal(await savedReceipt.count(), 0);
    await answer(newer, "cancelled");
    await panel.getByText("已取消，未保存个人预设。", {exact: true}).waitFor();
    assert.equal((await calls()).saves, newer + 1, "no extra check or save was dispatched");

    // Deletion sits with saved items, not with the open draft or plan actions.
    await page.evaluate(() => { testPersonal.deletionEnabled = true; });
    await library.click();
    const remove = panel.getByRole("button", {name: "删除所选预设"});
    const removeWait = panel.getByText("请在本机确认是否删除这份个人预设。", {exact: true});
    const removeUnknown = panel.getByText("暂时无法确认删除结果。请重新查看个人预设列表，不要重复删除。", {exact: true});
    const removed = panel.getByText("个人预设已删除，没有更改电源计划。", {exact: true});
    const deletionState = () => page.evaluate(() => ({deletes: testPersonal.deletes.length, lists: testPersonal.lists}));
    const startDelete = async () => {
      const {deletes, lists} = await deletionState();
      await list.click();
      await choose.selectOption(key);
      await remove.click();
      await removeWait.waitFor();
      assert.equal(await remove.isDisabled(), true);
      assert.equal(await choose.isDisabled(), true);
      assert.equal(await list.isDisabled(), true);
      assert.deepEqual(await deletionState(), {deletes: deletes + 1, lists: lists + 1});
      assert.equal(await page.evaluate(i => testPersonal.deletes[i].ticket, deletes),
        String(lists + 1).padStart(32, "0"));
      return deletes;
    };
    const answerDelete = (idx, status, applied = false) => page.evaluate(([i, result, effect]) =>
      testPersonal.deletes[i].answer(result, effect), [idx, status, applied]);

    let deleting = await startDelete();
    await answerDelete(deleting, "cancelled");
    await panel.getByText("已取消，未删除个人预设。请重新查看列表。", {exact: true}).waitFor();
    assert.equal(await choose.count(), 0);
    assert.equal(await input.inputValue(), userInput);

    for (const beforeShow of [true, false]) {
      deleting = await startDelete();
      await desktopVisible(false);
      if (beforeShow) await answerDelete(deleting, "deleted");
      await desktopVisible(true);
      if (!beforeShow) await answerDelete(deleting, "deleted");
      await removeUnknown.waitFor();
      assert.equal(await removed.count(), 0, "old delete receipt must not be shown");
      assert.equal(await removeWait.count(), 0);
      assert.equal(await input.inputValue(), userInput);
      assert.equal((await deletionState()).deletes, deleting + 1, "no implicit retry");
    }

    deleting = await startDelete();
    await library.evaluate(summary => { summary.parentElement.open = false; summary.parentElement.open = true; });
    await answerDelete(deleting, "deleted");
    await removeUnknown.waitFor();
    assert.equal(await removeWait.count(), 0);
    assert.equal(await removed.count(), 0);

    deleting = await startDelete();
    await answerDelete(deleting, "outcome_unknown");
    await removeUnknown.waitFor();
    assert.equal(await remove.count(), 0);
    assert.equal((await deletionState()).deletes, deleting + 1);

    deleting = await startDelete();
    const listBeforeResult = (await deletionState()).lists;
    await answerDelete(deleting, "deleted", true);
    await removed.waitFor();
    await choose.getByRole("option", {name: /不可删除的条目/}).waitFor({state: "attached"});
    assert.equal((await deletionState()).lists, listBeforeResult + 1);
    assert.equal(await choose.locator("option[value='" + key + "']").count(), 0);
    assert.equal(await remove.count(), 0, "no deletion control for an unverified item");
    assert.equal(await input.inputValue(), userInput, "deleting a saved copy never changes the open editor");

    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
    assert.ok((await page.evaluate(() => testPersonal.operations)).every(([operation]) => operation === "appearance"));
    console.log("Personal preset: confirmed local save, explicit list, stale-safe draft-only load, fresh preview and stale-safe single deletion passed.");
  } finally { await browser.close(); }
})().catch(error => { console.error(error); process.exitCode = 1; });
