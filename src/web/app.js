const el = id => document.getElementById(id);
let plans = [];
let selected;
let busy = false;
let api;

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

function render() {
  const plan = plans.find(item => item.id === selected);
  const active = plans.find(item => item.active);
  el("active-plan").textContent = active?.name ?? "无法确认";
  el("plans").replaceChildren(...plans.map(item => {
    const button = document.createElement("button");
    button.textContent = item.name;
    button.disabled = busy;
    button.setAttribute("aria-pressed", String(item.id === selected));
    button.setAttribute("aria-label", item.name + (item.active ? "，当前启用" : "") +
      (item.id === selected ? "，正在查看" : ""));
    if (item.active) {
      const badge = document.createElement("small");
      badge.textContent = "当前启用";
      button.append(badge);
    }
    button.onclick = () => {
      selected = item.id;
      el("message").textContent = "";
      render();
      el("plans").querySelector('[aria-pressed=true]').focus();
    };
    return button;
  }));
  el("name").textContent = plan?.name ?? "等待计划列表";
  el("guid").textContent = plan?.id ?? "—";
  for (const setting of ["display", "sleep"]) {
    const values = plan?.timeouts[setting];
    el(setting + "-row").hidden = !values || (values.ac == null && values.dc == null);
    for (const source of ["ac", "dc"]) {
      el(setting + "-" + source).textContent = plan ? duration(plan.timeouts[setting][source]) : "—";
    }
  }
  el("state").textContent = plan
    ? (plan.active ? "当前启用 · 正在查看" : "未启用 · 正在查看")
    : "—";
  el("activate").textContent = plan?.active ? "当前已启用" : "启用此计划";
  el("activate").disabled = busy || !plan || plan.active;
  el("refresh").disabled = busy || !api;
  updateTools(plan);
}

async function update(activate = false) {
  if (busy || !api) return;
  busy = true;
  render();
  el("message").textContent = activate ? "正在切换…" : "正在读取…";
  try {
    plans = activate ? await api.activate(selected) : await api.list_plans();
    if (!plans.some(p => p.id === selected)) selected = plans.find(p => p.active)?.id;
    el("message").textContent = activate ? "已启用所选计划。" : "";
  } catch (error) {
    el("message").textContent = (error.message || String(error)) + " 请刷新核对后重试。";
  } finally {
    busy = false;
    render();
  }
}

el("refresh").onclick = () => update();
el("activate").onclick = () => update(true);
async function connect() {
  api = window.pywebview.api;
  el("source").textContent = "本机";
  await loadTheme();
  update();
}
window.addEventListener("pywebviewready", connect, {once: true});
if (window.pywebview?.api) {
  connect();
} else if (location.protocol === "file:") {
  const demo = [
    ["381b4222-f694-41f0-9685-ff5bb260df2e", "平衡"],
    ["8c5e7fda-e8bf-4a96-9a85-a6e23a8c635c", "高性能"],
    ["a1841308-3541-4fab-bc81-f71556f20b4a", "节能"]
  ].map(([id, name], i) => ({
    id, name, active: i === 0,
    timeouts: {
      display: {ac: [600, 1200, 300][i], dc: [300, 600, 120][i]},
      sleep: {ac: [1800, 0, 900][i], dc: [900, 1800, 300][i]}
    }
  }));
  api = {
    list_plans: () => demo,
    activate: id => demo.map(p => { p.active = p.id === id; return p; })
  };
  el("source").textContent = "模拟预览";
  update();
} else {
  render();
}
