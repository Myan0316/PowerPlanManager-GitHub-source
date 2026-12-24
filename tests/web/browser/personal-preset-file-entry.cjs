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
  const target = "00000000-0000-4000-8000-000000000002";
  const other = "00000000-0000-4000-8000-000000000003";
  const state = window.draftFileFixture = {key, draft, target, other, imports: [], exports: [],
    previews: [], loads: [], cancels: [], reads: 0, lists: 0};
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
      state.imports.push(answer => resolve(answer === "offer"
        ? {status: "base_missing_rebase", source_id: base, supply: "dc",
          ticket: String(state.imports.length).padStart(32, "0"),
          plans: [{id: target, label: "本机平衡", active: true}, {id: other, label: "本机节能", active: false}]}
        : {status: answer, name: "外部原草案", draft}));
    }),
    preview_personal_preset_rebase_locally: (...args) => new Promise(resolve => {
      if (args.length !== 2 || args[0].length !== 32 || ![target, other].includes(args[1])) throw Error("bad preview scope");
      const [ticket, id] = args;
      state.previews.push({ticket, id, answer: (status) => resolve({status, source_id: base, target_id: id,
        supply: "dc", rows: [{name: "关闭显示器", before: 120, after: 30, unit: "s",
          state: status === "review_ready" ? "difference" : "out_of_domain"}],
        issues: status === "review_ready" ? [] : ["目标超出范围，不进行钳制。"]})});
    }),
    load_personal_preset_rebase_locally: (...args) => new Promise(resolve => {
      if (args.length !== 1 || args[0].length !== 32) throw Error("load must use the original selection ticket");
      state.loads.push({ticket: args[0], answer: status => resolve({status,
        draft: status === "draft_only" ? {...draft, plan_id: state.previews.at(-1).id} : null})});
    }),
    cancel_personal_preset_rebase_locally: async (...args) => {
      if (args.length !== 1 || args[0].length !== 32) throw Error("cancel must use the original selection ticket");
      state.cancels.push(args[0]);
    },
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
    await page.goto(pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href);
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
      previews: draftFileFixture.previews.length, loads: draftFileFixture.loads.length,
      cancels: draftFileFixture.cancels.slice(),
    }));
    const {key, draft, target, other} = await page.evaluate(() => {
      const {key, draft, target, other} = draftFileFixture; return {key, draft, target, other};
    });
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
    await text("无法在这台电脑找到文件中的原电源计划，未载入。不会自动替换成其他计划。").waitFor();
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
    const pick = panel.getByRole("combobox", {name: "新基底（不是原计划）"});
    const preview = panel.getByRole("button", {name: "核对替代计划"});
    const load = panel.getByRole("button", {name: "载入为未保存草案"});
    const cancel = panel.getByRole("button", {name: "取消迁移"});
    const answer = (kind, i, status) => page.evaluate(([collection, index, value]) =>
      draftFileFixture[collection][index].answer(value), [kind, i, status]);
    async function offer() {
      const i = await startImport();
      await answerImport(i, "offer");
      await pick.waitFor();
      assert.equal(await pick.inputValue(), "");
      assert.equal(await preview.isDisabled(), true);
      return String(i + 1).padStart(32, "0");
    }
    async function startPreview(id) {
      const i = (await state()).previews;
      await pick.selectOption(id);
      await preview.click();
      await text("正在核对替代计划的参数和供电侧…").waitFor();
      assert.equal(await pick.isDisabled(), true);
      return i;
    }
    async function startLoad() {
      const i = (await state()).loads;
      await load.click();
      await text("正在重新核对所选文件和替代计划…").waitFor();
      return i;
    }

    await input.fill("");
    let ticket = await offer();
    let round = await startPreview(target);
    await answer("previews", round, "review_blocked");
    await text("关闭显示器：120s → 30s（目标超出本机可用值）").waitFor();
    assert.equal(await load.count(), 0);
    assert.equal(await input.inputValue(), "");
    await cancel.click();
    assert.ok((await state()).cancels.includes(ticket));

    ticket = await offer();
    round = await startPreview(other);
    await answer("previews", round, "review_ready");
    await load.waitFor();
    const late = await startLoad();
    await input.fill("已有不同的草案，不能覆盖");
    await text("草案编辑已变化，未载入文件。").waitFor();
    await answer("loads", late, "draft_only");
    assert.equal(await input.inputValue(), "已有不同的草案，不能覆盖");
    assert.ok((await state()).cancels.includes(ticket));

    await input.fill("");
    ticket = await offer();
    const oldPreview = await startPreview(target);
    await visibility(false);
    await visibility(true);
    assert.equal(await pick.count(), 0);
    assert.ok((await state()).cancels.includes(ticket));
    ticket = await offer();
    round = await startPreview(other);
    await answer("previews", oldPreview, "review_ready");
    assert.equal(await load.count(), 0);
    await answer("previews", round, "review_ready");
    await text("关闭显示器：120s → 30s（不同）").waitFor();
    assert.equal(await input.inputValue(), "");
    const finished = await startLoad();
    await answer("loads", finished, "draft_only");
    await text("已载入为未保存草案，基底已换成本机所选计划。下一步仍需点击“核对并预览”；没有更改电源设置。").waitFor();
    assert.deepEqual(JSON.parse(await input.inputValue()), {...draft, plan_id: other});
    assert.equal(await page.evaluate(i => draftFileFixture.loads[i].ticket, finished), ticket);
    assert.equal(await page.evaluate(i => draftFileFixture.previews[i].ticket, round), ticket);
    assert.equal((await state()).reads, 0, "no automatic application preview");

    await input.fill("");
    await page.evaluate(() => { delete window.pywebview.api.preview_personal_preset_rebase_locally; });
    index = await startImport();
    await answerImport(index, "base_missing");
    await text("无法在这台电脑找到文件中的原电源计划，未载入。不会自动替换成其他计划。").waitFor();
    assert.equal(await pick.count(), 0);
    assert.equal(await input.inputValue(), "");
    assert.deepEqual(errors, []);
    assert.deepEqual(network, []);
    console.log("Personal draft files: explicit export/import, reviewed replacement base, stale/cancelled views, no application passed.");
  } finally { await browser.close(); }
})().catch(e => { console.error(e); process.exitCode = 1; });
