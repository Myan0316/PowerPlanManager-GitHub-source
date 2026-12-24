// The renderer presents native evidence; it never admits a rule runtime.
const localRuleSession = (() => {
  const titles = new Map([
    ["select", "核对并选择待用配置"],
    ["enable", "启用本次会话"],
    ["stop_keep", "停止并保留当前计划"],
    ["stop_restore", "恢复本轮计划并停止"],
  ]);
  const reasons = new Map([
    ["explicit_owner_preparation_required", "使用多规则前，先在 Windows 本机确认并建立或核对恢复记录。准备不会启用规则，也不会切换计划。"],
    ["owner_preparation_blocked", "本机恢复记录或运行条件无法核对，未启用多规则。"],
    ["owner_preparation_cancelled", "已取消准备，未启用规则或切换计划。"],
    ["owner_preparation_enrollment_unconfirmed", "本机恢复记录写入未确认。不会自动重试、启用规则或切换计划。"],
    ["owned_write_history_unconfirmed", "无法确认本机恢复记录，未启用多规则。"],
    ["runtime_not_admitted", "当前版本暂不可启用本机多规则。待用配置和顺序预演仍可使用，旧单规则不受影响。"],
    ["runtime_admission_unverified", "暂无法核对本机运行条件，不能启用。"],
    ["runtime_admission_lost", "本机会话已失去写入条件，不能恢复或再次启用。"],
    ["runtime_worker_unavailable", "未能启动多规则监测，当前不能恢复或再次启用。"],
    ["runtime_tick_unconfirmed", "未能确认运行结果，不能恢复或再次启用。"],
    ["review_stale", "这次核对已失效，请重新选择操作。"],
    ["review_expired", "这次核对已过期，请重新选择操作。"],
    ["selection_review_stale", "待用配置或本机状态已变化，请重新选择。"],
    ["enable_review_stale", "确认期间本机状态已变化，未确认启用。"],
    ["stop_review_stale", "会话状态已变化，请重新核对停止。"],
    ["restore_stop_review_stale", "计划或运行状态已变化，未确认恢复。"],
    ["visible_local_window_required", "必须在可见的本机窗口操作。"],
    ["local_rule_session_busy", "多规则会话正在处理，请稍后核对状态。"],
    ["controller_busy", "多规则会话正在处理，请稍后核对状态。"],
    ["invalid_snapshot", "无法核对待用配置，请先另存并查看待用快照。"],
    ["path_observation_unavailable", "无法核对完整路径、运行程序或相关权限；没有启用或切换计划。"],
    ["snapshot_unavailable", "程序身份或条件证据暂不可用，本次不切换或恢复。"],
    ["empty_book", "没有可选择的待用规则，请先另存待用配置。"],
    ["legacy_round_engaged", "旧单规则一轮未结束，请先用原来的方式处理。"],
    ["legacy_operation_pending", "旧单规则正在处理，请等待完成后再核对。"],
    ["no_enabled_round_to_restore", "没有可以恢复的运行轮次；若要停止，可以保留当前计划。"],
    ["no_round_to_restore", "没有可以恢复的运行轮次；若要停止，可以保留当前计划。"],
    ["manual_override", "本轮计划已由用户接管，不会强制恢复或覆盖。"],
    ["external_override", "本轮计划由其他操作改变，不会强制恢复或覆盖。"],
    ["prewrite_active_changed", "活动计划发生变化，未确认恢复。"],
    ["restore_missing", "本轮恢复目标不可用，不能恢复。"],
    ["restore_evidence_unavailable", "无法核对本轮恢复证据，已暂停。"],
    ["write_unconfirmed", "上次写入结果待核对，不能继续恢复或启用。"],
    ["guard_rejected", "本机运行条件未通过，未确认此操作。"],
  ]);
  const phases = new Set(["unavailable", "legacy", "selected_disabled", "enabled_session", "paused",
    "frozen", "stopped", "stopped_recovery_required", "selecting"]);
  const managed = new Set(["selected_disabled", "enabled_session", "paused", "frozen"]);
  const goodRunning = new Set(["enabled_session", "applied", "idle", "keep", "cooldown", "released"]);
  // The native adapter can retain a stale review refusal in its latest
  // status. These reasons only authorize a fresh read-only review, never
  // another confirmation of the old token.
  const selectReviewAgain = new Set(["selection_review_stale", "review_stale", "review_expired", "path_observation_unavailable"]);
  const enableReviewAgain = new Set(["enable_review_stale", "review_stale", "review_expired", "path_observation_unavailable"]);
  const refusals = new Set(["blocked", "busy", "frozen", "paused", "held", "unchanged"]);
  const tokenValid = token => typeof token === "string" && /^[0-9a-f]{32}$/.test(token);
  const baseView = view => !!view && phases.has(view.phase) &&
    typeof view.status === "string" && typeof view.reason === "string";
  const fallback = "未能核对本机会话状态。请重新核对，不会自动继续。";
  let nativeJob, activePane, reviewOrder = 0, writesHeld = false;

  function latch(view) {
    if (!baseView(view)) return;
    if (["paused", "frozen", "stopped_recovery_required"].includes(view.phase) ||
        ["paused", "frozen"].includes(view.status) ||
        ["runtime_admission_lost", "runtime_tick_unconfirmed", "runtime_worker_unavailable",
          "write_unconfirmed", "write_outcome_unknown", "write_response_unknown",
          "write_readback_unconfirmed", "guard_failed_after_write"].includes(view.reason)) writesHeld = true;
  }

  function stateText(view, actionable) {
    if (!baseView(view)) return fallback;
    if (view.phase === "unavailable") return reasons.get(view.reason) || "暂不可启用本机多规则。";
    if (view.status === "busy") return reasons.get(view.reason) || "本机会话正在处理，暂不能核对。";
    if (view.phase === "stopped_recovery_required") return "会话已停止，但电源写入或恢复记录仍需核对。不会重启旧单规则。";
    if (view.phase === "stopped") return "本次会话已停止。不会自动重启旧单规则。";
    if (writesHeld || view.status === "paused" || view.status === "frozen") {
      return (reasons.get(view.reason) || "本机会话写入待核对，不能继续恢复或启用。") +
        (view.keep_current_available === true && managed.has(view.phase) && actionable ? "可停止并保留当前计划。" : "");
    }
    if (view.status === "blocked") return reasons.get(view.reason) || fallback;
    if (view.phase === "legacy") return "尚未选择待用配置。确认选择后将停止旧单规则监测，但不会启用多规则或切换计划。";
    if (view.phase === "selected_disabled") return "已选择待用配置，尚未启用。启用需要另一次本机确认。";
    if (view.phase === "enabled_session") {
      const detail = view.status === "held" ? reasons.get(view.reason) || "本轮不再自动恢复。" : "";
      return "本次运行内多规则已启用。后续检查可能按规则切换计划，重启后不自动启用。" + detail;
    }
    return fallback;
  }

  function knownOutcome(action, view) {
    if (!baseView(view)) return false;
    if (refusals.has(view.status)) return true;
    if (view.status === "cancelled") return view.reason === "no_power_change";
    if (action === "select") return view.status === "selected_disabled" && view.phase === "selected_disabled" &&
      view.reason === "separate_enable_required";
    if (action === "enable") return view.status === "enabled_session" && view.phase === "enabled_session" &&
      view.reason === "no_write_until_tick";
    if (action === "stop_keep") return (view.status === "stopped" && view.phase === "stopped" &&
      view.reason === "kept_without_plan_change") ||
      (view.status === "stopped_recovery_required" && view.phase === "stopped_recovery_required");
    return action === "stop_restore" && view.status === "stopped" && view.phase === "stopped" &&
      ["restored_and_stopped", "already_restored"].includes(view.reason);
  }

  function outcomeText(action, view) {
    if (view.status === "cancelled" && view.reason === "no_power_change") return "本次本机操作已取消，未执行此次切换。";
    if (action === "select" && view.status === "selected_disabled" && view.phase === "selected_disabled")
      return "已选择待用配置，未启用、未切换电源计划。";
    if (action === "enable" && view.status === "enabled_session" && view.phase === "enabled_session")
      return "已启用本次会话。本次确认没有切换计划；后续检查可能按规则切换。";
    const stop = action === "stop_keep" || action === "stop_restore";
    if (stop && view.status === "stopped_recovery_required" && view.phase === "stopped_recovery_required")
      return "已停止监测，原有写入或恢复记录仍需核对。本次未清除恢复记录。";
    if (stop && view.status === "stopped" && view.phase === "stopped") {
      if (action === "stop_keep" && view.reason === "kept_without_plan_change") return "已停止并保留当前计划。";
      if (action === "stop_restore" && view.reason === "restored_and_stopped") return "已核对、恢复本轮计划并停止会话。";
      if (action === "stop_restore" && view.reason === "already_restored") return "当前已是本轮恢复计划，未再次切换，已停止会话。";
    }
    return reasons.get(view.reason) || "未确认此次操作完成。请按最新状态核对。";
  }

  function append(library, bridge) {
    if (typeof bridge.local_rule_session_status !== "function") return null;
    const actionable = ["review_local_rule_session", "confirm_local_rule_session", "cancel_local_rule_session"]
      .every(name => typeof bridge[name] === "function");
    const details = element("details", "", "rule-local-session");
    details.id = "local-rule-session";
    const heading = element("summary", "本机多规则会话");
    const status = element("p", "");
    status.setAttribute("role", "status");
    const notice = element("p", "", "muted");
    notice.setAttribute("role", "status");
    const buttons = element("div", "", "rule-sequence-tools");
    const review = element("section");
    review.setAttribute("aria-label", "本机操作核对");
    const control = (text, action) => {
      const button = element("button", text);
      button.type = "button";
      button.onclick = event => { if (event.isTrusted && !button.disabled) void action(); };
      return button;
    };
    const refresh = control("核对会话状态", () => inspect());
    details.append(heading, status, notice, refresh, buttons, review);
    library.append(details);
    let dead = false, busy = false, epoch = 0, snapshot, pendingReview;
    const pane = {visible, inspect};
    function visible() {
      return !dead && details.isConnected && details.open && library.open &&
        !!details.closest("dialog[open]") && !document.hidden && window.desktopVisible !== false;
    }
    const current = stamp => stamp === epoch && visible();

    function allowed(action) {
      if (!actionable || !baseView(snapshot) || !visible() || busy || nativeJob || pendingReview) return false;
      const {phase, status: state} = snapshot;
      if (phase === "unavailable" || state === "busy") return false;
      if (action === "select") return !writesHeld && phase === "legacy" &&
        ((state === "ready" && snapshot.reason === "explicit_local_choice_required") ||
          (state === "blocked" && selectReviewAgain.has(snapshot.reason)));
      if (action === "enable") return !writesHeld && phase === "selected_disabled" &&
        snapshot.activation_available === true && (["ready", "selected_disabled"].includes(state) ||
          (state === "blocked" && enableReviewAgain.has(snapshot.reason)));
      if (action === "stop_keep") return managed.has(phase) && snapshot.keep_current_available === true;
      return !writesHeld && phase === "enabled_session" && goodRunning.has(state) &&
        snapshot.keep_current_available === true;
    }

    function render() {
      refresh.disabled = busy || !!nativeJob || !!pendingReview;
      if (busy || nativeJob || pendingReview) {
        for (const button of buttons.children) button.disabled = true;
        return;
      }
      if (snapshot?.phase === "unavailable" && snapshot.preparation_available === true &&
          typeof bridge.prepare_local_rule_session === "function" && !writesHeld) {
        buttons.replaceChildren(control("准备本机多规则", prepareOwner));
        return;
      }
      buttons.replaceChildren(...[...titles].filter(([action]) => allowed(action)).map(([action, title]) =>
        control(title, () => beginReview(action))));
    }

    function retire(owned) {
      if (!owned || !actionable || !tokenValid(owned.review_id) || owned.order !== reviewOrder || nativeJob) return;
      // Local disposal only: no confirmation, no action replay, no plan write.
      try { void Promise.resolve(bridge.cancel_local_rule_session(owned.review_id)).catch(() => {}); }
      catch { /* The token is still discarded locally. */ }
    }

    function deactivate() {
      ++epoch;
      busy = false;
      if (activePane === pane) activePane = undefined;
      const owned = pendingReview;
      pendingReview = snapshot = undefined;
      buttons.replaceChildren();
      review.replaceChildren();
      status.textContent = notice.textContent = "";
      retire(owned);
    }

    function observe(next) {
      latch(next);
      snapshot = baseView(next) ? next : undefined;
      status.textContent = stateText(snapshot, actionable);
    }

    async function inspect(preserveNotice = false) {
      if (!visible() || pendingReview) return;
      activePane = pane;
      const stamp = ++epoch;
      if (!preserveNotice) notice.textContent = "";
      busy = true;
      snapshot = undefined;
      status.textContent = "正在核对本机会话状态…";
      buttons.replaceChildren();
      render();
      try { const next = await bridge.local_rule_session_status(); if (current(stamp)) observe(next); }
      catch { if (current(stamp)) observe(null); }
      finally {
        if (current(stamp)) {
          busy = false;
          render();
        }
      }
    }

    async function prepareOwner() {
      if (!visible() || busy || nativeJob || writesHeld || snapshot?.preparation_available !== true) return;
      const job = nativeJob = {}, stamp = ++epoch;
      busy = true;
      notice.textContent = "请在 Windows 本机确认。准备不会启用规则或切换计划。";
      render();
      let view;
      try { view = await bridge.prepare_local_rule_session(); }
      catch { /* Do not retry a request with an uncertain outcome. */ }
      if (nativeJob !== job) return;
      nativeJob = undefined;
      if (!baseView(view) || view.status === "enrollment_unconfirmed") writesHeld = true;
      if (current(stamp)) {
        busy = false;
        notice.textContent = view?.phase === "legacy" ?
          "本机恢复记录已准备；还未选择、启用或切换计划。" :
          reasons.get(view?.reason) || "未收到可核对的结果，没有重试。";
        await inspect(true);
      } else if (activePane?.visible()) {
        await activePane.inspect();
      }
    }

    async function beginReview(action) {
      if (!allowed(action)) return;
      const stamp = ++epoch, ownOrder = ++reviewOrder;
      busy = true;
      notice.textContent = "正在核对说明，尚未执行操作…";
      render();
      let view;
      try { view = await bridge.review_local_rule_session(action); } catch { /* Never show raw exceptions. */ }
      const wellFormed = baseView(view) && view.status === "review_ready" &&
        view.action === action && tokenValid(view.review_id) &&
        typeof view.summary === "string" && view.summary.trim() && view.summary.length <= 500;
      const owned = wellFormed ? {action, review_id:view.review_id, order:ownOrder} : null;
      if (!current(stamp) || ownOrder !== reviewOrder || nativeJob) {
        retire(owned);
        return;
      }
      busy = false;
      latch(view);
      const samePhase = snapshot?.phase === view?.phase;
      if (!owned || !samePhase || writesHeld && action !== "stop_keep") {
        retire(owned);
        notice.textContent = wellFormed ? "会话状态已改变。请核对最新状态后重新选择。" :
          reasons.get(view?.reason) || "未能准备这次本机确认，没有请求执行。";
        await inspect(true);
        return;
      }
      pendingReview = owned;
      notice.textContent = "";
      review.replaceChildren(element("strong", "核对：" + titles.get(action)),
        element("p", view.summary.trim()),
        element("p", "还未执行。继续后，只在 Windows 本机确认窗口中决定是否执行。", "muted"),
        control("继续到本机确认", () => nativeConfirm(owned)),
        control("取消本次核对", () => cancelReview(owned)));
      render();
    }

    async function cancelReview(owned) {
      if (pendingReview !== owned || !visible() || busy || nativeJob) return;
      pendingReview = undefined;
      review.replaceChildren();
      retire(owned);
      notice.textContent = "已取消本次核对，未请求执行。";
      await inspect(true);
      if (visible() && document.activeElement === document.body) {
        (buttons.querySelector("button") || refresh).focus();
      }
    }

    async function nativeConfirm(owned) {
      if (!visible() || nativeJob || busy || pendingReview !== owned || owned.order !== reviewOrder ||
          writesHeld && owned.action !== "stop_keep") return;
      pendingReview = undefined;
      const job = nativeJob = {};
      const stamp = ++epoch;
      busy = true;
      review.replaceChildren();
      notice.textContent = "请在 Windows 本机确认窗口中决定。不会自动重试。";
      render();
      let view;
      try { view = await bridge.confirm_local_rule_session(owned.review_id); }
      catch { /* A missing receipt is not evidence that nothing happened. */ }
      const valid = knownOutcome(owned.action, view);
      if (!valid) writesHeld = true;
      else latch(view);
      if (nativeJob !== job) return;
      nativeJob = undefined;
      if (current(stamp)) {
        busy = false;
        notice.textContent = valid ? outcomeText(owned.action, view) :
          "没有收到可核对的本机回执。不会重试；请按最新状态核对。";
        await inspect(true);
        if (visible() && document.activeElement === document.body) refresh.focus({preventScroll:true});
      } else if (activePane?.visible()) {
        // The old confirmation may have taken effect, but a reopened pane
        // must use a fresh status read and never adopt the old receipt.
        await activePane.inspect();
      }
    }

    const onVisibility = () => { if (!visible()) deactivate(); else void inspect(); };
    const onToggle = () => { if (visible()) { if (activePane !== pane) void inspect(); } else deactivate(); };
    details.addEventListener("toggle", onToggle);
    library.addEventListener("toggle", onToggle);
    document.addEventListener("visibilitychange", onVisibility);
    window.addEventListener("ppm-desktop-visibility", onVisibility);
    return {dispose() {
      dead = true;
      deactivate();
      details.removeEventListener("toggle", onToggle);
      library.removeEventListener("toggle", onToggle);
      document.removeEventListener("visibilitychange", onVisibility);
      window.removeEventListener("ppm-desktop-visibility", onVisibility);
    }};
  }
  return {append};
})();
