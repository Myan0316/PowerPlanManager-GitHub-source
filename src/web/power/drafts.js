// Drafts are owned by a plan, never by the visible page or a dialog node.
const parameters = (() => {
  const sessions = new Map();
  const cache = new Map();
  const sides = ["ac", "dc"];
  const field = {ac: "AcValue", dc: "DcValue"};
  const sideName = {ac: "接通电源", dc: "使用电池"};
  const key = row => (row.GroupId + "/" + row.SettingId).toLowerCase();
  const integer = value => /^\d+$/.test(String(value)) && Number(value) <= 4294967295;
  const changed = (d, s) => !integer(d[s]) || Number(d[s]) !== d.baseline[field[s]];
  let revision = 0;
  let sequence = Date.now() * 1000;
  let lastSummary;
  let ruleDirty = false;
  let pending;

  function session(plan) {
    const id = plan.id.toLowerCase();
    if (!sessions.has(id)) {
      sessions.set(id, {id, name: plan.name, drafts: new Map(), precise: new Set(),
        search: "", category: "", page: 0, hidden: false, scroll: 0, rows: []});
    }
    const page = sessions.get(id);
    page.name = plan.name;
    return page;
  }

  function dirtyPages() {
    return [...sessions.values()].filter(page => page.drafts.size);
  }

  function publish() {
    const summary = dirtyPages().map(p => p.name + " · " + p.drafts.size + " 项参数 · " + p.id.slice(0, 8));
    if (ruleDirty) summary.push("自动切换规则");
    const value = JSON.stringify(summary);
    if (lastSummary !== value && api?.mark_draft) {
      lastSummary = value;
      Promise.resolve(api.mark_draft(!!summary.length, summary, ++sequence)).catch(() => {
        lastSummary = null;
        el("message").textContent = "无法登记退出提醒，请在退出前保存修改。";
      });
    }
    window.workspace?.renderStatus();
  }

  function validate(row, value) {
    if (row.ReadOnlyReason) return row.ReadOnlyReason;
    if (!integer(value)) return "请输入 0～4294967295 的整数";
    const n = Number(value);
    if (row.Choices?.length) return row.Choices.some(c => c.Value === n) ? "" : "请选择本机支持的值";
    if (![row.Min, row.Max, row.Increment].every(Number.isInteger) || row.Increment < 1) return "范围不可用";
    return n >= row.Min && n <= row.Max && (n - row.Min) % row.Increment === 0
      ? "" : "请输入 " + row.Min + "～" + row.Max + " 之间、以 " + row.Increment + " 为步长的数值";
  }

  function issue(draft, side) {
    if (draft.missing) return "此设置已不存在";
    if (draft.conflict?.[side] != null) return "系统值已变化，请先核对";
    return validate(draft.baseline, draft[side]);
  }

  function edit(page, row, side, raw) {
    const id = key(row);
    const draft = page.drafts.get(id) || {baseline: row, ac: String(row.AcValue), dc: String(row.DcValue)};
    draft[side] = raw;
    draft.revision = ++revision;
    if (!draft.conflict && !draft.missing && !sides.some(s => changed(draft, s))) page.drafts.delete(id);
    else page.drafts.set(id, draft);
    return draft;
  }

  function observe(draft, values) {
    const conflict = {};
    for (const s of sides) {
      if (values[s] != null && values[s] !== draft.baseline[field[s]]) conflict[s] = values[s];
    }
    draft.conflict = Object.keys(conflict).length ? conflict : null;
  }

  function hydrate(page, data) {
    page.rows = data.Settings;
    page.snapshot = data;
    const latest = new Map(page.rows.map(row => [key(row), row]));
    for (const [id, draft] of page.drafts) {
      const row = latest.get(id);
      if (!row) {
        if (page.hidden) draft.missing = true;
        continue;
      }
      draft.missing = false;
      observe(draft, {ac: row.AcValue, dc: row.DcValue});
      draft.baseline = {...row, AcValue: draft.baseline.AcValue, DcValue: draft.baseline.DcValue};
    }
  }

  function resolve(page, id, keep) {
    const draft = page.drafts.get(id);
    const row = {...draft.baseline};
    for (const s of sides) {
      const now = draft.conflict?.[s];
      if (now == null) continue;
      if (!keep || !changed(draft, s)) draft[s] = String(now);
      row[field[s]] = now;
    }
    draft.baseline = row;
    draft.conflict = null;
    draft.revision = ++revision;
    if (!sides.some(s => changed(draft, s))) page.drafts.delete(id);
    page.rows = page.rows.map(r => key(r) === id ? row : r);
  }

  function invalidate(planId) {
    for (const [k, record] of cache) {
      if (!planId || record.id === planId) cache.delete(k);
    }
    for (const page of sessions.values()) {
      if (!planId || page.id === planId) {
        page.snapshot = null;
        page.undo?.clear();
      }
    }
  }

  // Display reads alone share this cache. Commits and recovery always read
  // from Windows in the desktop process, regardless of the display age.
  function snapshot(id, hidden, {fresh = false, stale, stats} = {}) {
    const k = id + "/" + hidden;
    let entry = cache.get(k);
    if (entry?.pending) {
      if (stats) stats.source = "合并读取";
      return entry.pending;
    }
    if (entry?.data && !fresh) {
      if (performance.now() - entry.time < 20000) {
        if (stats) stats.source = "缓存";
        return Promise.resolve(entry.data);
      }
      stale?.(entry.data);
    }
    entry = {id};
    cache.set(k, entry);
    const start = performance.now();
    entry.pending = api.operation("snapshot", {id, hidden}).then(({value, counts}) => {
      if (stats && counts) Object.assign(stats, counts);
      if (cache.get(k) !== entry) throw Error("参数已失效，请重新读取。");
      if (value.PlanId !== id || value.SettingsError || !value.Settings?.length) {
        throw Error(value.SettingsError || "没有读到可核对的参数。");
      }
      entry.time = performance.now();
      entry.data = value;
      window.performance?.clearMeasures?.("parameters-read");
      window.performance?.measure?.("parameters-read", {start});
      return value;
    }).finally(() => { entry.pending = null; });
    return entry.pending;
  }

  function capture(page, chosen) {
    const versions = new Map();
    const items = chosen.map(d => {
      const row = d.baseline;
      versions.set(key(row), d.revision);
      const target = {};
      for (const s of sides) {
        if (issue(d, s)) throw Error(issue(d, s));
        if (changed(d, s)) target[s] = Number(d[s]);
      }
      return {groupId: row.GroupId, settingId: row.SettingId,
        expected: {ac: row.AcValue, dc: row.DcValue}, target};
    });
    const requestId = crypto.randomUUID?.() || "10000000-1000-4000-8000-100000000000".replace(/[018]/g, c =>
      (Number(c) ^ crypto.getRandomValues(new Uint8Array(1))[0] & 15 >> (Number(c) / 4)).toString(16));
    return {page, versions, request: {id: page.id, requestId, items}};
  }

  function apply(batch, result, reconciled = false) {
    const {request, versions, page} = batch;
    if (result.requestId !== request.requestId || result.planId !== request.id) {
      throw Error("保存响应与请求不一致。");
    }
    if (result.status === "busy") return;
    invalidate(request.id);
    if (result.status === "unknown") {
      pending = batch;
      return;
    }
    const replies = new Map((result.items || []).map(item => [item.groupId + "/" + item.settingId, item]));
    for (const submitted of request.items) {
      const id = submitted.groupId + "/" + submitted.settingId;
      const d = page.drafts.get(id);
      const item = replies.get(id);
      if (!d || versions.get(id) !== d.revision || !item) continue;
      const baseline = {...d.baseline};
      const observed = {};
      for (const s of sides) {
        const current = reconciled ? item[s] : item[s]?.observed;
        observed[s] = current;
        if ((reconciled || item[s]?.state === "verified") && current != null &&
            submitted.target[s] === current && submitted.expected[s] === baseline[field[s]]) {
          baseline[field[s]] = current;
        }
        if (item[s]?.errorCode === "missing") d.missing = true;
      }
      d.baseline = baseline;
      observe(d, observed);
      if (!d.conflict && !d.missing && !sides.some(s => changed(d, s))) page.drafts.delete(id);
      else d.revision = ++revision;
      page.rows = page.rows.map(r => key(r) === id ? baseline : r);
    }
    publish();
  }

  function overview(data) {
    if (data.status !== "ready") return;
    const result = data.reconciled;
    if (pending && pending.request.requestId === result?.requestId && pending.page.id === result.planId) {
      apply(pending, result, true);
      pending = null;
    }
    for (const page of sessions.values()) {
      const plan = data.plans.find(p => p.id === page.id);
      page.deleted = !plan;
      if (plan) page.name = plan.name;
      else invalidate(page.id);
    }
    publish();
  }

  return {session, key, sides, field, sideName, changed, validate, issue, edit, resolve, hydrate,
    snapshot, invalidate, capture, apply, overview, publish, dirtyPages,
    count: id => sessions.get(id)?.drafts.size || 0,
    pending: () => pending, setRuleDirty(value) { ruleDirty = value; publish(); },
    dirty: () => ruleDirty || dirtyPages().length > 0};
})();

