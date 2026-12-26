// The comparison borrows the existing visible monitor lifetime and sample stream.
window.monitorComparison = (() => {
  const metrics = new Map([
    ["utilization", ["CPU 总利用率", "%", "percentage_points", "个百分点", "windows.system_times"]],
  ]);
  const order = new Map([
    ["armed_before", 0], ["capturing_before", 1], ["ready_after", 2],
    ["armed_after", 3], ["capturing_after", 4], ["completed", 5],
    ["not_comparable", 5], ["cancelled", 5],
  ]);
  const phases = new Map([
    ["armed_before", "前段已准备，等待下一份有效监控读数。"],
    ["capturing_before", "正在记录前段，请保持负载。"],
    ["ready_after", "前段已记录。确认负载相同后，再开始后段。"],
    ["armed_after", "后段已准备，等待下一份有效监控读数。"],
    ["capturing_after", "正在记录后段，请保持负载。"],
    ["completed", "已完成两段对照。"],
    ["cancelled", "已取消这次对照。"],
  ]);
  const reasons = new Map([
    ["plan_or_supply_unverified", "未能核对采样时的计划或供电。"],
    ["supply_changed", "供电方式发生变化。"],
    ["plan_changed_during_window", "同一采样段内的计划发生变化。"],
    ["clock_unverified", "无法核对采样时间。"],
    ["window_start_unverified", "无法核对采样段开始时间。"],
    ["waiting_for_fresh_sample_expired", "没有等到新的有效读数。"],
    ["monitor_sample_failed", "监控采样失败，本次对照已停止。"],
    ["observation_window_has_gap", "有效样本间隔过大。"],
    ["not_enough_fresh_observations", "有效样本不足。"],
    ["observation_limit", "超出可核对的样本数量。"],
    ["observation_marker_conflict", "读数时间和数值互相冲突。"],
    ["source_or_unit_changed", "读数来源或单位发生变化。"],
  ]);
  let nodes, frame, report, requested, pending, afterTicket, cancelTicket;
  let opened = false, serial = 0, notice = "";
  const terminal = status => order.get(status) === 5;
  const live = () => !!report && !terminal(report.status);
  const afterPhase = status => ["armed_after", "capturing_after", "completed"].includes(status);
  const safeInteger = value => Number.isSafeInteger(value) && value >= 0;
  const available = () => typeof api?.begin_monitor_comparison === "function" &&
    typeof api?.continue_monitor_comparison === "function" && typeof api?.cancel_monitor_comparison === "function";

  function init() {
    if (nodes || !el("monitor-comparison-toggle") || !available()) return;
    const names = ["toggle", "panel", "heading", "setup", "seconds", "confirm-before",
      "confirm-after", "start", "continue", "cancel", "status", "statistics"];
    nodes = Object.fromEntries(names.map(name => [name, el("monitor-comparison-" + name)]));
    nodes.toggle.hidden = false;
    el("monitor-view").classList.add("with-monitor-comparison");
    for (const name of ["seconds", "confirm-before", "confirm-after"]) nodes[name].oninput = draw;
    nodes.toggle.onclick = event => {
      if (!event.isTrusted || pending) return;
      if (opened && live()) void act("cancel", true);
      else {
        open(!opened);
        (opened ? nodes.heading : nodes.toggle).focus();
      }
    };
    nodes.start.onclick = event => { if (event.isTrusted && !nodes.start.disabled) void act("before"); };
    nodes.continue.onclick = event => { if (event.isTrusted && !nodes.continue.disabled) void act("after"); };
    nodes.cancel.onclick = event => { if (event.isTrusted && !nodes.cancel.disabled) void act("cancel"); };
  }

  function open(value) {
    opened = value;
    if (!nodes) return;
    nodes.panel.hidden = !value;
    nodes.toggle.setAttribute("aria-expanded", String(value));
    el("monitor-view").dataset.comparisonOpen = String(value);
    if (!value) {
      report = requested = afterTicket = cancelTicket = null;
      nodes["confirm-before"].checked = nodes["confirm-after"].checked = false;
      notice = "";
    }
    draw();
  }

  function duration() {
    const value = nodes.seconds.value;
    const seconds = Number(value);
    return /^\d+$/.test(value) && seconds >= 6 && seconds <= 120 ? seconds * 1000 : null;
  }
  function summary(span) {
    if (!safeInteger(span?.observations) || !safeInteger(span.missing_observations)) return null;
    return span.observations + " 个有效样本" + (span.missing_observations ? " · 未纳入 " + span.missing_observations + " 个" : "");
  }
  function statistics() {
    const before = summary(report?.before), after = summary(report?.after);
    const rows = [];
    const result = report?.result;
    const spec = metrics.get(report?.metric);
    const validPair = report?.status === "completed" && spec && result &&
      result.mean_basis === "accepted_samples_not_time_weighted" &&
      result.delta_unit === spec[2] && typeof result.same_plan === "boolean" &&
      ["ac", "battery"].includes(result.power_source) &&
      [result.before_sample_mean, result.after_sample_mean].every(value => Number.isFinite(value) && value >= 0 && value <= 100) &&
      Number.isFinite(result.delta) && Math.abs(result.delta - (result.after_sample_mean - result.before_sample_mean)) < 1e-8 &&
      report.before?.observations >= 2 && report.after?.observations >= 2 && before && after;
    if (validPair) {
      const decimals = spec[1] === "%" ? 1 : 2;
      const format = value => value.toFixed(decimals);
      const roundedDelta = Number(format(result.delta));
      rows.push(spec[0] + "：" + format(result.before_sample_mean) + " " + spec[1] +
        " → " + format(result.after_sample_mean) + " " + spec[1] +
        "（后段减前段：" + (roundedDelta > 0 ? "+" : "") + format(roundedDelta) + " " + spec[3] + "）");
      rows.push((result.power_source === "ac" ? "两段均为接通电源" : "两段均为使用电池") + " · " +
        (result.same_plan ? "两段计划相同" : "两段计划不同"));
    }
    if (before) rows.push("前段：" + before);
    if (after) rows.push("后段：" + after);
    if (before || after) rows.push("每段首批只用于准备；其他无法核对的读数也不计入均值。");
    if (report?.status === "completed") rows.push(validPair ?
      "只对有效样本取算术平均，未按时间加权；结果不能证明性能变化或原因。" : "结果无法核对，不显示差值。");
    const key = rows.join("\n");
    if (nodes.statistics.dataset.summary !== key) {
      nodes.statistics.dataset.summary = key;
      nodes.statistics.replaceChildren(...rows.map(value => element("p", value)));
    }
  }

  function draw() {
    if (!nodes) return;
    const status = report?.status;
    const active = live();
    const ready = frame?.received === true && !pending;
    nodes.toggle.disabled = !frame || !!pending;
    nodes.toggle.textContent = !opened ? "前后对照" : active ? "取消并返回读数" : "返回读数";
    nodes.setup.hidden = active;
    nodes.setup.inert = !!pending;
    nodes.start.disabled = !ready || active || !duration() || !nodes["confirm-before"].checked;
    const inBetween = status === "ready_after";
    nodes["confirm-after"].parentElement.hidden = !inBetween;
    nodes["confirm-after"].disabled = !!pending;
    nodes.continue.hidden = !inBetween;
    nodes.continue.disabled = !ready || !inBetween || cancelTicket === report?.ticket || !nodes["confirm-after"].checked;
    nodes.cancel.hidden = !active;
    nodes.cancel.disabled = !ready || !active;
    const text = notice || (status === "not_comparable" ?
      "无法比较。" + (reasons.get(report.reason) || "读数未满足对照条件。") :
      phases.get(status) || (frame?.received ? "" : "先等本次监控读到新数据。"));
    if (nodes.status.textContent !== text) nodes.status.textContent = text;
    statistics();
  }

  function matches(view, spec) {
    const expected = metrics.get(spec?.metric);
    return safeInteger(view?.ticket) && view.ticket > 0 && order.has(view.status) && !!expected &&
      view.metric === spec.metric && view.duration_ms === spec.duration && view.target === "cpu.total" &&
      view.source === expected[4] && view.unit === expected[1] &&
      view.comparison_scope === "observations_only" && view.workload_basis === "user_confirmed";
  }
  function accept(view) {
    // The native report describes evidence, but cannot supply the renderer's
    // missing second consent or turn a user's cancel into a higher phase.
    if ((afterPhase(view.status) && afterTicket !== view.ticket) ||
        (cancelTicket === view.ticket && !["cancelled", "not_comparable"].includes(view.status))) return;
    if (report && view.ticket === report.ticket &&
        (terminal(report.status) || order.get(view.status) < order.get(report.status))) return;
    const stageChanged = view.status !== report?.status;
    notice = "";
    report = view;
    if (stageChanged && view.status === "ready_after") nodes["confirm-after"].checked = false;
    if (stageChanged && terminal(view.status)) nodes["confirm-before"].checked = false;
    draw();
  }
  async function act(kind, goBack = false) {
    if (!opened || pending || !frame?.received) return;
    const original = frame, previous = report;
    const spec = kind === "before" ? {metric: "utilization", duration: duration()} : requested;
    const ticket = previous?.ticket;
    if (kind === "before" && (live() || !nodes["confirm-before"].checked || !spec.duration)) return;
    if (kind === "after" && (previous?.status !== "ready_after" ||
        !nodes["confirm-after"].checked || cancelTicket === ticket)) return;
    if (kind === "cancel" && !live()) return;
    if (kind === "cancel") {
      cancelTicket = ticket;
      afterTicket = null;
    }
    ++serial;  // Drop any sample response already in flight before this action.
    const command = {};
    const trigger = document.activeElement;
    pending = command;
    notice = "正在核对本次请求…";
    draw();
    try {
      const {generation,session,revision} = original;
      const view = kind === "before" ? await api.begin_monitor_comparison(generation,session,spec.metric,spec.duration,true,revision) :
        kind === "after" ? await api.continue_monitor_comparison(generation,session,ticket,true,revision) :
        await api.cancel_monitor_comparison(generation,session,ticket,revision);
      if (frame !== original || pending !== command) return;
      const rightTicket = kind === "before" ? view?.ticket > original.lastTicket : view?.ticket === ticket;
      if (!rightTicket || !matches(view, spec) ||
          (kind === "before" && !["armed_before", "not_comparable"].includes(view.status)) ||
          (kind === "after" && !["armed_after", "not_comparable"].includes(view.status))) {
        notice = "未能核对本次操作；未显示新的对照结果。";
        return;
      }
      if (kind === "cancel" && !["cancelled", "not_comparable"].includes(view.status)) {
        if (view.status === "completed") {
          // A terminal race means no collection remains to stop. Do not use
          // its numbers or let a following sample resurrect the result.
          report = requested = null;
          nodes["confirm-before"].checked = nodes["confirm-after"].checked = false;
          notice = "本次对照已结束，未展示结果。";
          if (goBack) open(false);
        } else notice = "未能确认取消。离开监控会丢弃本次对照。";
        return;
      }
      original.lastTicket = Math.max(original.lastTicket, view.ticket);
      requested = spec;
      if (kind === "before") afterTicket = cancelTicket = null;
      // Only the explicit local after action with its own exact reply can
      // authorize later after/completed states for this ticket.
      if (kind === "after" && view.status === "armed_after") afterTicket = view.ticket;
      accept(view);
      if (goBack && terminal(report?.status)) open(false);
    } catch {
      if (frame === original && pending === command) notice = "未能核对本次操作，请留在监控页重试或返回。";
    } finally {
      if (frame === original && pending === command) {
        pending = null;
        draw();
        if (goBack && !opened) nodes.toggle.focus();
        else if (opened && [nodes.start, nodes.continue, nodes.cancel].includes(trigger) &&
                 (document.activeElement === trigger || document.activeElement === document.body) &&
                 (trigger.hidden || trigger.closest("[hidden]"))) nodes.heading.focus();
      }
    }
  }

  function lifetime(generation, session, revision) {
    init();
    if (!nodes) return;
    ++serial;
    pending = null;
    frame = scopeValid(generation, session) ? {generation,session,revision,received:false,lastTicket:0} : null;
    // Visibility and focus changes invalidate the native comparison scope.
    // Discard local state without starting another monitor sample.
    open(false);
  }
  const scopeValid = (generation, session) => safeInteger(generation) && safeInteger(session);

  function observe(generation, session, token, data, fresh) {
    if (!nodes || !frame || generation !== frame.generation || session !== frame.session) return;
    const readyChanged = fresh && !frame.received;
    if (fresh) frame.received = true;
    const view = data?.comparison;
    if (opened && token === serial && !pending && view?.ticket === report?.ticket && matches(view, requested) &&
        (fresh || ["not_comparable","cancelled"].includes(view.status))) {
      accept(view);
    } else if (readyChanged) draw();
  }

  return {lifetime, observe, sampleToken: () => pending ? null : serial};
})();
