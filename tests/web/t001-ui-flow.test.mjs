// Fast contract tests of the current draft store, editor helpers and plan diff.
// Real UI traversal/layout is exercised by browser-layout.cjs and workspace-flow.cjs.
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {webcrypto} from "node:crypto";
import {fileURLToPath} from "node:url";
import {FakeDocument} from "./fake-dom.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const guid = i => "00000000-0000-4000-8000-" + String(i).padStart(12, "0");
const planA = {id: guid(1), name: "平衡"};
const planB = {id: guid(2), name: "工作室"};
const row = (n, extra = {}) => ({
  GroupId: guid(10), GroupName: "处理器", SettingId: guid(20 + n), Name: "参数 " + n,
  AcValue: 20, DcValue: 10, Min: 0, Max: 100, Increment: 5, Choices: [], ...extra
});
const plain = value => structuredClone(value);
function fixture() {
  const commands = [], notices = [], activations = [];
  const document = new FakeDocument();
  for (const id of ["message", "auto-message"]) {
    const status = document.createElement("p");
    status.id = id;
    document.body.append(status);
  }
  const api = {mark_draft(...args) { notices.push(plain(args)); }, operation(action, values) {
    commands.push({action, ...plain(values)});
    return Promise.resolve({value: {PlanId: values.id, Settings: [row(1)]}});
  }};
  document.addEventListener = () => {};
  const ctx = vm.createContext({api, document, performance, crypto:webcrypto, busy:false, working:false,
    planStatus:"ready", el: id => document.getElementById(id), render() {},
    update(...args) { activations.push(args); }, addEventListener() {}});
  ctx.window = ctx;
  for (const file of ["power/drafts.js", "power/editor.js", "shell/features.js"]) {
    vm.runInContext(fs.readFileSync(path.join(root, "src/web", file), "utf8"), ctx, {filename:file});
  }
  vm.runInContext("globalThis.contract = {parameters, matchesSetting, categoryGroups, drawCategoryNav, updateCategorySelection, differences}", ctx);
  return {api, activations, ctx, commands, notices, document, ...ctx.contract};
}
function reply(batch, status, items = []) {
  return {planId: batch.request.id, requestId: batch.request.requestId, status, items};
}
function outcome(entry, mode = "verified", observed = entry.target.ac) {
  return {groupId:entry.groupId, settingId:entry.settingId,
    ac:{state:mode, observed}, dc:{state:"unchanged", observed:entry.expected.dc}};
}
function failLater() {
  let resolve;
  const promise = new Promise(r => { resolve = r; });
  return {resolve, promise};
}
const cases = [];
const test = (name, run) => cases.push([name, run]);

test("category search accepts names, settings and GUIDs, with an explicit GUID label fallback", () => {
  const f = fixture();
  const a = row(1), b = row(2, {GroupId:guid(11), GroupName:" ", Name:"CPU 上限"});
  assert.ok(f.matchesSetting(b,"cpu 上限"));
  assert.ok(f.matchesSetting(b,b.SettingId));
  assert.ok(f.matchesSetting(b,b.GroupId + "/" + b.SettingId));
  assert.equal(f.matchesSetting(a,"not-present"), false);
  const groups = f.categoryGroups([a, row(3), b]);
  assert.equal(groups.find(x=>x.id === b.GroupId).name, b.GroupId);
  assert.equal(groups.find(x=>x.id === a.GroupId).count, 2);
  const container = f.document.createElement("nav"), selected = [];
  f.document.body.append(container);
  const buttons = f.drawCategoryNav(container, groups, "", id=>selected.push(id), 3);
  const button = buttons.get(b.GroupId);
  assert.equal(button.tagName,"BUTTON");
  button.click();
  assert.deepEqual(selected,[b.GroupId]);
  f.updateCategorySelection(buttons,b.GroupId);
  assert.equal(button.getAttribute("aria-pressed"),"true");
  assert.equal(buttons.get("").getAttribute("aria-pressed"),"false");
});

test("drafts are per plan, survive session resumption, and report only genuine unsaved edits", () => {
  const {parameters:p,notices,commands} = fixture();
  const a = p.session(planA), b = p.session(planB), item = row(1);
  p.edit(a,item,"ac",25); p.publish();
  assert.equal(p.session(planA),a);
  assert.equal(b.drafts.size,0);
  assert.equal(a.drafts.size,1);
  assert.match(notices[0][1][0],/平衡/);
  p.edit(a,item,"ac",20); p.publish();
  assert.equal(p.dirty(),false);
  assert.equal(notices.at(-1)[0],false);
  assert.deepEqual(commands,[]);
});

test("invalid ranges, steps, enum values and read-only rows reject the entire batch", () => {
  const {parameters:p,commands} = fixture();
  const a = p.session(planA);
  for (const [item,value] of [[row(1),-1],[row(2),24],[row(3),105],
     [row(4,{Choices:[{Value:0},{Value:1}]}),2],[row(5,{ReadOnlyReason:"设备不支持"}),25]]) {
    const draft = p.edit(a,item,"ac",value);
    assert.ok(p.issue(draft,"ac"));
    assert.throws(()=>p.capture(a,[draft]));
  }
  assert.deepEqual(commands,[]);
});

test("batch preview never writes, captures expected values and only changed sides across filters", () => {
  const {parameters:p,commands} = fixture();
  const a = p.session(planA);
  p.edit(a,row(1),"ac",25);
  p.edit(a,row(2),"dc",15);
  a.search = "参数 2";
  const cap = p.capture(a,[...a.drafts.values()]);
  assert.ok(cap.request.requestId);
  assert.deepEqual(plain(cap.request.items.map(x=>[x.expected,x.target])),
                   [[{ac:20,dc:10},{ac:25}],[{ac:20,dc:10},{dc:15}]]);
  assert.equal(a.drafts.size,2);
  assert.deepEqual(commands,[]);
});

test("partial save keeps rejected row while confirmed row disappears and only remainder can retry", () => {
  const {parameters:p} = fixture();
  const a = p.session(planA);
  p.edit(a,row(1),"ac",25);
  p.edit(a,row(2),"ac",35);
  const batch = p.capture(a,[...a.drafts.values()]);
  const [one,two] = batch.request.items;
  p.apply(batch,reply(batch,"partial",[outcome(one),outcome(two,"failed",20)]));
  assert.equal(a.drafts.size,1);
  assert.equal(p.capture(a,[...a.drafts.values()]).request.items[0].settingId,two.settingId);
});

test("busy, wrong request, late results and old revisions cannot clear a newer draft", () => {
  const {parameters:p} = fixture();
  const a = p.session(planA);
  p.edit(a,row(1),"ac",25);
  const d = [...a.drafts.values()][0];
  const batch = p.capture(a,[d]);
  p.apply(batch,reply(batch,"busy"));
  assert.equal(a.drafts.size,1);
  assert.throws(()=>p.apply(batch,{...reply(batch,"verified"),requestId:guid(88)}), /不一致/);
  p.edit(a,row(1),"ac",35);
  p.apply(batch,reply(batch,"verified",[outcome(batch.request.items[0])]));
  assert.equal(a.drafts.get(p.key(row(1))).ac,35);
});

test("ambiguous save remains pending until a complete overview has a matching read-back", () => {
  const {parameters:p} = fixture();
  const a = p.session(planA);
  p.edit(a,row(1),"ac",25);
  const batch = p.capture(a,[...a.drafts.values()]);
  p.apply(batch,reply(batch,"unknown"));
  assert.equal(p.pending(),batch);
  const reconciled = {requestId:batch.request.requestId, planId:a.id, items:[
    {groupId:row(1).GroupId, settingId:row(1).SettingId, ac:25, dc:10}
  ]};
  p.overview({status:"partial",plans:[planA],reconciled});
  p.overview({status:"ready",plans:[planA],reconciled:{...reconciled, requestId:guid(99)}});
  assert.equal(p.pending(),batch);
  p.overview({status:"ready",plans:[planA],reconciled});
  assert.equal(p.pending(),null);
  assert.equal(a.drafts.size,0);
});

test("changed OS baseline must be reconciled explicitly; retaining or dropping edits is non-writing", () => {
  const {parameters:p,commands} = fixture();
  const a = p.session(planA), item = row(1);
  const d = p.edit(a,item,"ac",25);
  p.hydrate(a,{Settings:[row(1,{AcValue:30})]});
  assert.match(p.issue(d,"ac"),/系统值已变化/);
  assert.throws(()=>p.capture(a,[d]),/系统值已变化/);
  p.resolve(a,p.key(item),true);
  const cap = p.capture(a,[d]);
  assert.deepEqual(plain(cap.request.items[0].expected),{ac:30,dc:10});
  assert.deepEqual(plain(cap.request.items[0].target),{ac:25});
  p.hydrate(a,{Settings:[row(1,{AcValue:40})]});
  p.resolve(a,p.key(item),false);
  assert.equal(a.drafts.size,0);
  assert.deepEqual(commands,[]);
});

test("hidden-parameter refresh preserves drafts; an explicit all-settings read detects disappearance", () => {
  const {parameters:p} = fixture();
  const a = p.session(planA), item = row(1);
  const d = p.edit(a,item,"dc",15);
  p.hydrate(a,{Settings:[row(2)]});
  assert.equal(a.drafts.size,1);
  assert.equal(p.issue(d,"dc"),"");
  a.hidden = true;
  p.hydrate(a,{Settings:[row(2)]});
  assert.match(p.issue(d,"dc"),/不存在/);
  p.hydrate(a,{Settings:[item,row(2)]});
  assert.equal(p.issue(d,"dc"),"");
});

test("read cache deduplicates, distinguishes hidden view and refuses stale or wrong identity", async () => {
  const f = fixture(), p = f.parameters;
  const first = p.snapshot(planA.id,false), second = p.snapshot(planA.id,false);
  assert.equal(first,second);
  await first;
  await p.snapshot(planA.id,false);
  await p.snapshot(planA.id,true);
  assert.deepEqual(f.commands.map(x=>x.hidden),[false,true]);
  const delayed = failLater();
  f.api.operation = ()=>delayed.promise;
  const late = p.snapshot(planA.id,false,{fresh:true});
  p.invalidate(planA.id);
  delayed.resolve({value:{PlanId:planA.id,Settings:[row(1)]}});
  await assert.rejects(late,/失效/);
  f.api.operation = ()=>Promise.resolve({value:{PlanId:planB.id,Settings:[row(1)]}});
  await assert.rejects(p.snapshot(planA.id,false),/核对/);
});

test("plan comparison pairs group and setting and identifies each AC/DC side", () => {
  const f = fixture(), a = row(1), b = row(2), wrongGroup = row(1,{GroupId:guid(11)});
  const comparison = f.differences([a,b],[{...a,DcValue:15},wrongGroup]);
  const matched = comparison.find(x=>x.a && x.b);
  assert.equal(matched.ac,false);
  assert.equal(matched.dc,true);
  assert.equal(comparison.filter(x=>x.only).length,2);
});

test("partial or busy desktop blocks a tray plan change; verified ready forwards expected identity", async () => {
  const f = fixture();
  const event = {type:"activate",expected:planA.id,plan:planB.id};
  f.ctx.planStatus = "partial";
  await f.ctx.desktopEvent(event);
  assert.match(f.document.getElementById("auto-message").textContent,/未确认/);
  f.ctx.planStatus = "ready";
  f.ctx.working = true;
  await f.ctx.desktopEvent(event);
  assert.match(f.document.getElementById("auto-message").textContent,/正在操作/);
  assert.deepEqual(f.activations,[]);
  f.ctx.working = false;
  await f.ctx.desktopEvent(event);
  assert.deepEqual(f.activations,[[true,false,planA.id,planB.id]]);
});

let failed = 0;
for (const [name,run] of cases) {
  try { await run(); console.log("PASS "+name); }
  catch (error) { failed++; console.error("FAIL "+name+"\n"+error.stack); }
}
if (failed) process.exitCode = 1;
