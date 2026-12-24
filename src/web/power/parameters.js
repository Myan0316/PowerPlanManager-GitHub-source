// The advanced page lives in the main frame. Only confirmation uses a dialog.
const parameterEditor = (() => {
  const P = parameters;
  const limit = 10;
  const sideLabels = {ac: "插电", dc: "电池"};
  const message = error => error?.message || String(error);
  let page, loading = false, sequence = 0, review, grant = {}, expiresTimer;
  let groups = new Map(), controls = new Map();
  const visible = () => page && !el("editor-view").hidden;
  const blocked = () => !page || page.deleted || !page.snapshot || loading || working || busy ||
    planStatus !== "ready" || window.workspace.unknown() || !!P.pending();
  const button = (text, click) => {
    const b = element("button", text);
    b.type = "button";
    b.onclick = click;
    return b;
  };
  const active = () => plans.find(p => p.active && planStatus === "ready");
  const authorized = () => grant.expires * 1000 > Date.now();

  function showGrant(value) {
    grant = value || {};
    clearTimeout(expiresTimer);
    const label = el("editor-auth");
    label.textContent = authorized() ? "参数写入已授权" : grant.policy === "onEntry" ? "尚未授权" :
      grant.elevated ? "当前进程为管理员" : "保存时按需授权";
    if (authorized()) {
      expiresTimer = setTimeout(() => showGrant({ ...grant, expires: null }),
        Math.max(0, grant.expires * 1000 - Date.now()));
    }
    if (review && !working) confirmLabel();
  }

  async function authorization() {
    try { showGrant(await api.authorization_status()); }
    catch { showGrant({}); }
  }

  function notice(text = "", action, handler) {
    const box = el("editor-notice");
    box.dataset.scope = String(text === scopeText());
    box.replaceChildren();
    if (text) box.append(element("span", text));
    if (action) box.append(button(action, handler));
  }

  function remember() {
    if (!page || !visible()) return;
    const node = document.activeElement;
    if (node.dataset?.side || node.id === "search") {
      page.focus = {key: node.dataset.key, side: node.dataset.side, id: node.id,
        start: node.selectionStart, end: node.selectionEnd};
    }
    page.scroll = el("setting-list").scrollTop;
    page.navScroll = el("category-nav").scrollTop;
  }

  function focusSaved(fallback = false) {
    const saved = page?.focus;
    const target = saved?.key ? controls.get(saved.key)?.[saved.side] : el(saved?.id || "search");
    if (target && !target.disabled && target.getClientRects().length) {
      target.focus({preventScroll: true});
      if (saved?.start != null && target.setSelectionRange) target.setSelectionRange(saved.start, saved.end);
      // Preserve the inner row scroll, but do not restore focus behind the
      // compact editor's own scrollport when coming back from another page.
      const editor = el("editor-view");
      if (editor.scrollHeight > editor.clientHeight && getComputedStyle(editor).overflowY === "auto") {
        const clip = editor.getBoundingClientRect();
        const bounds = target.getBoundingClientRect();
        if (bounds.top < clip.top) editor.scrollTop += bounds.top - clip.top - 4;
        else if (bounds.bottom > clip.bottom) editor.scrollTop += bounds.bottom - clip.bottom + 4;
      }
    } else if (fallback) el("search").focus();
  }

  function scopeText() {
    if (planStatus !== "ready") return "当前计划未确认，请刷新并核对。";
    const now = active();
    return page.id === now?.id ? "保存后将重新应用当前计划。" :
      "正在编辑“" + page.name + "”，保存不会启用此计划。";
  }

  function status() {
    if (!visible()) return;
    const info = el("editor-notice");
    if (info.dataset.scope === "true") info.textContent = scopeText();
    const pending = [...page.drafts.values()];
    const count = pending.length;
    const values = pending.reduce((n, d) => n + P.sides.filter(s => P.changed(d, s)).length, 0);
    const errors = pending.some(d => P.sides.some(s => P.issue(d, s)));
    el("editor-title").textContent = "高级设置 · " + page.name;
    el("editor-title").title = page.name;
    el("discard-drafts").disabled = !count || working || !!P.pending();
    el("save-all").hidden = !!P.pending() || window.workspace.unknown();
    el("save-all").disabled = blocked() || !count || errors;
    el("first-error").hidden = !errors || !!page.deleted;
    el("first-error").disabled = working || loading;
    el("draft-status").textContent = count ? count + " 项参数 · " + values + " 个值" : "无待保存修改";
    el("back-editor").disabled = working;
    el("editor-auth").disabled = working;
    el("hidden-settings").disabled = loading || working || !!page.deleted;
    el("setting-list").inert = working;
    for (const [id, control] of controls) {
      const draft = page.drafts.get(id);
      control.single.disabled = !draft || blocked() || P.sides.some(s => P.issue(draft, s));
    }
    const counts = new Map();
    for (const d of pending) {
      const group = d.baseline.GroupId;
      counts.set(group, (counts.get(group) || 0) + 1);
    }
    for (const [id, choice] of groups) {
      const n = id ? counts.get(id) || 0 : count;
      const badge = choice.querySelector("small");
      badge.hidden = !n;
      badge.textContent = String(n);
      choice.setAttribute("aria-label", choice.title + (n ? "，已修改 " + n + " 项" : ""));
    }
    for (const opt of el("category-select").options) {
      const n = opt.value ? counts.get(opt.value) : count;
      opt.text = opt.dataset.label + (n ? " · " + n : "");
    }
  }

  function filtered() {
    const term = page.search.trim().toLowerCase();
    return page.rows.filter(row => term ? matchesSetting(row, term) :
      !page.category || row.GroupId === page.category);
  }

  function categories() {
    const data = categoryGroups(page.rows).filter(group => group.id);
    if (!data.some(g => g.id === page.category)) page.category = "";
    const select = el("category-select");
    const entries = [{id: "", name: "全部分类"}, ...data];
    select.replaceChildren(...entries.map(g => {
      const opt = option(g.id, g.name);
      opt.dataset.label = g.name;
      return opt;
    }));
    select.value = page.category;
    groups = drawCategoryNav(el("category-nav"), data, page.category, category, page.drafts.size);
    for (const g of entries) groups.get(g.id).title = g.name;
    el("category-nav").scrollTop = page.navScroll || 0;
  }

  function category(id) {
    page.search = el("search").value = "";
    page.beforeSearch = null;
    page.category = el("category-select").value = id;
    page.page = page.scroll = 0;
    updateCategorySelection(groups, id);
    draw();
  }

  function search() {
    const term = el("search").value;
    if (!page.search && term) {
      page.beforeSearch = {page: page.page, scroll: el("setting-list").scrollTop, expanded: page.expanded};
    }
    page.search = term;
    page.page = page.scroll = 0;
    if (!term && page.beforeSearch) {
      Object.assign(page, page.beforeSearch);
      page.beforeSearch = null;
    }
    updateCategorySelection(groups, term.trim() ? "" : page.category);
    el("category-select").value = term.trim() ? "" : page.category;
    draw();
  }

  function position(row, side, focus = true) {
    page.category = row.GroupId || "";
    page.search = el("search").value = "";
    page.beforeSearch = null;
    page.expanded = P.key(row);
    page.page = Math.max(0, Math.floor(filtered().findIndex(r => P.key(r) === page.expanded) / limit));
    page.scroll = 0;
    categories();
    draw();
    if (focus) {
      const control = controls.get(page.expanded);
      const target = control?.[side];
      (target && !target.disabled ? target : control?.toggle)?.focus();
      control?.row.scrollIntoView({block: "nearest"});
    }
  }

  function refreshRow(row, control) {
    const id = P.key(row);
    const draft = page.drafts.get(id);
    control.row.classList.toggle("has-draft", !!draft);
    for (const side of P.sides) {
      const input = control[side];
      const issue = draft ? P.issue(draft, side) : "";
      const changed = draft && P.changed(draft, side);
      const label = control.notes[side];
      const note = changed ? "已修改，原值 " + formatted(draft.baseline, draft.baseline[P.field[side]]) : "";
      input.classList.toggle("modified", !!changed);
      input.setAttribute("aria-invalid", String(!!issue));
      input.setAttribute("aria-label", settingName(row) + "，" + P.sideName[side] +
        (note ? "，" + note : "") + (issue ? "，" + issue : ""));
      label.textContent = issue || (changed ? "已修改" : "");
      label.title = issue || note;
      label.hidden = !issue && !changed;
      const slider = control.sliders[side];
      if (slider) {
        // An invalid precise value stays exactly as entered; range cannot clamp it.
        slider.disabled = input.disabled || !!issue || !!P.validate(row, input.value);
        slider.classList.toggle("slider-unavailable", slider.disabled);
        if (!slider.disabled) {
          const value = String(Number(input.value));
          if (slider.value !== value) slider.value = value;
          slider.setAttribute("aria-valuetext", value + "%");
        }
      }
    }
    control.single.disabled = !draft || blocked() || P.sides.some(s => P.issue(draft, s));
    control.undo.disabled = !!draft?.conflict || (!draft && !page.undo?.has(id));
    control.undo.textContent = !draft && page.undo?.has(id) ? "撤销恢复" : "恢复原值";
  }

  function hasPercentSlider(row) {
    const {Min, Max, Increment} = row;
    return row.Unit === "%" && !row.ReadOnlyReason && !row.Choices?.length &&
      [Min, Max, Increment].every(Number.isSafeInteger) &&
      Min >= 0 && Max <= 100 && Max > Min && Increment > 0 && (Max - Min) % Increment === 0;
  }

  function inputFor(row, side, control, expanded) {
    const id = P.key(row);
    const d = page.drafts.get(id);
    const value = d?.[side] ?? row[P.field[side]];
    const cell = element("div", "", "parameter-cell");
    const line = element("label");
    const brief = element("span", sideLabels[side], "short-label");
    const note = element("small");
    const time = isTimeSetting(row);
    let choices = row.Choices?.map(c => option(c.Value, c.Name)) || [];
    if (time && !page.precise.has(id) && !row.ReadOnlyReason && !P.validate(row, value)) {
      const values = [0, 60, 120, 300, 600, 900, 1200, 1800, 3600, 7200, 14400, Number(value)];
      choices = [...new Set(values)].sort((a, b) => a - b).filter(v => !P.validate(row, v))
        .map(v => option(v, duration(v)));
    }
    const input = element(choices.length ? "select" : "input");
    line.append(brief, input);
    if (choices.length) {
      if (!choices.some(o => o.value === String(value))) choices.push(option(value, String(value)));
      input.append(...choices);
    } else {
      input.type = "text";
      input.inputMode = "numeric";
      input.autocomplete = "off";
      const unit = time ? "秒" : row.Unit;
      if (unit) line.append(element("span", unit, "parameter-unit"));
    }
    input.disabled = !!row.ReadOnlyReason || !page.snapshot || !!page.deleted;
    input.value = value ?? "";
    input.dataset.key = id;
    input.dataset.side = side;
    const edit = () => {
      page.undo?.delete(id);
      P.edit(page, row, side, input.value);
      refreshRow(row, control);
      P.publish();
    };
    input.oninput = edit;
    input.onselect = () => {
      if (page.focus?.key === id && page.focus.side === side) {
        Object.assign(page.focus, {start: input.selectionStart, end: input.selectionEnd});
      }
    };
    control[side] = input;
    control.notes[side] = note;
    cell.append(line, note);
    if (expanded && hasPercentSlider(row)) {
      const slider = element("input", "", "parameter-slider");
      slider.type = "range";
      slider.min = row.Min;
      slider.max = row.Max;
      slider.step = row.Increment;
      slider.setAttribute("aria-label", settingName(row) + "，" + P.sideName[side] + "百分比滑块");
      slider.oninput = () => {
        if (slider.disabled || P.validate(row, slider.value)) return;
        input.value = slider.value;
        edit();
      };
      control.sliders[side] = slider;
      cell.append(slider);
    }
    return cell;
  }

  function rowNode(row) {
    const id = P.key(row);
    const draft = page.drafts.get(id);
    const node = element("section", "", "parameter-row");
    const expanded = page.expanded === id || !!draft?.conflict && page.collapse !== id;
    const toggle = button("", () => {
      remember();
      page.expanded = expanded ? "" : id;
      page.collapse = expanded ? id : null;
      draw();
      controls.get(id).toggle.focus({preventScroll: true});
      controls.get(id).row.scrollIntoView({block: "nearest"});
    });
    toggle.className = "parameter-name";
    toggle.append(element("span", settingName(row)));
    if (page.search || !page.category) toggle.append(element("small", categoryName(row) || "未分组"));
    else if (row.ReadOnlyReason) toggle.append(element("small", "只读 · 展开查看原因"));
    else if (!row.Choices?.length) toggle.append(element("small", "范围 " + row.Min + "～" + row.Max + (row.Unit || "")));
    toggle.setAttribute("aria-expanded", String(expanded));
    const control = {row: node, toggle, notes: {}, sliders: {}};
    controls.set(id, control);
    node.append(toggle, ...P.sides.map(s => inputFor(row, s, control, expanded)));
    const details = element("div", "", "parameter-info");
    details.hidden = !expanded;
    const range = row.ReadOnlyReason || (row.Choices?.length ? "使用本机提供的选项。" :
      "范围 " + row.Min + "～" + row.Max + (row.Unit || "") + "，步长 " + row.Increment);
    details.append(element("span", range));
    if (draft?.conflict) {
      for (const s of P.sides) {
        if (draft.conflict[s] == null) continue;
        details.append(element("p", sideLabels[s] + "已被其他程序修改。原值 " +
          draft.baseline[P.field[s]] + " · 现值 " + draft.conflict[s] + " · 草稿 " + draft[s], "warning-text"));
      }
      for (const keep of [false, true]) {
        details.append(button(keep ? "按现值重新编辑" : "采用现值", () => {
          remember();
          P.resolve(page, id, keep);
          draw();
          P.publish();
          controls.get(id).toggle.focus();
        }));
      }
    }
    if (isTimeSetting(row) && !row.ReadOnlyReason) {
      const exact = checkbox(details, "使用精确秒数", page.precise.has(id));
      exact.onchange = () => {
        remember();
        if (exact.checked) page.precise.add(id);
        else page.precise.delete(id);
        draw();
        controls.get(id).ac.focus();
      };
    }
    control.undo = button("恢复原值", () => {
      remember();
      page.undo ||= new Map();
      if (page.drafts.has(id)) {
        page.undo.set(id, page.drafts.get(id));
        page.drafts.delete(id);
      } else if (page.undo.has(id)) {
        page.drafts.set(id, page.undo.get(id));
        page.undo.delete(id);
      }
      draw();
      P.publish();
      controls.get(id).undo.focus();
    });
    control.single = button("仅保存此项", () => preview(id));
    const tech = element("details");
    tech.append(element("summary", "技术标识"), element("code", id));
    details.append(control.undo, control.single, tech);
    node.append(details);
    refreshRow(row, control);
    return node;
  }


  function draw() {
    controls = new Map();
    const rows = filtered();
    const total = Math.max(1, Math.ceil(rows.length / limit));
    page.page = Math.min(total - 1, page.page);
    const start = page.page * limit;
    const list = el("setting-list");
    const pager = el("setting-pages");
    list.replaceChildren(...rows.slice(start, start + limit).map(rowNode));
    if (!rows.length) list.append(emptyState(loading ? "正在读取参数…" : "没有匹配的设置，请更换分类或搜索词。"));
    el("setting-count").textContent = rows.length + " 项";
    list.scrollTop = page.scroll || 0;
    pager.replaceChildren();
    if (total > 1) {
      function move(step) {
        page.page += step;
        page.scroll = 0;
        draw();
        el("setting-list").focus();
      }
      const previous = button("上一页", () => move(-1));
      const next = button("下一页", () => move(1));
      previous.disabled = !page.page;
      next.disabled = page.page === total - 1;
      pager.append(previous, element("span", (page.page + 1) + " / " + total), next);
    }
    status();
  }

  function copyInput(drafts) {
    const text = drafts.map(d => [settingName(d.baseline), P.key(d.baseline), "插电 " + d.ac,
      "电池 " + d.dc].join(" · ")).join("\n");
    const body = openPanel("保留草稿 · " + page.name);
    const area = element("textarea");
    area.readOnly = true;
    area.rows = 8;
    area.value = text;
    area.setAttribute("aria-label", "可复制的草稿");
    body.append(element("p", "请复制以下内容另存。不会自动应用到同名计划。"), area,
      button("选中全部", () => area.select()));
    area.select();
  }

  function deletedPlan() {
    loading = false;
    controls.clear();
    groups.clear();
    el("category-nav").replaceChildren();
    el("category-select").replaceChildren();
    el("setting-pages").replaceChildren();
    const list = el("setting-list");
    list.replaceChildren(emptyState("原计划已不存在。草稿仍按原标识保留，无法写入其他计划。"));
    if (page.drafts.size) list.append(button("复制草稿另存", () => copyInput([...page.drafts.values()])));
    el("setting-count").textContent = "";
    notice();
    status();
  }

  async function load(target = "", focus = false) {
    if (!visible()) return;
    const owner = page;
    const token = ++sequence;
    const started = performance.now();
    const stats = {source: "系统"};
    const valid = () => token === sequence && owner === page && visible();
    if (page.deleted) return deletedPlan();
    const hidden = page.hidden;
    const hadFocus = el("setting-list").contains(document.activeElement);
    loading = true;
    el("hidden-settings").checked = hidden;
    el("search").value = page.search;
    el("setting-list").setAttribute("aria-busy", "true");
    notice("正在核对参数…");
    status();
    function display(data, stale) {
      if (!valid()) return;
      if (stale) {
        page.rows = data.Settings;
        page.snapshot = null;
      } else P.hydrate(page, data);
      categories();
      draw();
    }
    try {
      const data = await P.snapshot(owner.id, hidden, {stats, stale: data => display(data, true)});
      if (!valid()) return;
      loading = false;
      display(data, false);
      const row = commonIds[target] && page.rows.find(r => r.SettingId === commonIds[target]);
      if (row) position(row, "ac");
      else if (focus || hadFocus) focusSaved(true);
      notice(commonIds[target] && !row ? "本机未提供该参数。可尝试包含隐藏项。" : scopeText());
      window.performance?.clearMarks?.("parameters-ready");
      window.performance?.mark?.("parameters-ready");
      requestAnimationFrame(() => {
        if (!valid() || !owner.snapshot) return;
        stats.ms = performance.now() - started;
        sessionTimings.firstPage ??= stats;
        sessionTimings.latestPage = stats;
      });
    } catch (error) {
      if (!valid()) return;
      loading = false;
      page.snapshot = null;
      draw();
      notice("无法读取参数。" + message(error), "重试", () => load());
    } finally {
      if (valid()) {
        el("setting-list").removeAttribute("aria-busy");
        status();
      }
    }
  }

  function open(plan, action = "advanced") {
    remember();
    page = P.session(plan);
    selected = page.id;
    window.workspace.showEditor();
    el("category-nav").replaceChildren();
    el("setting-list").replaceChildren(emptyState("正在读取参数…"));
    el("setting-pages").replaceChildren();
    el("category-select").replaceChildren();
    controls.clear();
    groups.clear();
    authorization();
    return load(action, true);
  }

  function resume() {
    if (!page) return;
    window.workspace.showEditor(true);
    authorization();
    return load("", true);
  }

  function back() {
    if (working) return;
    remember();
    sequence++;
    loading = false;
    if (page.deleted || !plans.some(p => p.id === page.id)) selected = active()?.id ?? plans[0]?.id;
    else selected = page.id;
    const returnedToTask = window.workspace.backFromEditor();
    render();
    if (returnedToTask) return;
    const item = el("plans").querySelector('[aria-pressed="true"]');
    if (item && !item.hidden && item.getClientRects().length) item.focus();
    else document.querySelector('[data-tool="advanced"]').focus();
  }

  async function locate(draft, side) {
    if (!draft) return;
    const key = P.key(draft.baseline);
    if (!page.rows.some(row => P.key(row) === key) && !page.hidden) {
      page.hidden = true;
      await load();
    }
    const row = page.rows.find(r => P.key(r) === key);
    if (!row) {
      if (!page.snapshot) return;
      notice("本机已无法提供“" + settingName(draft.baseline) + "”。", "复制草稿", () => copyInput([draft]));
      el("editor-notice").append(button("放弃此项", () => {
        if (!confirm("仅放弃此项的草稿？")) return;
        page.drafts.delete(key);
        notice(scopeText());
        P.publish();
      }));
      return;
    }
    position(row, side);
  }

  function firstError() {
    for (const d of page.drafts.values()) {
      const side = P.sides.find(s => P.issue(d, s));
      if (side) return locate(d, side);
    }
  }

  function confirmLabel() {
    if (!review || review.result) return;
    const renew = grant.policy === "onEntry" &&
      (!authorized() || grant.expires - Date.now() / 1000 < 25 + review.sideCount * 2);
    review.renew = renew;
    el("confirm-drafts").textContent = renew ? "授权并保存" : "确认保存 " + review.chosen.length + " 项";
    el("draft-notice").textContent = scopeText() + (renew ? "将申请本次专业模式的参数写入授权。" :
      authorized() ? "使用当前参数授权。" : "需要权限时，Windows 将请求一次授权。") +
      (review.only ? "其他草稿不会提交。" : "包含所有分类及筛选外的修改。");
  }

  function draftLine(d) {
    const row = d.baseline;
    const li = element("li");
    li.append(element("strong", settingName(row)), element("small", categoryName(row)));
    for (const side of P.sides) {
      if (!P.changed(d, side)) continue;
      li.append(element("p", P.sideName[side] + "　" + formatted(row, row[P.field[side]]) +
        " → " + formatted(row, Number(d[side]))));
    }
    return li;
  }

  async function preview(only) {
    if (blocked() || review) return;
    const chosen = only ? [page.drafts.get(only)].filter(Boolean) : [...page.drafts.values()];
    if (!chosen.length) return;
    if (chosen.some(d => P.sides.some(s => P.issue(d, s)))) return firstError();
    if (chosen.length > 64) {
      notice("一次最多保存 64 项。请展开参数并用“仅保存此项”分批确认，其他草稿会保留。");
      return;
    }
    const count = chosen.reduce((n, d) => n + P.sides.filter(s => P.changed(d, s)).length, 0);
    let batch;
    try { batch = P.capture(page, chosen); }
    catch (error) { notice("无法建立本次预览。" + message(error)); return; }
    review = {only, chosen, sideCount: count, trigger: document.activeElement, batch, snapshot: page.snapshot};
    el("draft-title").textContent = page.name + " · " + chosen.length + " 项修改，" + count + " 个值";
    el("backup-folder").hidden = true;
    el("draft-progress").textContent = "";
    writeStep();
    el("confirm-drafts").disabled = true;
    el("confirm-drafts").hidden = false;
    el("cancel-drafts").textContent = "继续编辑";
    displayPages(el("draft-changes"), el("draft-pages"), chosen, draftLine, 6);
    confirmLabel();
    el("draft-review").showModal();
    el("cancel-drafts").focus();
    const current = review;
    await authorization();
    if (current === review) el("confirm-drafts").disabled = blocked();
  }

  function closeReview() {
    if (working || !review) return;
    const previous = review;
    review = null;
    el("draft-review").close();
    if (previous.trigger?.isConnected && !previous.trigger.disabled) previous.trigger.focus();
    else focusSaved(true);
  }

  const stages = {preflight: "正在核对修改", recheck: "正在复核原值", authorization: "正在等待 Windows 授权",
    backup: "正在备份", rollback: "正在回退已写入的值", reapply: "正在重新应用当前计划", readback: "正在读回核对"};

  function writeStep(event) {
    const track = el("draft-write-step");
    const {current, total} = event || {};
    const show = event?.stage === "writing" && Number.isSafeInteger(current) && Number.isSafeInteger(total) &&
      total > 1 && total <= review.sideCount && current >= 1 && current <= total;
    track.hidden = !show;
    // Native emits "writing" *before* the current write. Only earlier steps
    // can fill the track; rollback/readback are never presented as completion.
    if (show) track.style.setProperty("--completed-writes", (current - 1) / total);
    else track.style.removeProperty("--completed-writes");
  }

  function progress(event) {
    if (!working || !review?.batch || review.batch.request.requestId !== event.requestId) return;
    el("draft-progress").textContent = event.stage === "writing" ?
      "正在写入 " + event.current + "/" + event.total + " 个值" : stages[event.stage] || "正在核对";
    writeStep(event);
  }

  function resultLine(item) {
    const d = review.chosen.find(d => P.key(d.baseline) === item.groupId + "/" + item.settingId);
    const li = element("li");
    li.append(element("strong", settingName(d.baseline)));
    const states = {verified: "已保存", restored: "已还原", conflict: "外部变化", failed: "未写入",
      unchanged: "未改动", unknown: "未确认", notAttempted: "未执行"};
    for (const s of P.sides) {
      const value = item[s];
      if (value.state === "unchanged") continue;
      li.append(element("p", sideLabels[s] + " · " + states[value.state] + "　原值 " + value.before +
        " · 现值 " + (value.observed ?? "未读回") + " · 草稿 " + value.target));
    }
    return li;
  }

  async function folder() {
    try { await api.open_backups(); }
    catch (error) { el(review ? "draft-progress" : "editor-notice").textContent = message(error); }
  }

  function present(result) {
    const saved = result.items.filter(row => P.sides.every(s => ["verified", "unchanged"].includes(row[s].state))).length;
    const titles = {
      verified: "已保存并核对 " + saved + " 项。", unchanged: "没有需要写入的变化。",
      cancelled: "已取消授权，草稿已保留。", rejected: "未保存，草稿已保留。",
      conflict: "系统值已变化，请核对后重新预览。", rolledBack: "未保存，已恢复本批原值。草稿已保留。",
      partial: saved + " 项已保存，" + (result.items.length - saved) + " 项需处理。",
      unknown: "无法确认写入结果，请刷新并核对。", busy: "已有操作正在进行，本次未执行。"
    };
    review.result = result;
    const explanation = titles[result.status] || titles.unknown;
    const backup = result.backupPath;
    const now = active();
    if (["verified", "unchanged"].includes(result.status)) {
      const live = result.activeRefresh === "failed" ? "当前参数尚未确认生效。" :
        now ? "当前启用“" + now.name + "”。" : "当前计划待核对。";
      closeReview();
      notice(explanation + live + (result.notice || ""), backup ? "查看备份" : null, folder);
      return;
    }
    el("draft-title").textContent = explanation;
    el("draft-notice").textContent = result.notice || "";
    el("draft-progress").textContent = backup ? "备份已保留。" : "";
    el("backup-folder").hidden = !backup;
    el("confirm-drafts").hidden = result.status !== "unknown";
    el("confirm-drafts").disabled = false;
    el("confirm-drafts").textContent = "刷新并核对";
    el("cancel-drafts").textContent = "返回编辑";
    displayPages(el("draft-changes"), el("draft-pages"), result.items, resultLine, 5);
    el("cancel-drafts").focus();
    notice(explanation, backup ? "查看备份" : null, folder);
  }


  function validateReply(batch, result) {
    const allowed = ["verified", "unchanged", "conflict", "rejected", "cancelled",
      "rolledBack", "partial", "unknown", "busy"];
    if (!allowed.includes(result?.status) || result.requestId !== batch.request.requestId ||
        result.planId !== batch.request.id || !Array.isArray(result.items)) throw Error("保存响应不完整。");
    if (!result.items.length && ["unknown", "busy", "rejected"].includes(result.status)) return;
    if (result.items.length !== batch.request.items.length) throw Error("保存明细不完整。");
    result.items.forEach((item, i) => {
      const expected = batch.request.items[i];
      if (expected.groupId !== item.groupId || expected.settingId !== item.settingId ||
          P.sides.some(s => item[s]?.before !== expected.expected[s] ||
            item[s]?.target !== (expected.target[s] ?? expected.expected[s]) ||
            !["verified", "unchanged", "notAttempted", "restored", "conflict", "failed", "unknown"].includes(item[s]?.state) ||
            item[s].state === "verified" && item[s].observed !== item[s].target ||
            result.status === "verified" && (item[s].observed !== item[s].target ||
              item[s].state !== (item[s].before === item[s].target ? "unchanged" : "verified")))) {
        throw Error("核对目标与草稿不符。");
      }
    });
  }

  async function submit() {
    if (working || !review) return;
    if (review.result) {
      closeReview();
      return refreshPlans();
    }
    if (blocked()) {
      el("draft-progress").textContent = "计划状态已变化，请返回编辑并刷新。";
      return;
    }
    const batch = review.batch;
    if (review.snapshot !== page.snapshot || batch.page !== page ||
        [...batch.versions].some(([id, revision]) => page.drafts.get(id)?.revision !== revision)) {
      el("draft-progress").textContent = "预览已过期，请返回编辑并重新预览。";
      el("confirm-drafts").disabled = true;
      return;
    }
    working = true;
    el("cancel-drafts").disabled = el("confirm-drafts").disabled = true;
    el("draft-progress").textContent = review.renew ? "正在等待 Windows 授权" : "正在核对 " + review.chosen.length + " 项修改";
    window.workspace.renderStatus();
    const start = performance.now();
    let result, sent = false;
    try {
      if (review.renew) showGrant(await api.authorize_parameters());
      sent = true;
      result = (await api.operation("saveBatch", batch.request)).value;
      validateReply(batch, result);
      P.apply(batch, result);
    } catch (err) {
      result = {status: sent ? "unknown" : "cancelled", requestId: batch.request.requestId,
        planId: page.id, items: [], notice: sent ? "响应丢失，已停止新的写入。请核对本次变更。" : message(err)};
      if (sent) {
        P.apply(batch, result);
        try { await api.report_lost_batch(batch.request); }
        catch { result.notice += "请在连接恢复后刷新。"; }
      }
    }
    try {
      if (result.status === "unknown") {
        planStatus = "partial";
        render();
        await window.workspace.sync();
      } else if (result.status !== "busy") {
        page.undo?.clear();
        await update(false, false);
        if (visible() && !loading && !page.snapshot) await load();
      }
      await authorization();
    } finally {
      working = false;
      writeStep();
      el("cancel-drafts").disabled = false;
      window.workspace.afterAction();
      present(result);
      window.performance?.clearMeasures?.("parameters-submit");
      window.performance?.measure?.("parameters-submit", {start});
      requestAnimationFrame(() => {
        sessionTimings.batch = {id: batch.request.requestId, ms: performance.now() - start};
      });
    }
  }

  function refresh() {
    if (!visible()) return;
    if (page.deleted) return deletedPlan();
    if (!page.snapshot && !P.pending() && planStatus === "ready") {
      remember();
      return load();
    }
    status();
  }

  function init() {
    el("search").oninput = search;
    el("category-select").onchange = e => category(e.target.value);
    el("hidden-settings").onchange = () => {
      remember();
      page.hidden = el("hidden-settings").checked;
      page.snapshot = null;
      page.page = page.scroll = 0;
      load();
    };
    el("back-editor").onclick = back;
    el("editor-auth").onclick = () => preferences.open("permission");
    el("first-error").onclick = firstError;
    el("save-all").onclick = () => preview();
    el("discard-drafts").onclick = () => {
      if (!page.drafts.size || !confirm("放弃“" + page.name + "”的全部 " + page.drafts.size +
          " 项修改？包括当前筛选外的项目。")) return;
      remember();
      page.drafts.clear();
      page.undo?.clear();
      P.publish();
      if (page.deleted) return deletedPlan();
      draw();
      notice("已放弃此计划的草稿。");
    };
    el("draft-review").oncancel = e => { e.preventDefault(); closeReview(); };
    el("cancel-drafts").onclick = closeReview;
    el("confirm-drafts").onclick = submit;
    el("backup-folder").onclick = folder;
    document.addEventListener("focusin", e => {
      const node = e.target;
      if (!visible() || !el("editor-view").contains(node)) return;
      if (node.dataset.side || node.id === "search") {
        page.focus = {key: node.dataset.key, side: node.dataset.side, id: node.id,
          start: node.selectionStart, end: node.selectionEnd};
        node.closest(".parameter-row")?.scrollIntoView({block: "nearest"});
      }
    });
    document.addEventListener("keydown", e => {
      if (!visible() || document.querySelector("dialog[open]") || e.isComposing) return;
      if (e.ctrlKey && e.key.toLowerCase() === "f") {
        e.preventDefault();
        el("search").focus();
        el("search").select();
      } else if (e.ctrlKey && e.key.toLowerCase() === "s") {
        e.preventDefault();
        if (!working && !e.repeat) {
          if (!el("first-error").hidden) firstError();
          else preview();
        }
      } else if (e.key === "Escape") {
        // The enhanced native picker owns Escape while open, not editor navigation.
        if (CSS.supports("selector(select:open)") && document.querySelector("select:open")) return;
        e.preventDefault();
        if (page.search) { el("search").value = ""; search(); }
        else back();
      }
    });
  }

  return {init, open, resume, back, remember, refresh, progress, status, authorization, showGrant,
    focusSaved, visible, current: () => page};
})();

