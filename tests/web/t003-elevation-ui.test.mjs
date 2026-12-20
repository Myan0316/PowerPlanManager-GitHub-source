// T003 simulated-bridge interaction test: Windows authorization cancellation
// and unknown-result states must keep the advanced-settings draft.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";
import {FakeDocument, FakeNode} from "./fake-dom.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const settle = async (times = 10) => { for (let index = 0; index < times; index++) await tick(); };

function make(document, tag, properties = {}, children = []) {
  const node = document.createElement(tag);
  if (properties.id) node.id = properties.id;
  if (properties.className) node.className = properties.className;
  if (properties.text !== undefined) node.textContent = properties.text;
  for (const [name, value] of Object.entries(properties.attrs || {})) node.setAttribute(name, value);
  for (const name of ["type", "value", "checked", "disabled", "hidden", "min", "max", "step"]) {
    if (name in properties) node[name] = properties[name];
  }
  for (const child of children) node.append(child);
  return node;
}

function buildFixture(document) {
  document.body.append(make(document, "main", {}, [
    make(document, "p", {id: "message", attrs: {role: "status"}})
  ]));
  const form = make(document, "form", {attrs: {method: "dialog"}}, [
    make(document, "h2", {id: "panel-title"}),
    make(document, "button", {id: "close-panel", value: "close", text: "关闭"})
  ]);
  document.body.append(make(document, "dialog", {id: "panel"}, [
    form,
    make(document, "section", {id: "panel-body"}),
    make(document, "p", {id: "panel-message", attrs: {role: "status"}})
  ]));

  const editor = make(document, "template", {id: "editor-template"});
  editor.content = document.createDocumentFragment();
  editor.content.append(
    make(document, "input", {id: "search", type: "search"}),
    make(document, "input", {id: "hidden-settings", type: "checkbox"}),
    make(document, "p", {id: "draft-status", text: "无待保存修改"}),
    make(document, "button", {id: "save-all", disabled: true}),
    make(document, "nav", {id: "category-nav"}),
    make(document, "p", {id: "setting-count"}),
    make(document, "div", {id: "setting-list"}),
    make(document, "p", {id: "setting-info"}),
    make(document, "p", {id: "setting-guid"}),
    make(document, "label", {id: "raw-label", hidden: true}, [
      make(document, "input", {id: "raw", type: "checkbox"})
    ]),
    make(document, "span", {id: "ac-field"}),
    make(document, "span", {id: "dc-field"}),
    make(document, "button", {id: "save-setting", disabled: true, text: "保存当前项"}),
    make(document, "button", {id: "visibility", text: "管理 Windows 隐藏项"}),
    make(document, "p", {id: "save-scope"})
  );
  document.body.append(editor);
  return document;
}

const setting = {
  GroupId: "7516b95f-f776-4464-8c53-06167f40cc99",
  GroupName: "显示",
  SettingId: "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
  Name: "关闭显示器后",
  AcValue: 600, DcValue: 300, Min: 0, Max: 4294967295, Increment: 1,
  Unit: "秒", Choices: [], ReadOnlyReason: null
};
const key = setting.GroupId + "/" + setting.SettingId;
const otherSetting = {...setting, SettingId: "309dce9b-bef4-4119-9921-a851fb12f0f4",
  Name: "另一个设置", AcValue: 20, DcValue: 10, Max: 100, Unit: ""};
const otherKey = otherSetting.GroupId + "/" + otherSetting.SettingId;
const plan = {id: "381b4222-f694-41f0-9685-ff5bb260df2e", name: "平衡", active: true,
  timeouts: {display: {ac: 600, dc: 300}, sleep: {ac: 1800, dc: 900}}};

const state = {
  saveError: null, saveCalls: 0, saveRequests: [], draftMarks: [], updated: 0,
  unknown: false, listError: null, listCalls: 0, snapshotCalls: 0, enforceExpected: false
};
const api = {
  operation(action, values) {
    if (action === "snapshot") {
      state.snapshotCalls++;
      return Promise.resolve({value: {
        Settings: [structuredClone(setting), structuredClone(otherSetting)], SettingsError: "", RawOutput: ""
      }});
    }
    if (action === "save") {
      state.saveCalls++;
      state.saveRequests.push(structuredClone(values));
      if (state.unknown) return Promise.reject(new Error("上次写操作的结果未确认，请先刷新并核对。"));
      if (state.saveError) {
        state.unknown = state.saveError.includes("结果未确认");
        return Promise.reject(new Error(state.saveError));
      }
      const current = [setting, otherSetting].find(item => item.SettingId === values.setting.SettingId);
      if (state.enforceExpected && (current.AcValue !== values.setting.AcValue ||
          current.DcValue !== values.setting.DcValue)) {
        return Promise.reject(new Error("设置已被其他来源修改，已停止保存。"));
      }
      current.AcValue = Number(values.ac);
      current.DcValue = Number(values.dc);
      return Promise.resolve({value: {
        BackupPath: "C:\\Backups\\elevation.pow", Changed: true
      }});
    }
    return Promise.reject(new Error("未知模拟操作：" + action));
  },
  mark_draft(value) { state.draftMarks.push(value); },
  list_plans() {
    state.listCalls++;
    if (state.listError) return Promise.reject(new Error(state.listError));
    state.unknown = false;
    return [plan];
  }
};

const document = buildFixture(new FakeDocument());
const optionClass = class Option extends FakeNode {
  constructor(label, value) {
    super(document, "option");
    this.textContent = label;
    this.value = String(value);
  }
};
const context = vm.createContext({
  console, setTimeout, clearTimeout, structuredClone,
  setInterval: () => 0, clearInterval() {},
  document,
  location: {protocol: "http:"},
  matchMedia: () => ({matches: false, addEventListener() {}}),
  confirm: () => true,
  Option: optionClass,
  api,
  plans: [plan],
  selected: plan.id,
  update: async () => { state.updated++; },
  duration: value => String(value) + " 秒",
  el: id => document.getElementById(id)
});
context.window = context;
context.addEventListener = () => {};
context.removeEventListener = () => {};
context.dispatchEvent = () => true;

const source = ["management.js", "editor.js"]
  .map(file => fs.readFileSync(path.join(root, "src/web", file), "utf8"))
  .join("\n;\n") + `
;globalThis.__t = {
  openEditor,
  get working() { return working; },
  get draftCount() { return draftCount; }
};`;
vm.runInContext(source, context, {filename: "t003-web-bundle.js"});

async function waitFor(predicate, label, timeout = 3000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (predicate()) return;
    await tick();
  }
  throw new Error("等待超时：" + label);
}
function setValue(node, value, eventType = "input") {
  node.value = value;
  node.dispatchEvent({type: eventType});
}
function fieldInput(id) { return document.getElementById(id).firstChild; }
function selectSetting(settingKey) {
  const button = [...document.getElementById("setting-list").children]
    .find(node => node.dataset.key === settingKey);
  assert.ok(button, "应能找到设置项 " + settingKey);
  button.click();
}

const results = [];
async function test(name, run) {
  try {
    await run();
    results.push("PASS " + name);
  } catch (error) {
    results.push("FAIL " + name + "\n" + (error.stack || error));
    process.exitCode = 1;
  }
}

await test("T003 授权取消保留高级设置草稿并给出明确提示", async () => {
  await context.__t.openEditor(plan, "advanced");
  await waitFor(() => !context.__t.working, "加载设置");
  const list = document.getElementById("setting-list");
  const button = [...list.children].find(node => node.dataset.key === key);
  assert.ok(button, "应能找到设置项");
  button.click();
  setValue(fieldInput("ac-field"), "900");
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存");
  assert.equal(document.getElementById("save-setting").disabled, false);

  state.saveError = "已取消 Windows 授权，未执行写入；草稿已保留。";
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "授权取消");
  assert.equal(state.saveCalls, 1);
  assert.match(document.getElementById("panel-message").textContent, /已取消 Windows 授权/);
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存");
  assert.equal(fieldInput("ac-field").value, "900");
  assert.equal(document.getElementById("save-setting").disabled, false);
  assert.equal(document.getElementById("panel-body").inert, false);
});

await test("T003 未知执行结果不误报成功且保留草稿", async () => {
  state.saveError = "Windows 授权进程超时，写入结果未确认。请刷新核对；不要重复操作。";
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "未知结果");
  assert.equal(state.saveCalls, 2);
  assert.match(document.getElementById("panel-message").textContent, /结果未确认/);
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存");
  assert.equal(fieldInput("ac-field").value, "900");
});

await test("T003 授权成功后只清除已保存项", async () => {
  state.saveError = null;
  document.getElementById("refresh-settings").click();
  await waitFor(() => !context.__t.working, "核对未知结果");
  assert.equal(state.unknown, false);
  assert.equal(context.__t.draftCount, 1);
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working && context.__t.draftCount === 0, "授权成功");
  assert.equal(state.saveCalls, 3);
  assert.match(document.getElementById("panel-message").textContent, /已保存当前项/);
  assert.match(document.getElementById("panel-message").textContent, /elevation\.pow/);
  assert.equal(document.getElementById("draft-status").textContent, "无待保存修改");
  assert.equal(fieldInput("ac-field").value, "900");
});

await test("T003 面板内刷新核对成功后保留全部草稿及编辑值", async () => {
  await context.__t.openEditor(plan, "advanced");
  selectSetting(key);
  setValue(fieldInput("ac-field"), "1200");
  selectSetting(otherKey);
  setValue(fieldInput("dc-field"), "30");
  state.saveError = "写入结果未确认，请刷新核对。";
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "未知结果保留两项草稿");
  assert.equal(state.unknown, true);
  const saves = state.saveCalls;
  const reads = state.snapshotCalls;
  const lists = state.listCalls;
  document.getElementById("refresh-settings").click();
  await waitFor(() => !context.__t.working, "保留草稿刷新");
  assert.equal(state.listCalls, lists + 1);
  assert.equal(state.snapshotCalls, reads + 1);
  assert.equal(state.saveCalls, saves);
  assert.equal(state.unknown, false);
  assert.equal(document.getElementById("panel").open, true);
  assert.equal(context.__t.draftCount, 2);
  assert.equal(fieldInput("dc-field").value, "30");
  selectSetting(key);
  assert.equal(fieldInput("ac-field").value, "1200");
  assert.match(document.getElementById("panel-message").textContent, /已刷新并核对.*草稿已保留/);
});

await test("T003 后端核对失败不继续读快照并保留草稿和错误提示", async () => {
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "再次出现未知结果");
  assert.equal(state.unknown, true);
  state.listError = "目标设置仍无法读回，新的写入和自动切换继续暂停。";
  const reads = state.snapshotCalls;
  document.getElementById("refresh-settings").click();
  await waitFor(() => !context.__t.working, "核对失败");
  assert.equal(state.snapshotCalls, reads);
  assert.equal(state.unknown, true);
  assert.equal(context.__t.draftCount, 2);
  assert.equal(fieldInput("ac-field").value, "1200");
  selectSetting(otherKey);
  assert.equal(fieldInput("dc-field").value, "30");
  assert.match(document.getElementById("panel-message").textContent, /仍无法读回.*继续暂停/);
  assert.doesNotMatch(document.getElementById("panel-message").textContent, /已刷新并核对/);
});

await test("T003 刷新不改写草稿基线，再次保存仍拒绝覆盖外部变化", async () => {
  const original = setting.AcValue;
  setting.AcValue = 1230; // External change while the result was unknown.
  state.listError = null;
  state.saveError = null;
  state.enforceExpected = true;
  document.getElementById("refresh-settings").click();
  await waitFor(() => !context.__t.working, "读回外部变化");
  selectSetting(key);
  assert.equal(fieldInput("ac-field").value, "1200");
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "保存前核对旧值");
  assert.equal(state.saveRequests.at(-1).setting.AcValue, original);
  assert.equal(setting.AcValue, 1230);
  assert.equal(context.__t.draftCount, 2);
  assert.match(document.getElementById("panel-message").textContent, /已被其他来源修改.*停止保存/);
});

console.log(results.join("\n"));
if (process.exitCode) {
  console.error("\nT003 elevation UI tests failed.");
} else {
  console.log("\nT003 elevation UI tests passed.");
}
