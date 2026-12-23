// No clipboard or filesystem access. The caller must supply a response for the
// exact submitted revision, and discard that response if the revision changes.
function appendPersonalDraftPreview(output, submitted, checked) {
  const canonical = personalDraftJson(submitted, checked);
  if (canonical === null) return;
  const section = element("details");
  section.append(element("summary", "保留这份草案"),
    element("p", "可手动复制 JSON 并自行保存。再次使用时粘贴到“粘贴助手草案”，重新核对原基底；不是跨电脑迁移。"));
  const box = field(section, "已核对的草案 JSON", element("textarea", "", "draft-assistant-json"));
  box.rows = 6;
  box.readOnly = true;
  box.spellcheck = false;
  box.value = canonical;
  const select = element("button", "选中草案 JSON");
  select.type = "button";
  select.onclick = () => {
    box.focus();
    box.select();
  };
  section.append(select);
  output.append(section);
}

function personalDraftJson(submitted, checked) {
  if (typeof submitted !== "string" || submitted.length > 8192 || checked?.status !== "preview_only" ||
      !Array.isArray(checked.issues) || checked.issues.length ||
      !Array.isArray(checked.changes) || !checked.changes.length || !Array.isArray(checked.skipped)) return null;
  const fields = (object, keys) => object !== null && typeof object === "object" && !Array.isArray(object) &&
    Object.keys(object).length === keys.length && keys.every(key => Object.hasOwn(object, key));
  const guid = value => typeof value === "string" && value.length === 36 &&
    /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) &&
    value !== "00000000-0000-0000-0000-000000000000";
  const uint32 = value => Number.isInteger(value) && value >= 0 && value <= 4294967295;
  let raw;
  try {
    raw = JSON.parse(submitted);
  } catch {
    return null;
  }
  if (!fields(raw, ["schema_version", "plan_id", "supply", "changes"]) || raw.schema_version !== 1 ||
      !guid(raw.plan_id) || raw.plan_id.toLowerCase() !== checked.plan_id ||
      !["ac", "dc"].includes(raw.supply) || raw.supply !== checked.supply ||
      !Array.isArray(raw.changes) || !raw.changes.length || raw.changes.length > 5) return null;

  const changes = [];
  const seen = new Set();
  for (const item of raw.changes) {
    if (!fields(item, ["group_id", "setting_id", "value", "unit"]) || !guid(item.group_id) ||
        !guid(item.setting_id) || !uint32(item.value) || !["%", "s", null].includes(item.unit)) return null;
    const group_id = item.group_id.toLowerCase(), setting_id = item.setting_id.toLowerCase();
    const key = group_id + "/" + setting_id;
    if (seen.has(key)) return null;
    seen.add(key);
    changes.push({group_id, setting_id, value: item.value, unit: item.unit});
  }

  const accepted = new Set(), accounted = new Set();
  for (const item of checked.changes) {
    const index = item?.input_index;
    if (!Number.isInteger(index) || !changes[index] || accounted.has(index) || !uint32(item.before) ||
        item.before === item.after || changes[index].value !== item.after || changes[index].unit !== item.unit) return null;
    accepted.add(index);
    accounted.add(index);
  }
  for (const item of checked.skipped) {
    const index = item?.input_index;
    if (item?.reason !== "unchanged" || !Number.isInteger(index) || !changes[index] || accounted.has(index)) return null;
    accounted.add(index);
  }
  if (accounted.size !== changes.length) return null;
  // The old paste entry accepts this exact schema again, but always rechecks
  // the base. Omit unchanged targets and never return display/advisory fields.
  return JSON.stringify({schema_version: 1, plan_id: checked.plan_id, supply: checked.supply,
    changes: changes.filter((_, index) => accepted.has(index))}, null, 2);
}
