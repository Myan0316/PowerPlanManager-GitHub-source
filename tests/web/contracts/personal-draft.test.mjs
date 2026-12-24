import assert from "node:assert/strict";
import {readFileSync} from "node:fs";
import test from "node:test";
import vm from "node:vm";

class Node {
  constructor(tag, text, className) {
    this.tag = tag;
    this.textContent = text;
    this.className = className;
    this.children = [];
  }
  append(...items) { this.children.push(...items); }
  focus() { this.focused = true; }
  select() { this.selected = true; }
}

const source = readFileSync(new URL("../../../src/web/power/personal-draft.js", import.meta.url), "utf8");
const context = vm.createContext({
  element: (tag, text = "", className = "") => new Node(tag, text, className),
  field(parent, title, control) {
    const label = new Node("label", title);
    label.append(control);
    parent.append(label);
    return control;
  }
});
for (const key of ["navigator", "api", "localStorage", "fetch"]) {
  Object.defineProperty(context, key, {get() { throw Error("Unexpected side effect: " + key); }});
}
vm.runInContext(source, context);
const {personalDraftJson, appendPersonalDraftPreview} = context;
const plan = "AAAAAAAA-AAAA-4AAA-8AAA-AAAAAAAAAAAA";
const display = {group_id: "7516B95F-F776-4464-8C53-06167F40CC99",
  setting_id: "3C0BC021-C8A8-4E07-A973-6B14CBCB2B7E", value: 0, unit: "s"};
const sleep = {group_id: "238c9fa8-0aad-41ed-83f4-97be242c8f20",
  setting_id: "29f6c1db-86da-48c5-9fdb-f2b67b1f44da", value: 1800, unit: "s"};
const processor = {group_id: "54533251-82be-4824-96c1-47b60b740d00",
  setting_id: "bc5038f7-23e0-4960-96da-33abaf5935ec", value: 85, unit: "%"};
const sheet = {schema_version: 1, plan_id: plan, supply: "dc", changes: [display, sleep, processor]};
const checked = {status: "preview_only", plan_id: plan.toLowerCase(), supply: "dc", issues: [],
  changes: [{input_index: 2, before: 90, after: 85, unit: "%"},
    {input_index: 0, name: "<script>danger</script>", review_id: "secret", before: 300, after: 0, unit: "s"}],
  skipped: [{input_index: 1, reason: "unchanged"}], review_id: "opaque token"};

test("normalizes valid GUIDs, preserves accepted input order and omits noops and display metadata", () => {
  const output = personalDraftJson(JSON.stringify(sheet), checked);
  assert.deepEqual(JSON.parse(output), {...sheet, plan_id: plan.toLowerCase(), changes: [
    {...display, group_id: display.group_id.toLowerCase(), setting_id: display.setting_id.toLowerCase()}, processor]});
  for (const forbidden of ["secret", "token", "before", "script", "review_id", "input_index", "unchanged"])
    assert.ok(!output.includes(forbidden), forbidden);
});

test("a removed item is not exported; an old revision response cannot represent the new revision", () => {
  const reduced = {...sheet, changes: [sleep, processor]};
  const raw = JSON.stringify(reduced);
  assert.equal(personalDraftJson(raw, checked), null);
  const next = {...checked, changes: [{...checked.changes[0], input_index: 1}],
    skipped: [{input_index: 0, reason: "unchanged"}]};
  assert.deepEqual(JSON.parse(personalDraftJson(raw, next)).changes, [processor]);
});

test("blocked, wrong scope, invalid, conflicted or unverified content never displays an export", () => {
  const raw = JSON.stringify(sheet);
  for (const mismatch of [{status: "blocked"}, {plan_id: processor.setting_id}, {supply: "ac"},
    {issues: ["unknown"]}, {skipped: []}, {skipped: [{input_index: 1, reason: "unverified"}]},
    {changes: [{...checked.changes[0], after: 80}, checked.changes[1]]},
    {changes: [checked.changes[0], checked.changes[0]]}]) {
    assert.equal(personalDraftJson(raw, {...checked, ...mismatch}), null);
  }
  for (const malformed of [raw + "x", " ".repeat(8193), JSON.stringify({...sheet, confirmed: true}),
    JSON.stringify({...sheet, changes: [{...display, token: "approval"}, sleep, processor]})])
    assert.equal(personalDraftJson(malformed, checked), null);
  const output = new Node("section");
  appendPersonalDraftPreview(output, raw, {...checked, status: "blocked"});
  assert.deepEqual(output.children, []);
});

test("a read-only single selection action only selects the canonical textarea", () => {
  const output = new Node("section");
  appendPersonalDraftPreview(output, JSON.stringify(sheet), checked);
  const [section] = output.children;
  const [summary, guidance, label, button] = section.children;
  const [box] = label.children;
  assert.equal(summary.textContent, "保留这份草案");
  assert.match(guidance.textContent, /手动复制.*重新核对原基底/);
  assert.equal(button.textContent, "选中草案 JSON");
  assert.equal(box.readOnly, true);
  assert.equal(box.value, personalDraftJson(JSON.stringify(sheet), checked));
  assert.equal(box.selected, undefined);
  button.onclick();
  assert.equal(box.focused, true);
  assert.equal(box.selected, true);
});
