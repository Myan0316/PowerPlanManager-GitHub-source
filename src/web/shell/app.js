const el = id => document.getElementById(id);
let plans = [];
let selected;
let busy = false;
let api;
let planStatus = "loading";
let reconciling = false;
const sessionTimings = {};
window.workspace?.init();

const standardPlans = {
  "381b4222-f694-41f0-9685-ff5bb260df2e": {name: "平衡", art: "balanced"},
  "8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c": {name: "高性能", art: "performance"},
  "a1841308-3541-4fab-bc81-f71556f20b4a": {name: "节能", art: "saver"}
};

// All three illustrations share the same 1000 × 300 drawing area.
function paint(ctx, path, colors, {axis = [0, 0, 1000, 0], edge = false} = {}) {
  const fill = ctx.createLinearGradient(...axis);
  colors.forEach((color, index) => fill.addColorStop(index / (colors.length - 1), color));
  const shape = new Path2D(path);
  ctx.fillStyle = fill;
  ctx.fill(shape);
  if (edge) {
    ctx.strokeStyle = "rgba(255,255,255,.4)";
    ctx.lineWidth = 2;
    ctx.stroke(shape);
  }
}

function drawBalanced(ctx) {
  paint(ctx, "M0 210 C260 400 360 14 570 130 S850 300 1020 6 " +
    "L1020 160 C782 382 728 227 560 194 S240 374 0 219Z",
    ["#51d3ff00", "#41c6f49e", "#46defbcc", "#458bfe"], {edge: true});
  paint(ctx, "M0 244 C306 41 373 392 614 143 S868 27 1020 91 " +
    "L1020 235 C812 241 775 102 603 214 S297 106 0 284Z",
    ["#5d8bff00", "#52a3fbbb", "#2063ffdf", "#8871fce0"], {edge: true});
  paint(ctx, "M0 244 C306 41 373 392 614 143 S868 27 1020 91 " +
    "L1020 175 C848 178 814 -16 611 166 S306 55 0 244Z",
    ["#e7fbff00", "#bbeaff5e", "#78d6ff80", "#f9eeff99"], {edge: true});
}

function drawPerformance(ctx) {
  // Light trails taper behind a folded lightning bolt.
  paint(ctx, "M20 290 L1000 10 V165 L280 310Z", ["#ff713500", "#ff773644", "#ff34598a"]);
  paint(ctx, "M60 300 L546 142 L485 212 L940 67 L760 191 L314 300Z",
    ["#ff8c2000", "#ff664ed9", "#ff3266"]);
  paint(ctx, "M185 310 L1000 72 V116 L540 272 L604 204Z",
    ["#ff982700", "#ffb439", "#ff512c"]);
  paint(ctx, "M395 310 L1000 152 V201Z", ["#ff834400", "#f9386355", "#ff4d40dd"]);
  for (const [x, y, length, thickness] of [
    [90, 198, 420, 4], [318, 153, 313, 10], [128, 263, 388, 5],
    [643, 94, 372, 16], [793, 75, 208, 5], [492, 263, 510, 6], [740, 261, 312, 5]
  ]) {
    const end = x + length;
    const top = y - length * .255;
    paint(ctx, `M${x} ${y} L${end} ${top} l${-thickness} ${thickness}Z`,
      ["#ff963700", "#ff9d36", "#ffeb9a"], {axis: [x, y, end, top]});
  }
  ctx.save();
  ctx.shadowColor = "#f9532ab0";
  ctx.shadowBlur = 22;
  paint(ctx, "M710 19 L814 19 L705 125 L797 111 L578 287 L658 169 L566 187Z",
    ["#fff6a2", "#ffbe30", "#ff571e"], {axis: [700, 20, 700, 275], edge: true});
  ctx.restore();
  paint(ctx, "M566 187 L705 125 L797 111 L658 169Z", ["#fffadb", "#ffd962"],
    {axis: [566, 187, 797, 111]});
}

function drawSaver(ctx) {
  // Translucent hills behind a sprig, with separate lit and shaded leaf faces.
  paint(ctx, "M0 234 Q227 93 465 204 T1000 69 V300 H0Z",
    ["#75ce9e00", "#46cdb260", "#1cbbba98"]);
  paint(ctx, "M0 300 Q236 151 463 264 C711 345 819 114 1000 157 V300Z",
    ["#11bca000", "#26b98fc9", "#078f89"]);
  paint(ctx, "M410 300 Q758 106 1000 268 V300Z",
    ["#8fe23e00", "#94db51bd", "#26b983"]);

  ctx.save();
  ctx.translate(650, 258);
  ctx.rotate(-.12);
  paint(ctx, "M0 0 C-40 -134 74 -206 267 -193 C202 -138 238 18 0 0Z",
    ["#068b74", "#36c97d", "#cafa65"], {axis: [0, 0, 267, -193], edge: true});
  paint(ctx, "M0 0 Q62 -124 267 -193 C202 -138 238 18 0 0Z",
    ["#007959", "#14b684", "#90df4a"], {axis: [0, 0, 267, -193]});
  paint(ctx, "M-5 -12 C-54 -161 -162 -133 -251 -164 C-201 -51 -167 16 -5 -12Z",
    ["#a7ee67", "#19bf85", "#078873"], {axis: [-251, -164, -5, -12], edge: true});
  paint(ctx, "M-5 -12 Q-89 -92 -251 -164 C-201 -51 -167 16 -5 -12Z",
    ["#c5f977", "#59d477", "#1aaf73"], {axis: [-251, -164, -5, -12]});
  ctx.strokeStyle = "#dcffc6d9";
  ctx.lineWidth = 4;
  ctx.lineCap = "round";
  ctx.stroke(new Path2D("M-11 49 Q-4 -92 191 -161 M-3 8 Q-55 -70 -172 -124"));
  ctx.restore();
}

function renderArtwork(plan) {
  const canvas = el("wave");
  const art = standardPlans[plan?.id]?.art ?? "balanced";
  if (!canvas || canvas.dataset.art === art) return;
  const ctx = canvas.getContext("2d");
  if (!ctx) return;
  ctx.clearRect(0, 0, canvas.width, canvas.height);
  if (art === "performance") drawPerformance(ctx);
  else if (art === "saver") drawSaver(ctx);
  else drawBalanced(ctx);
  canvas.dataset.art = art;
}

function duration(seconds) {
  if (seconds == null) return "无法读取";
  if (seconds === 0) return "从不";
  const parts = [];
  const hours = Math.floor(seconds / 3600);
  const minutes = Math.floor(seconds / 60) % 60;
  if (hours) parts.push(hours + " 小时");
  if (minutes) parts.push(minutes + " 分钟");
  if (seconds % 60) parts.push(seconds % 60 + " 秒");
  return parts.join(" ");
}

let planIndicator = null;
function syncPlansIndicator() {
  const list = el("plans");
  if (!list || typeof list.prepend !== "function" || typeof list.querySelector !== "function") return;
  if (!planIndicator) {
    planIndicator = document.createElement("span");
    planIndicator.className = "plan-list-indicator";
    planIndicator.setAttribute("aria-hidden", "true");
  }
  if (planIndicator.parentElement !== list) {
    list.prepend(planIndicator);
    list.classList.add("has-indicator");
  }
  const activeBtn = list.querySelector('button[aria-pressed="true"]');
  if (!activeBtn || activeBtn.hidden || !activeBtn.offsetHeight) {
    planIndicator.classList.remove("ready");
    return;
  }
  planIndicator.style.height = activeBtn.offsetHeight + "px";
  planIndicator.style.transform = `translateY(${activeBtn.offsetTop}px)`;
  planIndicator.classList.add("ready");
}
window.syncPlansIndicator = syncPlansIndicator;

function render(createdPlanId) {
  const plan = plans.find(item => item.id === selected);
  const active = planStatus === "ready" ? plans.find(item => item.active) : undefined;
  const isActive = !!plan && plan.id === active?.id;
  if (document.documentElement?.dataset?.mode !== "normal") renderArtwork(plan);
  el("active-plan").textContent = active?.name ?? "无法确认";
  const list = el("plans");
  list.dataset.status = planStatus;
  list.dataset.reading = String(busy && planStatus === "loading");
  const previousScroll = list.scrollTop;
  const newButtons = plans.map(item => {
    const button = document.createElement("button");
    button.append(element("span", item.name, "plan-label"));
    button.dataset.art = standardPlans[item.id]?.art ?? "custom";
    button.dataset.id = item.id;
    button.title = item.name;
    const twins = plans.filter(p => p.name === item.name);
    if (twins.length > 1) button.append(element("span", "同名 " + (twins.indexOf(item) + 1), "twin"));
    button.append(element("span", "", "plan-drafts"));
    button.disabled = busy;
    button.setAttribute("aria-pressed", String(item.id === selected));
    button.setAttribute("aria-label", item.name + (twins.length > 1 ? "，同名 " + (twins.indexOf(item) + 1) : "") +
      (parameters.count(item.id) ? "，有 " + parameters.count(item.id) + " 项修改" : "") +
      (item.id === active?.id ? "，当前启用" : "") +
      (item.id === selected ? "，正在查看" : ""));
    if (item.id === active?.id) {
      const badge = document.createElement("small");
      badge.textContent = "✓ 已启用";
      button.append(badge);
    }
    button.onclick = () => {
      selected = item.id;
      if (planStatus === "ready") el("message").textContent = "";
      render();
      el("plans").querySelector('[aria-pressed=true]')?.focus();
      window.workspace?.showDetail();
    };
    return button;
  });
  if (typeof list.querySelectorAll === "function" && typeof list.append === "function") {
    for (const old of [...list.querySelectorAll("button")]) old.remove();
    list.append(...newButtons);
  } else {
    list.replaceChildren(...newButtons);
  }
  filterPlans();
  list.scrollTop = previousScroll;
  requestAnimationFrame?.(syncPlansIndicator);
  if (createdPlanId && matchMedia("(prefers-reduced-motion: no-preference) and (forced-colors: none)").matches) {
    const row = [...list.children].find(button => button.dataset.id === createdPlanId);
    if (row?.checkVisibility?.()) {
      const clear = () => { delete row.dataset.createdFeedback; };
      row.addEventListener("animationend", clear, {once: true});
      row.addEventListener("animationcancel", clear, {once: true});
      row.dataset.createdFeedback = "";
    }
  }
  el("name").title = plan?.name || "";
  el("name").textContent = plan?.name ?? (planStatus === "loading" ? "正在读取计划…" : "无法读取计划列表");
  el("name").dataset.long = String((plan?.name.length ?? 0) > 7);
  el("state").dataset.active = String(isActive);
  el("guid").textContent = plan?.id ?? "—";
  for (const setting of ["display", "sleep"]) {
    const values = plan?.timeouts[setting];
    el(setting + "-row").hidden = !values || (values.ac == null && values.dc == null);
    for (const source of ["ac", "dc"]) {
      const cell = el(setting + "-" + source);
      const seconds = values?.[source];
      const label = values ? duration(seconds) : "—";
      cell.textContent = label;
      const mirror = el(setting + "-" + source + "-mirror");
      if (mirror) mirror.textContent = label;
      if (seconds > 0 && label.length > 8 && window.workspace) {
        const two = n => String(n).padStart(2, "0");
        const short = element("span", [Math.floor(seconds / 3600), two(Math.floor(seconds / 60) % 60),
          two(seconds % 60)].join(":"), "short-time");
        short.setAttribute("aria-label", label);
        cell.replaceChildren(element("span", label, "long-time"), short);
        cell.title = label;
      } else cell.removeAttribute("title");
    }
  }
  el("state").textContent = plan
    ? (isActive ? "✓ 已启用" :
      planStatus === "ready" ? "未启用 · 正在查看" : "当前启用状态未确认 · 正在查看")
    : "—";
  el("activate").hidden = isActive;
  el("activate").textContent = "启用此计划";
  el("activate").disabled = busy || planStatus !== "ready" || !plan || isActive;
  el("refresh").disabled = busy || !api;
  updateTools(plan);
  window.workspace?.renderStatus();
}

function filterPlans() {
  const term = el("filter-plans").value.trim().toLowerCase();
  const list = el("plans");
  let count = 0;
  for (const button of list.querySelectorAll("button")) {
    button.hidden = !button.title.toLowerCase().includes(term) && !button.dataset.id.includes(term);
    if (!button.hidden) count++;
  }
  list.dataset.empty = String(!count && !!term);
  requestAnimationFrame?.(syncPlansIndicator);
}

async function refreshPlans() {
  if (busy || working || !api || reconciling) return;
  reconciling = true;
  try {
    await reconcilePlans();
  } finally {
    reconciling = false;
  }
}

async function reconcilePlans() {
  window.workspace?.cancelPreview(false);
  parameters.invalidate();
  const pending = parameters.pending();
  if (pending) {
    try { await api.report_lost_batch(pending.request); }
    catch {
      el("message").textContent = "无法与桌面端核对上次写入，请稍后刷新。";
      return;
    }
  }
  await update();
  if (pending && !parameters.pending()) {
    const count = pending.page.drafts.size;
    el("message").textContent = pending.page.deleted ? "原计划已删除。请复制草稿另存或放弃。" :
      "已核对系统现值。" + (count ? "还有 " + count + " 项草稿需要处理。" : "提交的值已在系统中读回。");
  }
}

function refreshAfterPlanCreation(id) {
  return update(false, true, undefined, undefined, id);
}

async function update(activate = false, reconcile = true, menuActive, target = selected, createdPlanId) {
  if (busy || !api || (activate && planStatus !== "ready")) return;
  // Only the confirmed result of an explicit user create may highlight a row,
  // and only if the following complete read actually adds it to this list.
  const isNewPlan = createdPlanId && !plans.some(plan => plan.id === createdPlanId);
  busy = true;
  const expected = menuActive ?? plans.find(plan => plan.active)?.id;
  if (!activate) planStatus = "loading";
  render();
  const message = el("message");
  message.textContent = activate ? "正在切换…" : "正在读取…";
  try {
    if (!activate && api.plan_overview) {
      const overview = await api.plan_overview(reconcile);
      plans = overview.plans;
      planStatus = overview.status;
      parameters.overview(overview);
      if (planStatus === "ready") message.textContent = overview.reconciled?.notice || "";
      else {
        const summary = planStatus === "partial" ? "计划列表部分可读。" : "读取计划列表失败。";
        message.textContent = summary + " 电源写入已暂停，请点击“刷新”重试。\n" + overview.message;
      }
    } else {
      plans = await (activate ? api.activate(target, expected) : api.list_plans());
      planStatus = "ready";
      parameters.overview({plans, status: "ready"});
      message.textContent = activate ? "已启用所选计划。" : "";
    }
    if (!plans.some(p => p.id === selected)) {
      selected = (plans.find(p => planStatus === "ready" && p.active) ?? plans[0])?.id;
    }
  } catch (error) {
    planStatus = activate && plans.length ? "partial" : "failed";
    if (!activate) plans = [];
    message.textContent = (activate ? "无法确认切换结果。" : "读取计划列表失败。") +
      " 请点击“刷新”核对。\n" + (error.message || String(error));
  } finally {
    await window.workspace?.sync();
    busy = false;
    render(isNewPlan && planStatus === "ready" ? createdPlanId : undefined);
    await parameterEditor.refresh();
    window.workspace?.afterAction();
  }
}

el("filter-plans").oninput = filterPlans;
el("refresh").onclick = refreshPlans;
el("name").tabIndex = 0;
el("name").onclick = () => {
  if (planStatus !== "ready" || working || busy) return;
  const body = openPanel("所选计划");
  body.append(element("p", el("name").textContent), element("code", selected));
};
el("name").onkeydown = e => {
  if (e.key === "Enter" || e.key === " ") { e.preventDefault(); el("name").click(); }
};
el("activate").onclick = () => update(true);
async function connect() {
  if (api) return;
  api = window.pywebview.api;
  el("source").textContent = "本机";
  window.performance?.mark?.("bridge-ready");
  const theme = loadTheme().then(() => {
    window.performance?.mark?.("theme-ready");
    return window.workspace?.mode(appearance.Workspace, false);
  });
  const overview = update().then(() => {
    window.performance?.mark?.(planStatus === "ready" ? "plans-ready" : "plans-failed");
  });
  await Promise.all([theme, overview]);
  requestAnimationFrame(() => {
    if (planStatus === "ready") window.performance?.mark?.("workspace-ready");
  });
}
window.addEventListener("pywebviewready", connect, {once: true});
if (window.pywebview?.api) connect();
else {
  render();
  if (location.protocol === "file:" && !window.chrome?.webview) {
    el("message").textContent = "请启动桌面应用以读取 Windows 电源计划。";
  }
}
