// T001 simulated-bridge interaction tests.
// Run from the repository root with: node tests/web/t001-ui-flow.test.mjs
import assert from "node:assert/strict";
import fs from "node:fs";
import path from "node:path";
import vm from "node:vm";
import {fileURLToPath} from "node:url";
import {FakeDocument, FakeNode} from "./fake-dom.mjs";

const root = path.resolve(path.dirname(fileURLToPath(import.meta.url)), "../..");
const clone = value => structuredClone(value);
const tick = () => new Promise(resolve => setTimeout(resolve, 0));
const settle = async (times = 8) => { for (let index = 0; index < times; index++) await tick(); };

function make(document, tag, properties = {}, children = []) {
  const node = document.createElement(tag);
  if (properties.id) node.id = properties.id;
  if (properties.className) node.className = properties.className;
  if (properties.text !== undefined) node.textContent = properties.text;
  for (const [name, value] of Object.entries(properties.attrs || {})) node.setAttribute(name, value);
  for (const [name, value] of Object.entries(properties.dataset || {})) node.dataset[name] = value;
  for (const name of ["type", "value", "checked", "disabled", "hidden", "min", "max", "step"]) {
    if (name in properties) node[name] = properties[name];
  }
  for (const child of children) node.append(child);
  return node;
}

function buildFixture(document) {
  const text = value => document.createTextNode(value);
  const tool = (id, label) => make(document, "button", {text: label, attrs: {"data-tool": id}});
  const section = make(document, "aside", {}, [
    make(document, "div", {className: "section"}, [
      make(document, "h2", {text: "电源计划"}),
      make(document, "button", {id: "refresh", text: "刷新"})
    ]),
    make(document, "p", {className: "active-plan"}, [
      text("当前启用："), make(document, "strong", {id: "active-plan", text: "—"})
    ]),
    make(document, "nav", {id: "plans", attrs: {"aria-label": "电源计划"}}),
    make(document, "div", {className: "tools"}, [tool("files", "备份与恢复"), tool("appearance", "外观")])
  ]);
  section.append(make(document, "p", {id: "auto-message", attrs: {role: "status"}}));
  const article = make(document, "article", {}, [
    make(document, "p", {className: "eyebrow", text: "正在查看"}),
    make(document, "h1", {id: "name", text: "正在读取…"}),
    make(document, "p", {id: "state", text: "—"}),
    make(document, "table", {}, [
      make(document, "thead", {}, [make(document, "tr", {}, [
        make(document, "th", {text: "操作"}), make(document, "th", {text: "接通电源"}),
        make(document, "th", {text: "使用电池"})
      ])]),
      make(document, "tbody", {}, [
        make(document, "tr", {id: "display-row"}, [
          make(document, "th", {}, [tool("display", "关闭屏幕")]),
          make(document, "td", {id: "display-ac", text: "—"}),
          make(document, "td", {id: "display-dc", text: "—"})
        ]),
        make(document, "tr", {id: "sleep-row"}, [
          make(document, "th", {}, [tool("sleep", "进入睡眠")]),
          make(document, "td", {id: "sleep-ac", text: "—"}),
          make(document, "td", {id: "sleep-dc", text: "—"})
        ])
      ])
    ]),
    make(document, "div", {className: "actions"}, [
      make(document, "button", {id: "activate", disabled: true, text: "启用此计划"}),
      tool("advanced", "高级设置")
    ]),
    make(document, "details", {}, [
      make(document, "summary", {text: "计划管理与技术详情"}),
      make(document, "code", {id: "guid", text: "—"}),
      make(document, "div", {className: "actions"}, [
        tool("copy", "复制为新计划"), tool("rename", "重命名"),
        tool("delete", "删除计划"), tool("technical", "技术详情")
      ])
    ]),
    make(document, "p", {id: "message", attrs: {role: "status"}})
  ]);
  document.body.append(make(document, "header", {}, [
    make(document, "strong", {text: "电源计划管理器"}),
    make(document, "span", {id: "source"})
  ]));
  document.body.append(make(document, "main", {}, [section, article]));

  const form = make(document, "form", {attrs: {method: "dialog"}}, [
    make(document, "h2", {id: "panel-title"}),
    make(document, "button", {id: "close-panel", value: "close", text: "关闭"})
  ]);
  const panel = make(document, "dialog", {id: "panel"}, [
    form,
    make(document, "section", {id: "panel-body"}),
    make(document, "p", {id: "panel-message", attrs: {role: "status"}})
  ]);
  document.body.append(panel);

  const editor = make(document, "template", {id: "editor-template"});
  editor.content = document.createDocumentFragment();
  editor.content.append(
    make(document, "div", {className: "editor-toolbar"}, [
      make(document, "label", {className: "search-field"}, [
        text("搜索"), make(document, "input", {id: "search", type: "search"})
      ]),
      make(document, "label", {className: "check"}, [
        make(document, "input", {id: "hidden-settings", type: "checkbox"}), text("包含系统隐藏项")
      ]),
      make(document, "p", {id: "draft-status", text: "无待保存修改"}),
      make(document, "button", {id: "save-all", disabled: true})
    ]),
    make(document, "dialog", {id: "draft-review"}, [
      make(document, "h2", {id: "draft-title"}),
      make(document, "ol", {id: "draft-changes"}),
      make(document, "button", {id: "discard-drafts"}),
      make(document, "button", {id: "cancel-drafts"}),
      make(document, "button", {id: "confirm-drafts"})
    ]),
    make(document, "div", {className: "editor-grid"}, [
      make(document, "nav", {id: "category-nav"}),
      make(document, "div", {className: "setting-pane"}, [
        make(document, "p", {id: "setting-count"}),
        make(document, "div", {id: "setting-list"})
      ]),
      make(document, "section", {id: "setting-detail"}, [
        make(document, "p", {id: "setting-info", text: "请选择一个设置。"}),
        make(document, "p", {id: "setting-guid"}),
        make(document, "label", {id: "raw-label", hidden: true}, [
          make(document, "input", {id: "raw", type: "checkbox"}), text("使用精确秒数")
        ]),
        make(document, "div", {className: "fields"}, [
          make(document, "label", {}, [text("接通电源"), make(document, "span", {id: "ac-field"})]),
          make(document, "label", {}, [text("使用电池"), make(document, "span", {id: "dc-field"})])
        ]),
        make(document, "div", {className: "actions"}, [
          make(document, "button", {id: "save-setting", disabled: true, text: "保存当前项"}),
          make(document, "button", {id: "visibility", text: "管理 Windows 隐藏项"})
        ]),
        make(document, "p", {id: "save-scope"})
      ])
    ])
  );
  document.body.append(editor);

  const visibility = make(document, "template", {id: "visibility-template"});
  visibility.content = document.createDocumentFragment();
  visibility.content.append(
    make(document, "p", {className: "notice", text: "显示属性对本机所有计划共用。解除隐藏后请重新打开 Windows 高级电源设置。"}),
    make(document, "div", {className: "editor-toolbar"}, [
      make(document, "label", {className: "search-field"}, [
        text("搜索"), make(document, "input", {id: "vis-search", type: "search"})
      ]),
      make(document, "p", {id: "vis-count"})
    ]),
    make(document, "div", {className: "editor-grid"}, [
      make(document, "nav", {id: "vis-category-nav"}),
      make(document, "div", {className: "setting-pane"}, [
        make(document, "p", {text: "在程序内浏览隐藏参数"}),
        make(document, "div", {id: "vis-list"})
      ]),
      make(document, "section", {id: "vis-detail"}, [
        make(document, "p", {id: "vis-summary", text: "请选择分类或设置。"}),
        make(document, "p", {id: "vis-scope"}),
        make(document, "p", {id: "vis-state"}),
        make(document, "div", {className: "actions"}, [
          make(document, "button", {id: "reveal", disabled: true, text: "显示所选项"}),
          make(document, "button", {id: "restore-visibility", disabled: true, text: "恢复原隐藏状态"})
        ])
      ])
    ])
  );
  document.body.append(visibility);
  return document;
}

const groups = {
  processor: {id: "54533251-82be-4824-96c1-47b60b740d00", name: "处理器电源管理"},
  sleep: {id: "238c9fa8-0aad-41ed-83f4-97be242c8f20", name: "睡眠"},
  display: {id: "7516b95f-f776-4464-8c53-06167f40cc99", name: "显示"},
  unknown: {id: "11111111-2222-3333-4444-555555555555", name: ""}
};
const setting = (group, settingId, name, ac, dc, extra = {}) => ({
  GroupId: group.id, GroupName: group.name, SettingId: settingId, Name: name,
  AcValue: ac, DcValue: dc, Min: 0, Max: 100, Increment: 1, Unit: "",
  Choices: [], ReadOnlyReason: null, ...extra
});
const settings = {
  max: setting(groups.processor, "bc5038f7-23e0-4960-96da-33abaf5935ec", "最大处理器状态",
    100, 80, {Max: 100, Increment: 5, Unit: "%"}),
  cooling: setting(groups.processor, "94d3a615-a899-4ac5-ae2b-e4d8f634367f", "系统散热方式",
    0, 1, {Max: 1, Choices: [{Value: 0, Name: "被动"}, {Value: 1, Name: "主动"}]}),
  display: setting(groups.display, "3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e", "关闭显示器后",
    600, 300, {Max: 4294967295, Unit: "秒"}),
  sleep: setting(groups.sleep, "29f6c1db-86da-48c5-9fdb-f2b67b1f44da", "睡眠后",
    1800, 900, {Max: 4294967295, Unit: "秒"}),
  unknown: setting(groups.unknown, "22222222-3333-4444-5555-666666666666", "未知设置",
    5, 5, {Max: 10}),
  readonly: setting(groups.processor, "33333333-4444-5555-6666-777777777777", "定义不完整的设置",
    null, null, {Min: null, Max: null, Increment: null, ReadOnlyReason: "定义不完整，仅供查看。"}),
  hidden: setting(groups.processor, "893dee8e-2bef-41e0-89c6-b55d0929964c", "隐藏的处理器设置",
    1, 0, {Max: 10})
};
const visibleSettings = [settings.max, settings.cooling, settings.display, settings.sleep,
  settings.unknown, settings.readonly];
const allSettings = [...visibleSettings, settings.hidden];
const hiddenKey = settings.hidden.GroupId + "/" + settings.hidden.SettingId;
const maxKey = settings.max.GroupId + "/" + settings.max.SettingId;
const sleepKey = settings.sleep.GroupId + "/" + settings.sleep.SettingId;
const readonlyKey = settings.readonly.GroupId + "/" + settings.readonly.SettingId;
const unknownKey = settings.unknown.GroupId + "/" + settings.unknown.SettingId;
const categoryKey = groups.processor.id + "/";

const state = {
  plans: [
    {id: "381b4222-f694-41f0-9685-ff5bb260df2e", name: "平衡", active: true,
      timeouts: {display: {ac: 600, dc: 300}, sleep: {ac: 1800, dc: 900}}},
    {id: "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", name: "高性能", active: false,
      timeouts: {display: {ac: 900, dc: 600}, sleep: {ac: 3600, dc: 1200}}}
  ],
  groupsHidden: {[groups.processor.id]: true, [groups.sleep.id]: true, [groups.display.id]: false,
    [groups.unknown.id]: false},
  records: {[hiddenKey]: "C:\\Visibility\\hidden.json"},
  saveCalls: [], revealCalls: [], restoreCalls: [], confirmMessages: [], draftMarks: [],
  confirmAnswer: true, failSave: false, saveDeferred: null
};

function visibilityEntries() {
  const entries = [];
  const byGroup = new Map();
  for (const item of allSettings) {
    if (!byGroup.has(item.GroupId)) byGroup.set(item.GroupId, []);
    byGroup.get(item.GroupId).push(item);
  }
  for (const [groupId, items] of byGroup) {
    const name = String(items[0].GroupName || "").trim() || groupId;
    const groupHidden = !!state.groupsHidden[groupId];
    entries.push({
      Name: name, GroupName: name, Kind: "整个分类",
      Snapshot: {GroupId: groupId, SettingId: "", Exists: true, Kind: "DWord",
        Value: groupHidden ? 1 : 0, Hidden: groupHidden},
      ParentHidden: false, Count: items.length, Error: "", Key: groupId + "/"
    });
    for (const item of items) {
      const itemHidden = item === settings.hidden && !state.revealed;
      entries.push({
        Name: item.Name, GroupName: name, Kind: "单个设置",
        Snapshot: {GroupId: item.GroupId, SettingId: item.SettingId, Exists: true, Kind: "DWord",
          Value: itemHidden ? 1 : 0, Hidden: itemHidden},
        ParentHidden: groupHidden, Count: 1, Error: "",
        Key: item.GroupId + "/" + item.SettingId
      });
    }
  }
  return entries;
}

function refreshParents(entries) {
  for (const entry of entries) {
    if (entry.Kind !== "单个设置") continue;
    entry.ParentHidden = !!state.groupsHidden[entry.Snapshot.GroupId];
  }
}

const api = {
  async operation(action, values) {
    switch (action) {
      case "appearance":
        return {value: {Mode: "System", Accent: "System"}};
      case "snapshot": {
        const list = (values.hidden || state.revealed ? allSettings : visibleSettings).map(clone);
        return {value: {Settings: list, SettingsError: "", RawOutput: ""}};
      }
      case "save": {
        state.saveCalls.push(clone(values));
        if (state.saveDeferred) {
          const deferred = state.saveDeferred;
          state.saveDeferred = null;
          return deferred.promise;
        }
        if (state.failSave || state.failAt === state.saveCalls.length) throw new Error("模拟后端拒绝写入");
        const target = allSettings.find(item =>
          item.GroupId === values.setting.GroupId && item.SettingId === values.setting.SettingId);
        if (target) {
          target.AcValue = Number(values.ac);
          target.DcValue = Number(values.dc);
        }
        return {value: {BackupPath: "C:\\Backups\\模拟.pow", Changed: true, PlanId: values.id}};
      }
      case "visibility": {
        const entries = visibilityEntries();
        refreshParents(entries);
        return {value: {entries, records: clone(state.records), invalid: 0}};
      }
      case "reveal": {
        state.revealCalls.push(clone(values));
        const entries = visibilityEntries();
        const entry = entries.find(item => item.Key === values.snapshot.GroupId + "/" +
          values.snapshot.SettingId);
        if (!entry || entry.Snapshot.Kind !== "DWord" || !entry.Snapshot.Hidden) {
          throw new Error("该节点没有可解除的隐藏标志。");
        }
        if (entry.Kind === "整个分类") state.groupsHidden[entry.Snapshot.GroupId] = false;
        else if (entry.Key === hiddenKey) state.revealed = true;
        state.records[entry.Key] = "C:\\Visibility\\revealed.json";
        return {value: "C:\\Visibility\\revealed.json"};
      }
      case "restoreVisibility": {
        state.restoreCalls.push(clone(values));
        const groupId = values.snapshot.GroupId;
        if (values.snapshot.SettingId === "") state.groupsHidden[groupId] = true;
        else if (groupId + "/" + values.snapshot.SettingId === hiddenKey) state.revealed = false;
        delete state.records[groupId + "/" + values.snapshot.SettingId];
        return {value: null};
      }
      default:
        throw new Error("未知模拟操作：" + action);
    }
  },
  list_plans() { return clone(state.plans); },
  activate(planId) {
    for (const plan of state.plans) plan.active = plan.id === planId;
    return clone(state.plans);
  },
  mark_draft(value) { state.draftMarks.push(value); },
  system_accent() { return "#2563eb"; },
  plan_file() { return null; },
  control_panel() {}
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
  confirm: message => {
    state.confirmMessages.push(message);
    return state.confirmAnswer;
  },
  Option: optionClass
});
context.window = context;
context.addEventListener = () => {};
context.removeEventListener = () => {};
context.dispatchEvent = () => true;
context.pywebview = {api};

const sourceFiles = ["management.js", "editor.js", "features.js", "app.js"];
const source = sourceFiles.map(file => fs.readFileSync(path.join(root, "src/web", file), "utf8"))
  .join("\n;\n") + `
;globalThis.__t = {
  openEditor, openVisibility, differences,
  get plans() { return plans; },
  get selected() { return selected; },
  get dirty() { return dirty; },
  get draftCount() { return draftCount; },
  get working() { return working; },
  get api() { return api; }
};`;
vm.runInContext(source, context, {filename: "t001-web-bundle.js"});

async function waitFor(predicate, label, timeout = 3000) {
  const started = Date.now();
  while (Date.now() - started < timeout) {
    if (predicate()) return;
    await tick();
  }
  throw new Error("等待超时：" + label);
}
function buttonByKey(container, key) {
  return [...container.children].find(node =>
    node.tagName === "BUTTON" && node.dataset.key === key);
}
function categoryById(container, id) {
  return [...container.children].find(node =>
    node.tagName === "BUTTON" && node.dataset.category === id);
}
function headingTexts(container) {
  return [...container.children].filter(node => node.tagName === "H3").map(node => node.textContent);
}
function setValue(node, value, eventType = "input") {
  node.value = value;
  node.dispatchEvent({type: eventType});
}
function fieldInput(id) {
  return document.getElementById(id).firstChild;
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

await waitFor(() => document.getElementById("plans").children.length === 2 && context.__t.api,
  "模拟桥接连接");
await settle();

await test("AC01 主页区分当前启用与正在查看，保留全部入口", async () => {
  const active = document.getElementById("active-plan");
  assert.equal(active.textContent, "平衡");
  assert.equal(document.getElementById("state").textContent, "当前启用 · 正在查看");
  assert.equal(document.getElementById("name").textContent, "平衡");
  assert.equal(document.getElementById("activate").disabled, true);
  const tools = new Set(document.querySelectorAll("[data-tool]").map(node => node.dataset.tool));
  for (const tool of ["files", "appearance", "display", "sleep", "advanced", "copy", "rename",
    "delete", "technical"]) assert.ok(tools.has(tool), "缺少入口 " + tool);

  const planButtons = document.getElementById("plans").children;
  assert.match(planButtons[0].textContent, /当前启用/);
  planButtons[1].click();
  await settle();
  assert.equal(context.__t.selected, state.plans[1].id);
  assert.equal(document.getElementById("name").textContent, "高性能");
  assert.equal(document.getElementById("state").textContent, "未启用 · 正在查看");
  assert.equal(document.getElementById("active-plan").textContent, "平衡");
  assert.equal(document.getElementById("activate").disabled, false);
  assert.equal(document.getElementById("activate").textContent, "启用此计划");

  document.getElementById("activate").click();
  await waitFor(() => state.plans[1].active, "启用计划");
  await settle();
  assert.equal(document.getElementById("state").textContent, "当前启用 · 正在查看");
  assert.equal(document.getElementById("active-plan").textContent, "高性能");
  assert.doesNotMatch(document.getElementById("plans").children[0].textContent, /当前启用/);
  assert.match(document.getElementById("plans").children[1].textContent, /当前启用/);
});

await test("P0-05 部分可读与全量失败均可刷新恢复，期间禁止切换", async () => {
  const get = id => document.getElementById(id);
  const activate = api.activate;
  const id = state.plans[1].id;
  let resolveOverview;
  let activations = 0;
  api.activate = (...args) => { activations++; return activate(...args); };
  api.plan_overview = () => new Promise(resolve => { resolveOverview = resolve; });
  try {
    const pending = context.update();
    assert.match(get("message").textContent, /正在读取/);
    assert.equal(get("active-plan").textContent, "无法确认");
    resolveOverview({status: "partial", plans: [clone(state.plans[0])], message: id + "：名称无效"});
    await pending;
    assert.equal(get("plans").children.length, 1);
    assert.equal(get("name").textContent, "平衡");
    assert.equal(get("activate").disabled, true);
    assert.equal(document.querySelector('[data-tool="files"]').disabled, true);
    assert.equal(get("refresh").disabled, false);
    get("plans").firstChild.click();
    assert.match(get("message").textContent, /部分可读.*刷新/s);
    assert.ok(get("message").textContent.includes(id));
    assert.doesNotMatch(get("plans").firstChild.textContent, /当前启用/);
    await context.desktopEvent({type: "activate", plan: id});
    assert.equal(activations, 0);

    api.plan_overview = () => ({status: "failed", plans: [], message: "系统读取失败"});
    await context.update();
    assert.equal(get("plans").children.length, 0);
    assert.equal(get("name").textContent, "无法读取计划列表");
    assert.match(get("message").textContent, /刷新.*系统读取失败/s);
    api.plan_overview = () => ({status: "ready", plans: clone(state.plans), message: ""});
    get("refresh").click();
    await settle();
    assert.equal(get("plans").children.length, 2);
    assert.equal(get("active-plan").textContent, "高性能");
    assert.equal(get("message").textContent, "");
  } finally {
    delete api.plan_overview;
    api.activate = activate;
    await context.update();
  }
});

await test("PARITY 常用项缺失时隐藏，单侧可读和从不仍保留", async () => {
  const plan = state.plans.find(p => p.id === context.__t.selected);
  const original = clone(plan.timeouts);
  try {
    plan.timeouts.display = {ac: null, dc: null};
    plan.timeouts.sleep = {ac: 0, dc: null};
    await context.update();
    assert.equal(document.getElementById("display-row").hidden, true);
    assert.equal(document.getElementById("sleep-row").hidden, false);
    assert.equal(document.getElementById("sleep-ac").textContent, "从不");
    assert.equal(document.getElementById("sleep-dc").textContent, "无法读取");
    assert.equal(document.querySelector('[data-tool="display"]').disabled, true);
  } finally {
    plan.timeouts = original;
    await context.update();
  }
  assert.equal(document.getElementById("display-row").hidden, false);
});

await test("AC02 高级设置使用分类导航、分组列表和详情，未知分类回退 GUID", async () => {
  const plan = context.__t.plans.find(item => item.id === context.__t.selected);
  await context.__t.openEditor(plan, "advanced");
  assert.equal(document.getElementById("panel").open, true);
  assert.match(document.getElementById("panel-title").textContent, /高级设置/);
  assert.equal(document.getElementById("setting"), null, "不应再使用全量设置下拉框");

  const categoryNav = document.getElementById("category-nav");
  assert.equal(categoryNav.children.length, 5);
  assert.ok(categoryById(categoryNav, groups.processor.id));
  assert.ok(categoryById(categoryNav, groups.sleep.id));
  assert.ok(categoryById(categoryNav, groups.display.id));
  const unknown = categoryById(categoryNav, groups.unknown.id);
  assert.ok(unknown);
  assert.match(unknown.textContent, new RegExp(groups.unknown.id));

  const list = document.getElementById("setting-list");
  const headings = headingTexts(list);
  assert.ok(headings.includes("处理器电源管理"));
  assert.ok(headings.includes("睡眠"));
  assert.ok(headings.includes("显示"));
  assert.ok(buttonByKey(list, maxKey));
  assert.ok(buttonByKey(list, unknownKey));

  buttonByKey(list, maxKey).click();
  assert.equal(fieldInput("ac-field").value, "100");
  assert.equal(fieldInput("dc-field").value, "80");
  assert.match(document.getElementById("setting-info").textContent, /范围 0 至 100/);
  assert.equal(document.getElementById("save-setting").disabled, true);

  buttonByKey(list, readonlyKey).click();
  assert.match(document.getElementById("setting-info").textContent, /定义不完整/);
  assert.equal(fieldInput("ac-field").disabled, true);
  assert.equal(fieldInput("dc-field").disabled, true);
  assert.equal(document.getElementById("save-setting").disabled, true);

  buttonByKey(list, sleepKey).click();
  assert.equal(document.getElementById("raw-label").hidden, false);
  const raw = document.getElementById("raw");
  raw.checked = true;
  raw.dispatchEvent({type: "change"});
  assert.equal(fieldInput("ac-field").type, "number");
  raw.checked = false;
  raw.dispatchEvent({type: "change"});
  assert.equal(fieldInput("ac-field").tagName, "SELECT");

  categoryById(categoryNav, groups.sleep.id).click();
  assert.equal(headingTexts(document.getElementById("setting-list")).length, 0,
    "选择分类后只显示该分类列表");
  assert.ok(buttonByKey(document.getElementById("setting-list"), sleepKey));
  categoryById(categoryNav, groups.display.id).click();
  assert.ok(!fieldInput("ac-field"), "切换分类后不保留过期的编辑目标");
  categoryById(categoryNav, "").click();
});

await test("AC04 名称/分类/GUID 搜索与分类联动，无结果清空目标并禁用保存", async () => {
  const search = document.getElementById("search");
  setValue(search, "no-such-setting-xyz");
  let list = document.getElementById("setting-list");
  assert.equal(list.children.length, 1);
  assert.equal(list.children[0].className, "empty-state");
  assert.match(document.getElementById("setting-info").textContent, /没有匹配/);
  assert.ok(!fieldInput("ac-field"));
  assert.equal(document.getElementById("save-setting").disabled, true);

  setValue(search, groups.unknown.id);
  list = document.getElementById("setting-list");
  assert.ok(buttonByKey(list, unknownKey), "应能按分类 GUID 搜索");
  buttonByKey(list, unknownKey).click();
  assert.match(document.getElementById("setting-info").textContent, /未知设置/);

  setValue(search, "最大处理器");
  list = document.getElementById("setting-list");
  assert.ok(buttonByKey(list, maxKey), "应能按设置名称搜索");

  const categoryNav = document.getElementById("category-nav");
  categoryById(categoryNav, groups.processor.id).click();
  setValue(search, "睡眠");
  list = document.getElementById("setting-list");
  assert.equal(list.children[0].className, "empty-state", "分类与搜索应联动");
  assert.equal(document.getElementById("save-setting").disabled, true);

  categoryById(categoryNav, "").click();
  setValue(search, "");
  assert.ok(buttonByKey(document.getElementById("setting-list"), sleepKey));
});

await test("AC05/AC06 草稿跨分类、搜索、隐藏项保留；只清除已保存项", async () => {
  const categoryNav = document.getElementById("category-nav");
  categoryById(categoryNav, "").click();
  setValue(document.getElementById("search"), "");
  let list = document.getElementById("setting-list");
  buttonByKey(list, maxKey).click();
  setValue(fieldInput("ac-field"), "90");
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存");

  buttonByKey(list, sleepKey).click();
  setValue(fieldInput("dc-field"), "1200", "change");
  assert.equal(document.getElementById("draft-status").textContent, "2 项待保存");
  setValue(fieldInput("dc-field"), "900", "change");
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存",
    "恢复原值时不应计入变更数量");
  setValue(fieldInput("dc-field"), "1200", "change");
  assert.equal(document.getElementById("draft-status").textContent, "2 项待保存");

  categoryById(categoryNav, groups.sleep.id).click();
  list = document.getElementById("setting-list");
  buttonByKey(list, sleepKey).click();
  assert.equal(fieldInput("dc-field").value, "1200");
  categoryById(categoryNav, "").click();
  buttonByKey(document.getElementById("setting-list"), maxKey).click();
  assert.equal(fieldInput("ac-field").value, "90");
  assert.equal(fieldInput("dc-field").value, "80");
  assert.equal(document.getElementById("draft-status").textContent, "2 项待保存");

  const hidden = document.getElementById("hidden-settings");
  hidden.checked = true;
  hidden.dispatchEvent({type: "change"});
  await waitFor(() => !context.__t.working, "加载隐藏项");
  assert.ok(buttonByKey(document.getElementById("setting-list"), hiddenKey));
  assert.equal(document.getElementById("draft-status").textContent, "2 项待保存");
  assert.equal(fieldInput("ac-field").value, "90");

  setValue(document.getElementById("search"), groups.processor.id);
  assert.ok(buttonByKey(document.getElementById("setting-list"), maxKey), "按 GUID 搜索设置");
  setValue(document.getElementById("search"), "");

  state.confirmAnswer = false;
  const form = document.getElementById("panel").querySelector("form");
  const submit = {type: "submit"};
  const allowed = form.dispatchEvent(submit);
  assert.equal(allowed, false);
  assert.equal(submit.defaultPrevented, true, "取消关闭应阻止关闭");
  assert.equal(document.getElementById("panel").open, true);
  assert.equal(context.__t.draftCount, 2);
  assert.equal(document.getElementById("draft-review").open, true);
  assert.match(document.getElementById("draft-title").textContent, /2 项待保存修改/);
  assert.equal(document.getElementById("discard-drafts").hidden, false);
  document.getElementById("cancel-drafts").click();
  assert.equal(state.saveCalls.length, 0);

  buttonByKey(document.getElementById("setting-list"), maxKey).click();
  state.confirmAnswer = true;
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working && context.__t.draftCount === 1, "保存当前项");
  assert.equal(state.saveCalls.length, 1);
  assert.equal(state.saveCalls[0].ac, "90");
  assert.equal(state.saveCalls[0].dc, "80");
  assert.equal(state.saveCalls[0].setting.GroupId, groups.processor.id);
  assert.equal(state.saveCalls[0].setting.SettingId, settings.max.SettingId);
  assert.match(state.confirmMessages.at(-1), /仅保存当前项/);
  assert.match(state.confirmMessages.at(-1), /其他 1 项草稿会保留/);
  assert.match(document.getElementById("panel-message").textContent, /已保存当前项/);
  assert.match(document.getElementById("panel-message").textContent, /模拟\.pow/);
  assert.equal(document.getElementById("draft-status").textContent, "1 项待保存");

  buttonByKey(document.getElementById("setting-list"), sleepKey).click();
  assert.equal(fieldInput("dc-field").value, "1200");
  state.confirmAnswer = false;
  document.getElementById("save-setting").click();
  await settle();
  assert.equal(state.saveCalls.length, 1, "取消预览不应写入");
  assert.equal(context.__t.draftCount, 1, "取消预览不应丢草稿");
  assert.equal(fieldInput("dc-field").value, "1200");

  state.confirmAnswer = true;
  state.failSave = true;
  document.getElementById("save-setting").click();
  await waitFor(() => !context.__t.working, "模拟后端拒绝");
  assert.equal(state.saveCalls.length, 2);
  assert.match(document.getElementById("panel-message").textContent, /模拟后端拒绝写入/);
  assert.equal(context.__t.draftCount, 1, "后端拒绝不应丢草稿");
  assert.equal(document.getElementById("panel-body").inert, false);
  assert.equal(document.getElementById("save-setting").disabled, false);
  state.failSave = false;

  let release;
  const pending = new Promise(resolve => { release = resolve; });
  state.saveDeferred = {promise: pending};
  document.getElementById("save-setting").click();
  await waitFor(() => context.__t.working, "保存进行中");
  assert.equal(state.saveCalls.length, 3);
  assert.equal(document.getElementById("panel-body").inert, true);
  document.getElementById("save-setting").click();
  await settle();
  assert.equal(state.saveCalls.length, 3, "处理中不能重复写入");
  release({value: {BackupPath: "C:\\Backups\\duplicate.pow", Changed: true}});
  await waitFor(() => !context.__t.working, "重复提交保护结束");
  assert.equal(context.__t.draftCount, 0);
  assert.equal(document.getElementById("panel-body").inert, false);
  assert.match(document.getElementById("panel-message").textContent, /已保存当前项/);
  assert.equal(state.saveCalls[2].ac, "1800");
  assert.equal(state.saveCalls[2].dc, "1200");
});

await test("AC03/AC04 隐藏项分类浏览、全局影响说明及有效目标按钮", async () => {
  document.getElementById("visibility").click();
  await waitFor(() => !context.__t.working &&
    document.getElementById("panel-title").textContent === "管理 Windows 隐藏项", "打开隐藏项");
  assert.match(document.body.textContent, /显示属性对本机所有计划共用/);
  const categoryNav = document.getElementById("vis-category-nav");
  assert.equal(categoryNav.children.length, 5);
  assert.ok(categoryById(categoryNav, groups.unknown.id).textContent.includes(groups.unknown.id));

  let list = document.getElementById("vis-list");
  buttonByKey(list, maxKey).click();
  assert.equal(document.getElementById("reveal").disabled, true);
  assert.equal(document.getElementById("restore-visibility").disabled, true);
  assert.match(document.getElementById("vis-scope").textContent, /单个设置/);

  buttonByKey(list, hiddenKey).click();
  assert.equal(document.getElementById("reveal").disabled, false);
  assert.equal(document.getElementById("restore-visibility").disabled, false);
  assert.match(document.getElementById("vis-scope").textContent, /参数数值/);
  assert.match(document.getElementById("vis-state").textContent, /已隐藏/);

  buttonByKey(list, categoryKey).click();
  assert.match(document.getElementById("vis-summary").textContent, /整个分类/);
  assert.match(document.getElementById("vis-scope").textContent, /分类入口/);
  assert.match(document.getElementById("vis-scope").textContent, /参数自身的隐藏标记保持原样/);
  assert.equal(document.getElementById("reveal").disabled, false);
  assert.equal(document.getElementById("restore-visibility").disabled, true);

  setValue(document.getElementById("vis-search"), "no-such-hidden");
  list = document.getElementById("vis-list");
  assert.equal(list.children[0].className, "empty-state");
  assert.match(document.getElementById("vis-summary").textContent, /没有匹配/);
  assert.equal(document.getElementById("reveal").disabled, true);
  assert.equal(document.getElementById("restore-visibility").disabled, true);

  setValue(document.getElementById("vis-search"), "");
  list = document.getElementById("vis-list");
  buttonByKey(list, categoryKey).click();
  state.confirmAnswer = true;
  document.getElementById("reveal").click();
  await waitFor(() => !context.__t.working &&
    /已写入并读回核对/.test(document.getElementById("panel-message").textContent), "显示分类");
  assert.equal(state.revealCalls.length, 1);
  assert.equal(state.revealCalls[0].snapshot.GroupId, groups.processor.id);
  assert.equal(state.revealCalls[0].snapshot.SettingId, "");
  assert.equal(document.getElementById("reveal").disabled, true);
  assert.equal(document.getElementById("restore-visibility").disabled, false);
  assert.match(document.getElementById("vis-state").textContent, /未设置隐藏标记/);

  document.getElementById("restore-visibility").click();
  await waitFor(() => !context.__t.working &&
    /原隐藏状态已恢复/.test(document.getElementById("panel-message").textContent), "恢复分类");
  assert.equal(state.restoreCalls.length, 1);
  assert.equal(document.getElementById("restore-visibility").disabled, true);
  assert.equal(document.getElementById("reveal").disabled, false);
  assert.match(document.getElementById("vis-state").textContent, /已隐藏/);

  list = document.getElementById("vis-list");
  buttonByKey(list, hiddenKey).click();
  assert.match(document.getElementById("vis-scope").textContent, /所属分类也被隐藏/);
});

await test("AC08 控件为原生可聚焦元素，布局有窄窗口与滚动回退", async () => {
  const css = fs.readFileSync(path.join(root, "src/web/styles.css"), "utf8");
  assert.match(css, /button:focus-visible/);
  assert.match(css, /@media \(max-width: 760px\)/);
  assert.match(css, /dialog[^{]*\{[^}]*overflow: auto/s);
  assert.match(css, /@media \(max-height: 620px\)/);
  const controls = ["category-nav", "setting-list", "setting-detail", "save-setting", "visibility"];
  for (const id of controls) assert.ok(document.getElementById(id), "缺少控件 " + id);
  for (const button of document.querySelectorAll("[data-tool]")) {
    assert.equal(button.tagName, "BUTTON");
  }
  const index = fs.readFileSync(path.join(root, "src/web/index.html"), "utf8");
  assert.doesNotMatch(index, /tabindex\s*=\s*["']-1["']/);
});

await test("BUG-026 显示、恢复后返回编辑刷新可见项和分类计数，保留草稿", async () => {
  await context.__t.openEditor(state.plans[0], "advanced");
  const get = id => document.getElementById(id);
  buttonByKey(get("setting-list"), maxKey).click();
  setValue(fieldInput("ac-field"), "85");
  const initial = get("category-nav").textContent;
  for (const action of ["reveal", "restore-visibility"]) {
    get("visibility").click();
    await waitFor(() => !context.__t.working, "加载隐藏项");
    buttonByKey(get("vis-list"), hiddenKey).click();
    get(action).click();
    await waitFor(() => !context.__t.working, "修改隐藏属性");
    get("panel").querySelector("form").dispatchEvent({type: "submit"});
    await waitFor(() => !context.__t.working, "返回编辑");
    assert.equal(!!buttonByKey(get("setting-list"), hiddenKey), action === "reveal");
    assert.equal(get("category-nav").textContent === initial, action !== "reveal");
    assert.equal(fieldInput("ac-field").value, "85");
    assert.equal(context.__t.draftCount, 1);
  }
});

await test("保存全部覆盖筛选外的草稿，预览可取消，非法值阻止整批写入", async () => {
  await context.__t.openEditor(state.plans[0], "advanced");
  const get = id => document.getElementById(id);
  const before = state.saveCalls.length;
  assert.equal(get("save-all").disabled, true);
  buttonByKey(get("setting-list"), maxKey).click();
  setValue(fieldInput("ac-field"), "85");
  buttonByKey(get("setting-list"), sleepKey).click();
  setValue(fieldInput("dc-field"), "600", "change");
  buttonByKey(get("setting-list"), maxKey).click();
  setValue(fieldInput("ac-field"), "101");
  get("save-all").click();
  assert.equal(get("confirm-drafts").disabled, true);
  assert.match(get("draft-changes").textContent, /值无效/);
  get("cancel-drafts").click();
  setValue(fieldInput("ac-field"), "85");
  setValue(get("search"), "no-such-setting");
  assert.equal(get("save-setting").disabled, true);
  assert.equal(get("save-all").disabled, false);
  get("save-all").click();
  assert.equal(get("discard-drafts").hidden, true);
  assert.match(get("draft-changes").textContent, /最大处理器状态/);
  assert.match(get("draft-changes").textContent, /睡眠后/);
  get("cancel-drafts").click();
  assert.equal(state.saveCalls.length, before);
  assert.equal(context.__t.draftCount, 2);
  get("save-all").click();
  get("confirm-drafts").click();
  await waitFor(() => !context.__t.working, "保存全部");
  assert.equal(state.saveCalls.length, before + 2);
  assert.equal(context.__t.draftCount, 0);
  assert.equal(get("save-all").disabled, true);
  assert.equal(get("panel").open, true);
  setValue(get("search"), "");
  buttonByKey(get("setting-list"), maxKey).click();
  assert.equal(fieldInput("ac-field").value, "85");
  buttonByKey(get("setting-list"), sleepKey).click();
  assert.equal(fieldInput("dc-field").value, "600");
});

await test("关闭时保存，中途失败停在编辑器，重试仅保存剩余草稿", async () => {
  const get = id => document.getElementById(id);
  const before = state.saveCalls.length;
  buttonByKey(get("setting-list"), maxKey).click();
  setValue(fieldInput("ac-field"), "75");
  buttonByKey(get("setting-list"), sleepKey).click();
  setValue(fieldInput("dc-field"), "300", "change");
  buttonByKey(get("setting-list"), settings.display.GroupId + "/" + settings.display.SettingId).click();
  setValue(fieldInput("dc-field"), "120", "change");
  state.failAt = before + 2;
  get("panel").querySelector("form").dispatchEvent({type: "submit"});
  assert.equal(get("confirm-drafts").textContent, "保存全部并关闭");
  get("confirm-drafts").click();
  await waitFor(() => !context.__t.working, "中途失败");
  assert.equal(state.saveCalls.length, before + 2);
  assert.equal(get("panel").open, true);
  assert.equal(context.__t.draftCount, 2);
  assert.match(get("panel-message").textContent, /睡眠后.*模拟后端拒绝写入/);
  state.failAt = null;
  get("panel").dispatchEvent({type: "cancel"});
  assert.doesNotMatch(get("draft-changes").textContent, /最大处理器状态/);
  get("confirm-drafts").click();
  await waitFor(() => !context.__t.working, "保存并关闭");
  assert.equal(state.saveCalls.length, before + 4);
  assert.equal(context.__t.draftCount, 0);
  assert.equal(get("panel").open, false);
});

await test("明确放弃修改并关闭不执行写入", async () => {
  await context.__t.openEditor(state.plans[0], "advanced");
  const get = id => document.getElementById(id);
  const before = state.saveCalls.length;
  buttonByKey(get("setting-list"), maxKey).click();
  setValue(fieldInput("ac-field"), "65");
  get("panel").querySelector("form").dispatchEvent({type: "submit"});
  get("discard-drafts").click();
  assert.equal(state.saveCalls.length, before);
  assert.equal(context.__t.draftCount, 0);
  assert.equal(get("panel").open, false);
});

await test("计划对比按分类和设置联合匹配，识别单侧和 AC/DC 差异", () => {
  const left = [settings.max, settings.sleep, settings.hidden];
  const right = [{...settings.max, AcValue: 32}, {...settings.sleep, DcValue: 45},
    {...settings.hidden, GroupId: groups.unknown.id + "-other"}];
  const rows = context.__t.differences(left, right);
  assert.equal(rows.length, 4);
  assert.ok(rows[0].ac && !rows[0].dc);
  assert.ok(!rows[1].ac && rows[1].dc);
  assert.ok(rows[2].only && rows[3].only);
});

console.log(results.join("\n"));
if (process.exitCode) {
  console.error("\nT001 UI flow tests failed.");
} else {
  console.log("\nT001 UI flow tests passed.");
}
