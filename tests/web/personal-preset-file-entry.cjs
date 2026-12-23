const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");

function fixture() {
  const base = "00000000-0000-4000-8000-000000000001";
  const group_id = "7516b95a-f776-4464-8c53-06167f40cc99";
  const setting_id = "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e";
  const key = "a".repeat(64);
  const draft = {schema_version: 1, plan_id: base, supply: "dc", changes: [
    {group_id, setting_id, value: 30, unit: "s"},
  ]};
  const state = window.draftFileFixture = {key, draft, imports: [], exports: [], reads: 0, lists: 0};
  window.pywebview = {api: {
    operation: async action => {
      if (action !== "appearance") throw Error("unexpected indirect operation " + action);
      return {value: {Mode: "Light", Accent: "Ocean", Workspace: "normal"}};
    },
    plan_overview: async () => ({status: "ready", plans: [{id: base, name: "原电源计划", active: true,
      timeouts: {display: {ac: 30, dc: 30}, sleep: {ac: 60, dc: 60}}}]}),
    list_draft_parameters_locally: async () => ({status: "available", plan_id: base, settings: [
      {group_id, setting_id, name: "关闭显示器", value_status: "available", unit: "s", ac_value: 60, dc_value: 120,
       allowed_values: {kind: "range", minimum: 0, maximum: 600, step: 5}},
    ]}),
    list_personal_presets_locally: async () => ({status: "ready", items: [{id: key, name: "原草案",
      plan_id: base, supply: "dc", count: 1, export_ticket: String(++state.lists).padStart(32, "0")}]}),
    load_personal_preset_locally: async () => { throw Error("not the file import"); },
    import_personal_preset_file_locally: (...args) => new Promise(resolve => {
      if (args.length) throw Error("import must not accept any renderer value or path");
      state.imports.push(answer => resolve({status: answer, name: "外部原草案", draft}));
    }),
    export_personal_preset_file_locally: (...args) => new Promise(resolve => {
      if (args.length !== 1 || args[0].length !== 32) throw Error("export must accept only one selection ticket");
      state.exports.push({ticket: args[0], answer: status => resolve({status})});
    }),
    preview_pasted_draft: async () => { state.reads++; throw Error("must explicitly request preview"); },
  }};
}

(async () => {
  const browser = await chromium.launch({...(process.env.PPM_CHROMIUM_BINARY ?
    {executablePath: process.env.PPM_CHROMIUM_BINARY} : {channel: "chrome"}), headless: true});
  try {
    const page = await browser.newPage({viewport: {width: 440, height: 650}, reducedMotion: "reduce"});
    page.setDefaultTimeout(7000);
    const errors = [], network = [];
    page.on("pageerror", error => errors.push(error.message));
    page.on("request", req => { if (/^https?:/.test(req.url())) network.push(req.url()); });
    await page.addInitScript(fixture);
    await page.goto(pathToFileURL(path.resolve(__dirname, "../../src/web/index.html")).href);
    await page.getByRole("button", {name: "辅助定制", exact: true}).click();
    const panel = page.locator("#panel");
    const summary = panel.locator("summary").getByText("本机个人预设");
    await summary.click();
    const entry = panel.getByRole("button", {name: "从文件载入草案"});
    const select = panel.getByRole("combobox", {name: "要载入的个人预设"});
    const list = panel.getByRole("button", {name: "查看已保存的个人预设"});
    const exportFile = panel.getByRole("button", {name: "导出所选草案"});
    const input = panel.getByRole("textbox", {name: "草案 JSON", exact: true});
    const paste = panel.getByRole("button", {name: "粘贴助手草案"});
    const text = value => panel.getByText(value, {exact: true});
    const state = () => page.evaluate(() => ({
      imports: draftFileFixture.imports.length, exports: draftFileFixture.exports.length,
      lists: draftFileFixture.lists, reads: draftFileFixture.reads,
    }));
    const {key, draft} = await page.evaluate(() => ({key: draftFileFixture.key, draft: draftFileFixture.draft}));
    const startImport = async () => {
      const index = (await state()).imports;
      await entry.click();
      await text("请在本机选择个人草案文件。").waitFor();
      await page.waitForFunction(i => Boolean(draftFileFixture.imports[i]), index);
      return index;
    };
    const answerImport = (i, status) => page.evaluate(([index, value]) =>
      draftFileFixture.imports[index](value), [i, status]);
    const visibility = value => page.evaluate(visible => window.desktopEvent({type: "visibility", visible}), value);
    let index = await startImport();
    await answerImport(index, "base_missing");
    await text("这台电脑没有文件中的原电源计划，未载入。不会自动替换成其他计划。").waitFor();
    assert.equal(await input.count(), 0);

    index = await startImport();
    await paste.click();
    await input.fill("我自己的未保存草案");
    await answerImport(index, "draft_only");
    await text("草案编辑已变化，未载入文件。").waitFor();
    assert.equal(await input.inputValue(), "我自己的未保存草案");
    await entry.click();
    await text("已有未保存的输入。请先保留或清空，再从文件载入。").waitFor();
    assert.equal((await state()).imports, index + 1);
    await input.fill("");

    index = await startImport();
    await visibility(false);
    await visibility(true);
    await answerImport(index, "draft_only");
    assert.equal(await input.inputValue(), "");
    assert.equal(await text("请在本机选择个人草案文件。").count(), 0);

    index = await startImport();
    await answerImport(index, "draft_only");
    await text("文件已载入为草案，未保存或应用。下一步点击“核对并预览”。").waitFor();
    assert.deepEqual(JSON.parse(await input.inputValue()), draft);
    assert.equal((await state()).reads, 0);

    const startExport = async () => {
      const last = await state();
      await list.click();
      await select.selectOption(key);
      await exportFile.click();
      await text("请在本机选择新草案文件的保存位置。").waitFor();
      assert.equal(await list.isDisabled(), true);
      assert.equal(await select.isDisabled(), true);
      assert.equal(await page.evaluate(i => draftFileFixture.exports[i].ticket, last.exports),
        String(last.lists + 1).padStart(32, "0"));
      return last.exports;
    };
    const answerExport = (i, status) => page.evaluate(([index, value]) =>
      draftFileFixture.exports[index].answer(value), [i, status]);
    index = await startExport();
    await answerExport(index, "exists");
    await text("该文件已存在，原文件未改动。请重新查看列表后选择新文件名。").waitFor();
    assert.equal(await exportFile.isDisabled(), true);
    index = await startExport();
    await answerExport(index, "changed");
    await text("所选预设已变化，未导出。请重新查看列表。").waitFor();
    index = await startExport();
    await answerExport(index, "cleanup_unknown");
    await text("导出结果未确认。所选文件夹可能留有以 .ppm-draft- 开头的临时草案，请先核对，不要直接重试。").waitFor();
    assert.equal(await exportFile.isDisabled(), true);
    assert.equal((await state()).exports, index + 1, "an uncertain cleanup must not retry export");
    assert.deepEqual(JSON.parse(await input.inputValue()), draft);
    index = await startExport();
    await answerExport(index, "exported");
    await text("已导出个人草案文件。没有改动个人预设或电源计划。").waitFor();
    index = await startExport();
    await visibility(false);
    await visibility(true);
    await answerExport(index, "exported");
    await text("无法确认是否已导出。请先查看所选位置是否出现草案文件。").waitFor();
    assert.equal(await text("已导出个人草案文件。没有改动个人预设或电源计划。").count(), 0);
    assert.equal((await state()).exports, index + 1);
    assert.deepEqual(JSON.parse(await input.inputValue()), draft, "export never edits the active draft");
    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
    console.log("Personal draft files: explicit export/import, exact ticket, unavailable base, no application, stale views passed.");
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
