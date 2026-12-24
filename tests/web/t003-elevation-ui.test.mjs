// Dependency-free renderer integration test; the Windows bridge is simulated.
import assert from "node:assert/strict";
import {webcrypto} from "node:crypto";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";
import {FakeDocument, FakeNode} from "./fake-dom.mjs";

const web = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../../src/web");
const read = file => fs.readFileSync(path.join(web, file), "utf8");
const document = new FakeDocument();
for (const [, tag, id, tail] of read("index.html").matchAll(/<(\w+)[^>]*?\sid="([^"]+)"([^>]*)>/g)) {
  const node = document.createElement(tag);
  node.id = id;
  node.hidden = /\bhidden\b/.test(tail);
  node.disabled = /\bdisabled\b/.test(tail);
  document.body.append(node);
}
const el = id => document.getElementById(id);
el("panel").append(document.createElement("form"));
Object.defineProperty(el("category-select"), "options", {get() { return this.children; }});
FakeNode.prototype.contains = function(node) {
  for (; node; node = node.parentNode) if (node === this) return true;
  return false;
};
FakeNode.prototype.getClientRects = function() { return this.hidden ? [] : [this.getBoundingClientRect()]; };
document.addEventListener = () => {};
document.documentElement.dataset.mode = "normal";
el("search").focus();

const setting = {
  GroupId: "7516b95f-f776-4464-8c53-06167f40cc99",
  GroupName: "显示",
  SettingId: "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e",
  Name: "关闭显示器后",
  AcValue: 600, DcValue: 300, Min: 0, Max: 4294967295, Increment: 1,
  Unit: "秒", Choices: [], ReadOnlyReason: null
};
const other = {...setting, SettingId: "309dce9b-bef4-4119-9921-a851fb12f0f4",
  Name: "另一个设置", AcValue: 20, DcValue: 10, Max: 100, Unit: ""};
const rows = [setting, other];
const plan = {id: "381b4222-f694-41f0-9685-ff5bb260df2e", name: "平衡", active: true,
  timeouts: {display: {ac: 600, dc: 300}, sleep: {ac: 1800, dc: 900}}};
const key = row => row.GroupId + "/" + row.SettingId;
const state = {mode: "verified", requests: [], readCalls: 0, listCalls: 0, authCalls: 0,
  lostCalls: 0, pending: null, listError: ""};

const api = {
  async authorization_status() { return {policy: "onEntry"}; },
  async authorize_parameters() {
    state.authCalls++;
    if (state.mode === "cancel") throw Error("已取消 Windows 授权，未执行写入。");
    return {policy: "onEntry"};
  },
  async operation(action, request) {
    if (action === "snapshot") {
      state.readCalls++;
      assert.equal(request.id, plan.id);
      return {value: {PlanId: request.id, Settings: structuredClone(rows)}};
    }
    assert.equal(action, "saveBatch");
    state.requests.push(structuredClone(request));
    assert.equal(state.pending, null, "不能在待核对时重复写入");
    if (state.mode === "lost") throw Error("Windows 授权进程超时，响应未返回。");
    if (state.mode === "unknown") {
      state.pending = request;
      return {value: {requestId: request.requestId, planId: request.id, status: "unknown",
        items: [], notice: "写入结果未确认，请刷新核对；不要重复操作。"}};
    }
    const status = state.mode;
    const items = request.items.map(item => {
      const current = rows.find(row => key(row) === item.groupId + "/" + item.settingId);
      const result = {groupId: item.groupId, settingId: item.settingId};
      for (const [side, field] of [["ac", "AcValue"], ["dc", "DcValue"]]) {
        const before = item.expected[side], target = item.target[side] ?? before;
        assert.equal(current[field], before);
        if (status === "verified") current[field] = target;
        result[side] = {before, target, observed: current[field],
          state: before === target ? "unchanged" : status === "verified" ? "verified" : "failed"};
      }
      return result;
    });
    return {value: {requestId: request.requestId, planId: request.id, status, items,
      activeRefresh: status === "verified" ? "verified" : "notNeeded",
      notice: status === "rejected" ? "Windows 拒绝写入。" : "",
      backupPath: status === "verified" ? "C:\\Backups\\elevation.pow" : null}};
  },
  async open_backups() {
    assert.equal(state.mode, "verified");
    state.backupsOpened = (state.backupsOpened || 0) + 1;
  },
  async report_lost_batch(request) {
    state.lostCalls++;
    assert.deepEqual(structuredClone(request), state.requests.at(-1));
    state.pending = request;
  },
  async plan_overview(reconcile) {
    state.listCalls++;
    if (reconcile && state.listError) {
      return {status: "partial", plans: [plan], message: state.listError};
    }
    const request = reconcile && state.pending;
    if (!request) return {status: "ready", plans: [plan]};
    state.pending = null;
    return {status: "ready", plans: [plan], reconciled: {planId: request.id, requestId: request.requestId,
      items: request.items.map(({groupId, settingId}) => {
        const row = rows.find(row => key(row) === groupId + "/" + settingId);
        return {groupId, settingId, ac: row.AcValue, dc: row.DcValue};
      })}};
  }
};

// Keep layout/monitor plumbing out of this test, but use shell/app.js' actual plan
// loading and reconciliation and power/parameters.js' real editor/click handlers.
const context = vm.createContext({
  console, setTimeout, clearTimeout, structuredClone, crypto: webcrypto, performance,
  requestAnimationFrame: callback => callback(),
  document, location: {protocol: "http:"},
  matchMedia: () => ({matches: false, addEventListener() {}}),
  Option: class extends FakeNode {
    constructor(label, value) { super(document, "option"); this.textContent = label; this.value = value; }
  },
  addEventListener() {}
});
context.window = context;
context.workspace = {
  init() { vm.runInContext("parameterEditor.init()", context); },
  showEditor() { el("editor-view").hidden = false; },
  renderStatus() { vm.runInContext("parameterEditor.status()", context); },
  unknown: () => !!state.pending,
  sync: async () => {}, cancelPreview() {},
  afterAction() { this.renderStatus(); }
};

const source = ["shell/management.js", "power/drafts.js", "power/editor.js", "power/parameters.js", "shell/features.js", "shell/app.js"]
  .map(read).join("\n;\n") + `
;globalThis.__t = {
  async open(bridge, plan) {
    api = bridge;
    selected = plan.id;
    await update();
    await parameterEditor.open(plan);
  },
  get busy() { return working || busy || reconciling; },
  get pending() { return parameters.pending(); },
  get page() { return parameterEditor.current(); }
};`;
vm.runInContext(source, context, {filename: "t003-web-bundle.js"});

async function waitFor(predicate, label) {
  const deadline = Date.now() + 3000;
  while (Date.now() < deadline) {
    if (predicate()) return;
    await new Promise(resolve => setTimeout(resolve, 0));
  }
  throw Error("等待超时：" + label);
}

const checkIdle = () => waitFor(() => !context.__t.busy, "写入或核对结束");
const rowInput = (row, side) => {
  const input = ["input", "select"].flatMap(tag => el("setting-list").querySelectorAll(tag))
    .find(node => node.dataset.key === key(row) && node.dataset.side === side);
  assert.ok(input, "缺少参数控件：" + key(row) + "/" + side);
  return input;
};
const setValue = (row, side, value) => {
  const input = rowInput(row, side);
  assert.equal(input.disabled, false);
  input.focus();
  input.value = value;
  input.dispatchEvent({type: "input"});
};
const click = id => assert.equal(el(id).click(), true, "按钮不可点击：" + id);
const rowSave = row => {
  const node = rowInput(row, "ac").closest(".parameter-row");
  const toggle = node.querySelector(".parameter-name");
  if (toggle.getAttribute("aria-expanded") !== "true") toggle.click();
  const details = rowInput(row, "ac").closest(".parameter-row").querySelector(".parameter-info");
  assert.equal(details.hidden, false);
  return details.querySelectorAll("button").find(button => button.textContent === "仅保存此项");
};
async function submit(row) {
  assert.equal(rowSave(row).click(), true);
  await waitFor(() => el("draft-review").open && !el("confirm-drafts").disabled, "写入预览");
  assert.match(el("confirm-drafts").textContent, /授权并保存/);
  click("confirm-drafts");
  await checkIdle();
}
const checkDraft = (status, ac, dc) => {
  assert.equal(el("draft-status").textContent, status);
  assert.equal(rowInput(setting, "ac").value, ac);
  assert.equal(rowInput(other, "dc").value, dc);
};
const checkUnknown = () => {
  assert.ok(context.__t.pending);
  assert.equal(el("save-all").hidden, true);
  assert.match(el("draft-title").textContent, /无法确认写入结果/);
  assert.doesNotMatch(el("draft-title").textContent, /已保存/);
  assert.equal(el("confirm-drafts").textContent, "刷新并核对");
};

await context.__t.open(api, plan);
assert.equal(state.readCalls, 1);
setValue(setting, "ac", "900");
checkDraft("1 项参数 · 1 个值", "900", "10");

state.mode = "cancel";
await submit(setting);
assert.equal(state.authCalls, 1);
assert.equal(state.requests.length, 0);
assert.match(el("draft-title").textContent, /已取消授权.*草稿已保留/);
assert.match(el("draft-notice").textContent, /已取消 Windows 授权/);
checkDraft("1 项参数 · 1 个值", "900", "10");
assert.equal(el("setting-list").inert, false);
click("cancel-drafts");
assert.equal(el("save-all").disabled, false);

state.mode = "rejected";
await submit(setting);
assert.equal(state.requests.length, 1);
assert.match(el("draft-title").textContent, /未保存.*草稿已保留/);
assert.match(el("draft-notice").textContent, /拒绝写入/);
assert.equal(setting.AcValue, 600);
checkDraft("1 项参数 · 1 个值", "900", "10");
click("cancel-drafts");

state.mode = "lost";
await submit(setting);
assert.equal(state.requests.length, 2);
assert.equal(state.lostCalls, 1);
checkUnknown();
checkDraft("1 项参数 · 1 个值", "900", "10");
{
  const {readCalls, listCalls} = state;
  click("confirm-drafts");
  await checkIdle();
  assert.equal(state.readCalls, readCalls + 1);
  assert.equal(state.listCalls, listCalls + 1);
  assert.equal(state.requests.length, 2);
  assert.equal(context.__t.pending, null);
  assert.match(el("message").textContent, /已核对系统现值.*1 项草稿/);
  checkDraft("1 项参数 · 1 个值", "900", "10");
}

setValue(other, "dc", "30");
state.mode = "verified";
await submit(setting);
assert.equal(state.requests.length, 3);
assert.deepEqual(state.requests.at(-1).items, [{groupId: setting.GroupId, settingId: setting.SettingId,
  expected: {ac: 600, dc: 300}, target: {ac: 900}}]);
assert.equal(setting.AcValue, 900);
assert.equal(other.DcValue, 10);
assert.equal(el("draft-review").open, false);
assert.match(el("editor-notice").textContent, /已保存并核对 1 项/);
assert.equal(el("editor-notice").querySelector("button").textContent, "查看备份");
el("editor-notice").querySelector("button").click();
assert.equal(state.backupsOpened, 1);
checkDraft("1 项参数 · 1 个值", "900", "30");

setValue(setting, "ac", "1200");
state.mode = "unknown";
{
  const {lostCalls} = state;
  await submit(setting);
  assert.equal(state.lostCalls, lostCalls, "明确返回的未知结果没有丢失响应");
}
checkUnknown();
assert.match(el("draft-notice").textContent, /结果未确认.*不要重复操作/);
checkDraft("2 项参数 · 2 个值", "1200", "30");
state.listError = "目标设置仍无法读回，新的写入和自动切换继续暂停。";
{
  const {readCalls, listCalls, requests} = state;
  const count = requests.length;
  click("confirm-drafts");
  await checkIdle();
  assert.equal(state.listCalls, listCalls + 1);
  assert.equal(state.readCalls, readCalls);
  assert.equal(requests.length, count);
  assert.ok(state.pending);
  assert.ok(context.__t.pending);
  assert.equal(el("save-all").hidden, true);
  checkDraft("2 项参数 · 2 个值", "1200", "30");
  assert.match(el("message").textContent, /仍无法读回.*继续暂停/);
  assert.doesNotMatch(el("message").textContent, /已核对系统现值/);
}

{
  const {readCalls, listCalls} = state;
  const count = state.requests.length;
  const original = setting.AcValue;
  setting.AcValue = 1230; // External change while the result was unknown.
  state.listError = "";
  click("refresh");
  await checkIdle();
  assert.equal(state.listCalls, listCalls + 1);
  assert.equal(state.readCalls, readCalls + 1);
  assert.equal(state.requests.length, count);
  assert.equal(context.__t.pending, null);
  assert.equal(el("editor-view").hidden, false);
  assert.match(el("message").textContent, /已核对系统现值.*2 项草稿/);
  checkDraft("2 项参数 · 2 个值", "1200", "30");
  assert.equal(context.__t.page.drafts.get(key(setting)).baseline.AcValue, original);
  const ac = rowInput(setting, "ac");
  assert.equal(ac.getAttribute("aria-invalid"), "true");
  assert.match(ac.closest(".parameter-row").textContent, /已被其他程序修改.*原值 900.*现值 1230.*草稿 1200/);
  assert.equal(el("save-all").disabled, true);
  assert.equal(rowSave(setting).click(), false, "存在外部变更时不能重试旧写入");
  assert.equal(state.requests.length, count);
  assert.equal(setting.AcValue, 1230);
}

console.log("T003 elevation UI tests passed.");
