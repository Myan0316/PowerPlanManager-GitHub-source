// One settings dialog, with one independent draft for the running rule.
const preferences = (() => {
  const titles = {general: "常规", appearance: "外观", rules: "自动切换",
    permission: "权限", monitor: "监控", about: "关于"};
  const narrow = matchMedia("(max-width: 619px)");
  const body = () => el("preferences");
  const dialog = () => el("settings");
  const actions = () => el("settings-actions");
  let tab, data, running = false, dirty = false, trigger, ruleSessionPane, ruleMigrationPane;
  let rulePathDraftPane, pathDraftDirty = false;
  function markPathDraft(value) {
    if (pathDraftDirty === value) return;
    pathDraftDirty = value;
    parameters.setRuleDirty(dirty || pathDraftDirty);
  }
  function disposeRuleViews() {
    markPathDraft(false);
    rulePathDraftPane?.dispose();
    rulePathDraftPane = undefined;
    ruleSessionPane?.dispose();
    ruleSessionPane = undefined;
    ruleMigrationPane?.dispose();
    ruleMigrationPane = undefined;
  }

  function note(text = "") {
    el("settings-note").textContent = text;
  }

  function renderRuleRecovery(output, view) {
    output.append(element("h4", "启动写入保护记录（只读）"),
      element("p", "查看记录不会解除启动写入保护，也不会恢复、启用规则或切换计划。"));
    const unavailable = "无法核对启动写入保护记录。";
    const register = (text, value) => {
      const row = element("p", text);
      row.append(element("code", value));
      output.append(row);
    };
    const guid = value => typeof value === "string" &&
      /^[0-9a-f]{8}-(?:[0-9a-f]{4}-){3}[0-9a-f]{12}$/.test(value);
    const failures = new Map([
      ["invalid_provenance", "历史来源标记无效，不能据此核对历史。"],
      ["invalid_journal", "历史记录无效，不能据此核对历史。"],
      ["missing_journal", "发现历史来源标记，但缺少对应的记录。"],
      ["history_changed", "读取时记录已变化，请重新查看。"],
    ]);
    if (view?.read_only !== true || view.acknowledgement_available !== false ||
        view.activation_available !== false) {
      output.append(element("p", unavailable));
      return;
    }
    const history = view.history;
    const showHistory = view.status === "unverified_history" && view.historical_outcome === "unverified" &&
      ["pending", "confirmed", "reconciled"].includes(history?.state) &&
      [history.expected_plan_id, history.target_plan_id, history.recorded_observed_plan_id]
        .every(id => id === null || guid(id));
    if (view.status !== "no_history" && !showHistory) {
      output.append(element("p", failures.get(view.status) ?? unavailable));
      return;
    }
    const current = view.current_plan;
    if (guid(current?.id) && typeof current.name === "string" && current.name.trim()) {
      output.append(element("p", "当前 Windows 电源计划：" + current.name));
      register("当前计划 GUID：", current.id);
    } else {
      output.append(element("p", "无法核对当前 Windows 电源计划。"));
    }
    if (!showHistory) {
      output.append(element("p", "未找到历史记录；即使没有记录，也不能据此解除已触发的启动写入保护。"));
      return;
    }
    output.append(element("p", "历史结果未核实。当前计划相符不代表此前写入成功。"));
    register("历史预期原计划 GUID：", history.expected_plan_id ?? "未记录");
    register("历史目标计划 GUID：", history.target_plan_id ?? "未记录");
    register("记录中的读回 GUID（未核实）：", history.recorded_observed_plan_id ?? "未记录");
    const comparisons = new Map([
      ["matches_expected", "仅比较当前 GUID：与历史预期原计划相同。"],
      ["matches_target", "仅比较当前 GUID：与历史目标计划相同。"],
      ["differs", "仅比较当前 GUID：与历史预期和目标计划均不同。"],
      ["no_attempt", "没有历史预期或目标计划可供比较。"],
    ]);
    output.append(element("p", guid(current?.id) ? comparisons.get(view.comparison) ?? "无法比较当前与历史 GUID。"
      : "无法比较当前与历史 GUID。"));
  }

  function button(label, click, cls = "") {
    const b = element("button", label, cls);
    b.type = "button";
    b.onclick = click;
    return b;
  }

  function appendRuleRecovery(parent) {
    if (typeof api.review_rule_recovery_locally !== "function") return;
    const recovery = element("section");
    recovery.setAttribute("aria-label", "启动写入保护记录");
    recovery.setAttribute("aria-live", "polite");
    parent.append(button("查看启动写入保护记录", () => work(async () => {
      recovery.replaceChildren();
      let view;
      try {
        view = await api.review_rule_recovery_locally();
      } catch {
        // No native exception text and no fallback to any writer or old snapshot.
      }
      renderRuleRecovery(recovery, view);
    })), recovery);
  }

  function mark(changed) {
    if (dirty === changed) return;
    dirty = changed;
    parameters.setRuleDirty(dirty || pathDraftDirty);
  }

  async function work(action) {
    if (running) return;
    running = true;
    dialog().setAttribute("aria-busy", "true");
    el("settings-close").disabled = true;
    el("settings-back").disabled = true;
    for (const node of [body(), actions(), el("settings-nav")]) node.inert = true;
    note("正在处理…");
    const focus = document.activeElement;
    try {
      const result = await action();
      note(result || "");
    } catch (error) {
      note(error.message || String(error));
      await window.workspace.sync();
    } finally {
      dialog().removeAttribute("aria-busy");
      for (const node of [body(), actions(), el("settings-nav")]) node.inert = false;
      el("settings-close").disabled = el("settings-back").disabled = false;
      running = false;
      if (dialog().open && focus?.isConnected && focus.getClientRects().length && !focus.disabled) {
        focus.focus({preventScroll: true});
      }
      window.workspace.afterAction();
    }
  }

  function mayLeave() {
    if (running || pendingAppearance || working) return false;
    if ((dirty || pathDraftDirty) && !confirm("规则草稿尚未保存，放弃这次修改？")) return false;
    mark(false);
    return true;
  }

  function close() {
    if (!mayLeave()) return;
    disposeRuleViews();
    invalidateGeneralRegistration = undefined;
    dialog().close();
    body().replaceChildren();
    actions().replaceChildren();
    tab = "";
    if (trigger?.isConnected && trigger.getClientRects().length) trigger.focus({preventScroll: true});
    syncMonitor();
  }

  function row(label, control, hint = "") {
    const group = element("div", "", "preference");
    const title = element("strong", label);
    control.setAttribute("aria-label", label);
    group.append(title, control);
    if (hint) group.append(element("p", hint, "preference-note"));
    body().append(group);
    return group;
  }

  function toggle(checked) {
    const input = element("input", "", "toggle");
    input.type = "checkbox";
    input.setAttribute("role", "switch");
    input.checked = checked;
    return input;
  }

  function select(entries, chosen) {
    const input = element("select", "", "short-value");
    input.append(...entries.map(([key, label]) => option(key, label)));
    input.value = chosen;
    return input;
  }

  function saveField(input, field, after) {
    input.onchange = () => work(async () => {
      const prop = input.type === "checkbox" ? "checked" : "value";
      try {
        data.settings = await api.save_preference(field, input[prop]);
        await after?.();
        await window.workspace.sync();
        return "已保存。";
      } finally {
        input[prop] = data.settings[field];
      }
    });
  }

  let loginVisibilityEpoch = 0, loginEvidenceEpoch = null, invalidateGeneralRegistration;
  const loginReadExpired = "窗口状态已变化，本次登记结果未核实，请刷新。";
  const unknownLogin = () => ({state:"unknown", message:loginReadExpired});
  const loginVisible = () => window.desktopVisible !== false && !document.hidden && document.hasFocus();
  const currentLoginVisibility = epoch => epoch === loginVisibilityEpoch && loginVisible();
  const invalidateLoginVisibility = () => {
    loginVisibilityEpoch++;
    loginEvidenceEpoch = null;
    invalidateGeneralRegistration?.();
  };

  function scopeLoginInPreferences(payload, epoch) {
    // Only the registry observation carries a scoped review token. A late
    // bulk settings reply can still render its unrelated preference fields.
    loginEvidenceEpoch = payload && currentLoginVisibility(epoch) ? epoch : null;
    return payload && loginEvidenceEpoch === null ? {...payload, login:unknownLogin()} : payload;
  }
  document.addEventListener("visibilitychange", invalidateLoginVisibility);
  for (const event of ["ppm-desktop-visibility", "blur", "focus"]) {
    window.addEventListener(event, invalidateLoginVisibility);
  }

  function general() {
    const {settings, tray, issue} = data;
    let login = currentLoginVisibility(loginEvidenceEpoch) ? data.login : unknownLogin();
    data.login = login;
    if (issue) {
      body().append(element("p", issue, "notice"), button("备份原文件并重置", () => {
        if (!confirm("备份后重置常规设置、权限偏好和自动切换规则？外观和电源计划将保留。")) return;
        work(async () => {
          const epoch = loginVisibilityEpoch;
          data = scopeLoginInPreferences(await api.reset_preferences(), epoch);
          el("auto-message").textContent = "";
          body().replaceChildren();
          general();
          return "已重置，原文件保存在 settings.json.bak。";
        });
      }));
    }
    const startup = toggle(false);
    const status = row("登记为 Windows 登录启动", startup);
    const registration = element("p", "", "preference-note");
    registration.id = "login-registration-evidence";
    const description = element("p", "", "preference-note");
    status.append(registration, description);
    const stateLabels = new Map([
      ["on", "已登记当前副本"], ["off", "未登记本程序"], ["moved", "已登记其他副本"],
      ["foreign", "存在不匹配的同名条目，未改动"], ["blocked", "系统拒绝读取"],
      ["unknown", "无法核实"], ["unavailable", "当前副本不支持登记"],
    ]);
    const controls = element("div", "", "actions app-actions");
    const sameGeneralView = () => startup.isConnected && dialog().open && tab === "general";
    const present = () => sameGeneralView() && loginVisible();
    const current = epoch => sameGeneralView() && currentLoginVisibility(epoch);
    const repair = button("修复登记路径", () => {
      if (present() && login?.state === "moved" && typeof login.oldPath === "string" &&
          typeof login.newPath === "string" &&
          confirm("更新登录启动路径？\n\n原路径　" + login.oldPath + "\n新路径　" + login.newPath)) change("repair");
    });
    const refresh = button("刷新登录登记", () => {
      if (!present()) return;
      const epoch = loginVisibilityEpoch;
      work(async () => {
        if (!await resample(epoch)) return sameGeneralView() ? loginReadExpired : "";
        return ["on", "off", "moved", "foreign"].includes(login?.state)
          ? "已重新核对登记；Windows 开关请在系统设置中查看。"
          : "仍未能核实登录登记。Windows 开关请在系统设置中查看。";
      });
    });
    const openSystem = button("在 Windows 中核对", event => {
      if (event?.isTrusted !== true || !present() ||
          typeof api.open_windows_startup_apps_locally !== "function") return;
      const epoch = loginVisibilityEpoch;
      work(async () => {
        if (!current(epoch)) return "";
        let outcome;
        try {
          outcome = await api.open_windows_startup_apps_locally();
        } catch {
          // No shell fallback, arbitrary URL, or automatic retry.
        }
        if (!current(epoch)) return "";
        return outcome?.status === "requested"
          ? "已请求打开 Windows 设置。请查看「应用 → 启动」，未更改任何开关。"
          : "未能确认已打开。请手动进入 Windows 设置 → 应用 → 启动核对。";
      });
    });
    openSystem.hidden = typeof api.open_windows_startup_apps_locally !== "function";
    controls.append(refresh, openSystem, repair);
    body().append(controls, element("p",
      "登记不等于 Windows 已允许启动。请在 Windows 设置 → 应用 → 启动中查找电源计划管理器（PowerPlanManager），核对实际开关。",
      "muted"));

    const hide = toggle(settings.StartInTray);
    row("登录后收入托盘", hide, "仅登录启动时生效。手动打开会显示已有窗口。");
    saveField(hide, "StartInTray");

    function paintLogin() {
      const state = login?.state;
      const registered = state === "on", moved = state === "moved";
      const editable = !issue && typeof login?.token === "string" && login.token.length > 0;
      startup.checked = registered || moved;
      startup.disabled = !editable || !["on", "off", "moved"].includes(state);
      repair.hidden = !moved;
      repair.disabled = !editable || typeof login?.oldPath !== "string" || typeof login?.newPath !== "string";
      registration.textContent = "登记状态：" + (stateLabels.get(state) ?? stateLabels.get("unknown")) + "。";
      description.textContent = typeof login?.message === "string" ? login.message : "";
      hide.disabled = !!issue || !registered || !tray;
    }
    function adoptLogin(next, epoch = loginVisibilityEpoch) {
      if (!sameGeneralView()) return;
      loginEvidenceEpoch = currentLoginVisibility(epoch) ? epoch : null;
      data.login = login = stateLabels.has(next?.state)
        ? next : {state:"unknown", message:"未获得可核对的登记结果。"};
      paintLogin();
    }
    function expireLoginReceipt() {
      adoptLogin(unknownLogin(), null);
      return sameGeneralView() ? loginReadExpired : "";
    }
    async function resample(epoch) {
      if (!current(epoch)) { expireLoginReceipt(); return false; }
      let next;
      try {
        next = typeof api.read_login_registration_locally === "function"
          ? await api.read_login_registration_locally() : (await api.preferences())?.login;
      } catch {
        // A read error contains no trustworthy registration evidence.
      }
      if (!current(epoch)) { expireLoginReceipt(); return false; }
      adoptLogin(next, epoch);
      return true;
    }
    function change(action) {
      if (!present() || startup.disabled) return;
      const epoch = loginVisibilityEpoch;
      work(async () => {
        if (!current(epoch)) return expireLoginReceipt();
        try {
          const next = await api.change_login(action, login.token);
          if (!current(epoch)) return expireLoginReceipt();
          if (stateLabels.has(next?.state)) adoptLogin(next, epoch);
          else if (!await resample(epoch)) return sameGeneralView() ? loginReadExpired : "";
          if (login?.state !== (action === "disable" ? "off" : "on")) {
            return "未核实登记变更，请刷新登录登记后查看。";
          }
          return action === "disable" ? "已移除本程序的登录启动登记。" : "已核对登录启动登记。";
        } catch (error) {
          if (!await resample(epoch)) return sameGeneralView() ? loginReadExpired : "";
          throw error;
        }
      });
    }
    startup.onchange = () => {
      const enable = startup.checked;
      paintLogin();
      change(enable ? "enable" : "disable");
    };
    invalidateGeneralRegistration = () => adoptLogin(unknownLogin(), null);
    paintLogin();
    const close = select([["exit", "退出程序"], ["tray", "收入托盘"]], settings.CloseAction);
    close.disabled = !!issue;
    close.options[1].disabled = !tray;
    row("关闭窗口时", close, tray ? "收入托盘后，已开启的自动切换会继续运行。" : "托盘不可用，窗口将保持可见。");
    saveField(close, "CloseAction");
  }

  async function permission() {
    let grant = {};
    try {
      grant = await api.authorization_status() || {};
    } catch {
      // A failed status read should not hide guidance or unrelated preferences.
    }
    parameterEditor.showGrant(grant);
    body().replaceChildren();
    const current = grant.expires ? "参数写入已授权，" + new Date(grant.expires * 1000).toLocaleTimeString() + " 到期" :
      grant.elevated === true ? "主程序已是管理员进程" :
      grant.elevated === false ? "主程序未以管理员权限运行" : "无法核对主程序的管理员权限";
    body().append(element("p", current));
    if (grant.expires) body().append(button("结束授权", () => work(async () => {
      await api.end_authorization();
      await permission();
      return "已结束授权，未提交的草稿已保留。";
    })));
    if (grant.available) {
      const policy = select([["onSave", "保存时按需申请"], ["onEntry", "主动进入专业模式时"]], grant.policy);
      row("申请参数写入权限", policy, "连续授权最长 5 分钟，回到普通模式、隐藏窗口或锁屏后立即结束。");
      saveField(policy, "ProAuthorization", permission);
    } else body().append(element("h4", "保存时按需申请"));
    body().append(element("p", "浏览和编辑无需授权。确认保存后，Windows 可能请求一次授权。本批只处理一个计划。"),
      element("p", "便携版不支持以管理员权限自动启动。后台规则不会借用参数写入授权。", "muted"));
    const manual = element("details");
    manual.append(element("summary", "如何手动以管理员身份运行"),
      element("p", "日常使用不需要这样启动。如果确需手动启动，先处理未保存的草稿并退出本程序，再在文件资源管理器中右键点击已完整解压的 PowerPlanManager.exe，选择「以管理员身份运行」。"),
      element("p", "由 Windows 决定是否授权。若要求另一账户的凭据，建议取消，不要更改账户或系统权限。本页不会启动或提升进程。", "muted"));
    body().append(manual, element("h4", "本机外部只读查询"));
    const external = toggle(data.settings.ExternalReadOnly === true);
    external.disabled = !!data.issue;
    row("允许本机工具只读查询", external,
      "默认关闭。开启后，本机查询命令可读取活动计划标识、部分电源参数和基础监控数据，不可改计划。调用工具可能将这些数据发送给其使用的模型。");
    const sample = element("pre", "", "shared-query-preview");
    sample.hidden = true;
    const preview = button("预览可共享数据", () => work(async () => {
      const responses = [];
      for (const name of ["get_capabilities", "get_power_state", "get_sensor_snapshot", "list_power_settings", "review_plan"]) {
        const value = await api.read_agent_preview(name);
        if (!value?.result) {
          sample.hidden = true;
          sample.textContent = "";
          return "查询不可用。请核对外部只读权限。";
        }
        responses.push(value);
      }
      sample.textContent = JSON.stringify(responses, null, 2);
      sample.hidden = false;
      return "以上为本次可共享数据；缺少有效值的指标不补填。";
    }));
    const syncPreview = () => {
      preview.disabled = !!data.issue || data.settings.ExternalReadOnly !== true;
      if (preview.disabled) {
        sample.textContent = "";
        sample.hidden = true;
      }
    };
    body().append(preview, sample);
    syncPreview();
    saveField(external, "ExternalReadOnly", syncPreview);
    const change = external.onchange;
    external.onchange = () => {
      if (external.checked && !confirm("允许本机工具读取活动计划标识、部分电源参数和基础监控数据？")) {
        external.checked = false;
        return;
      }
      change();
    };
  }

  function monitorInfo() {
    body().append(element("h4", "实时监控"),
      element("p", "桌面应用启动后约每 2 秒采样一次。切换页面、最小化或收入托盘后仍会采样，退出应用后停止。"),
      element("p", "可读取 Windows 提供的供电、电池、CPU、GPU 和热区数据。部分显卡读数取决于本机驱动和访问权限。"),
      element("p", "最近 2 分钟的 CPU 利用率趋势只保留在内存中。应用不会安装监控驱动。", "muted"));
  }

  function timingDetails() {
    const details = element("details", "", "timings");
    details.append(element("summary", "本次运行的阶段耗时"));
    const ms = n => n.toFixed(1) + " ms";
    function group(name, pairs) {
      const list = element("dl");
      for (const [label, value] of pairs) {
        if (value != null) list.append(element("dt", label), element("dd", value));
      }
      if (list.children.length) details.append(element("h4", name), list);
    }
    const startup = data.startup || {};
    const time = value => Number.isFinite(value) ? ms(value) : null;
    const milestone = name => time(window.performance?.getEntriesByName?.(name)?.[0]?.startTime);
    group("从 Python 入口起算", [
      ["启动预检完成", time(startup.preflight)], ["运行环境就绪", time(startup.runtime)],
      ["桌面模块加载完成", time(startup.imports)], ["窗口显示", time(startup.shown)], ["网页加载完成", time(startup.loaded)]
    ]);
    group("从页面导航起算", [
      ["首次内容绘制", milestone("first-contentful-paint")], ["桌面连接", milestone("bridge-ready")],
      ["主题就绪", milestone("theme-ready")], ["计划就绪", milestone("plans-ready")],
      ["计划读取失败", milestone("plans-failed")], ["工作区可操作", milestone("workspace-ready")]
    ]);
    const describe = item => item && item.source + " · " + ms(item.ms) +
      (item.commands != null ? " · " + item.commands + " 次命令，" + item.fullSnapshots + " 次完整读取" : "");
    group("参数页可编辑", [
      ["首次加载", describe(sessionTimings.firstPage)], ["最近一次", describe(sessionTimings.latestPage)]
    ]);
    const batch = data.lastBatch;
    const m = batch?.metrics;
    if (m) {
      group("最近保存 · " + batch.items + " 项 · " + batch.status, [
        ["界面提交至重绘", sessionTimings.batch?.id === batch.requestId ? time(sessionTimings.batch.ms) : null],
        ["桌面端总计", time(m.totalMs)], ["扣除授权等待", time(m.programMs)],
        ["预检", time(m.stagesMs.preflight)], ["备份", time(m.stagesMs.backup)],
        ["授权与连接", time(m.authorizationMs)], ["复核", time(m.stagesMs.recheck)],
        ["写入", time(m.stagesMs.writing)], ["回退", time(m.stagesMs.rollback)],
        ["重应用", time(m.stagesMs.reapply)], ["最终核对", time(m.stagesMs.readback)],
        ["完整读取 / 分组读取", m.fullSnapshots + " / " + m.groupReads],
        ["备份 / UAC / 重应用", m.backups + " / " + m.uac + " / " + m.refreshes],
        ["已确认写入 / 还原", m.writes + " / " + m.undos], ["已统计系统命令", String(m.commands)]
      ]);
    }
    group("基础监控", [["最近一次初始化及首轮采样", time(sessionTimings.monitorStart)],
      ["最近采样", time(sessionTimings.monitorLatest)]]);
    details.append(element("p", "仅保留本次运行的记录。两个启动时间轴不可相加，均不包含双击到 Python 入口的等待。授权耗时包含用户响应和助手连接。", "muted"));
    return details;
  }

  function about() {
    body().append(element("h4", "电源计划管理器 v" + data.version),
      element("p", "PowerPlanManager · Windows x64 便携版"),
      element("p", "普通模式选场景，专业模式选计划。高级设置中按 Ctrl+F 搜索，按 Ctrl+S 先预览修改。参数草稿只在本次运行中保留。"),
      element("p", "程序数据与启动失败日志"), element("code", "%LOCALAPPDATA%\\PowerPlanManager\\startup-error.txt"),
      element("p", "完整指南见随附的《使用指南.md》或项目 docs/USER_GUIDE.md。项目地址"),
      element("code", "https://github.com/Myan0316/PowerPlanManager-GitHub-source"),
      timingDetails(),
      element("p", "使用与分发条款见随附的 LICENSE.txt。第三方许可见随附的 licenses 目录。", "muted"));
  }

  function syncSettingsIndicator() {
    const nav = el("settings-nav");
    if (!nav) return;
    let ind = nav.querySelector(".settings-nav-indicator");
    if (!ind) {
      ind = document.createElement("span");
      ind.className = "settings-nav-indicator";
      ind.setAttribute("aria-hidden", "true");
      nav.prepend(ind);
      nav.classList.add("has-indicator");
    }
    const activeBtn = nav.querySelector('button[aria-pressed="true"]');
    if (!activeBtn || !activeBtn.offsetHeight) {
      ind.classList.remove("ready");
      return;
    }
    ind.style.height = activeBtn.offsetHeight + "px";
    ind.style.transform = `translateY(${activeBtn.offsetTop}px)`;
    ind.classList.add("ready");
  }

  function navigate(next, force = false) {
    if (!force && (tab === next || !mayLeave())) return;
    disposeRuleViews();
    invalidateGeneralRegistration = undefined;
    tab = next;
    dialog().dataset.detail = String(!!tab);
    el("settings-title").textContent = narrow.matches && tab ? titles[tab] : "设置";
    for (const b of el("settings-nav").querySelectorAll("button[data-tab]")) {
      b.setAttribute("aria-pressed", String(b.dataset.tab === next));
    }
    requestAnimationFrame?.(syncSettingsIndicator);
    note();
    body().replaceChildren();
    body().scrollTop = 0;
    body().classList.remove("pref-entering");
    void body().offsetWidth;
    body().classList.add("pref-entering");
    actions().replaceChildren();
    el("preference-title").textContent = titles[tab] || "";
    if (!tab) return;
    if (tab === "general") general();
    if (tab === "appearance") appearancePanel(body());
    if (tab === "permission") work(permission);
    if (tab === "rules") rules();
    if (tab === "monitor") monitorInfo();
    if (tab === "about") about();
    if (narrow.matches) el("settings-back").focus();
  }

  async function open(initial) {
    if (!api || working || dialog().open) return;
    trigger = document.activeElement;
    parameterEditor.remember();
    dialog().showModal();
    syncMonitor();
    const requested = initial || (narrow.matches ? "" : "general");
    data = null;
    await work(async () => {
      const epoch = loginVisibilityEpoch;
      data = scopeLoginInPreferences(await api.preferences(), epoch);
    });
    if (data && dialog().open) navigate(requested, true);
  }

  function back() {
    const current = tab;
    navigate("");
    if (!tab) el("settings-nav").querySelector('[data-tab="' + current + '"]')?.focus();
  }

  function init() {
    for (const [id, label] of Object.entries(titles)) {
      const b = button(label, () => { if (data) navigate(id); });
      b.dataset.tab = id;
      el("settings-nav").append(b);
    }
    el("settings-close").onclick = close;
    el("settings-back").onclick = back;
    dialog().oncancel = e => {
      e.preventDefault();
      if (narrow.matches && tab) back();
      else close();
    };
    narrow.addEventListener("change", () => {
      if (!dialog().open || !data) return;
      if (!tab && !narrow.matches) navigate("general", true);
      else if (!narrow.matches) requestAnimationFrame(syncSettingsIndicator);
      el("settings-title").textContent = narrow.matches && tab ? titles[tab] : "设置";
    });
  }

  function rules() {
    let original = data.settings.AutoSwitch;
    let names = [...original.Processes];
    let selectedNames = new Set();
    let importedDraft;
    const root = element("div", "", "rule-form");
    const importLane = element("section");
    importLane.hidden = true;
    importLane.setAttribute("aria-label", "从备份载入的独立草稿");
    root.append(importLane);
    const enabled = toggle(original.Enabled);
    enabled.id = "rule-enabled";
    row("启用自动切换", enabled);
    const runtime = element("p", window.workspace.ruleState().summary || "规则未运行", "muted");
    runtime.id = "rule-runtime";
    root.append(runtime, element("p", "按进程名匹配，同名程序也会触发。请核对主程序和启动器的区别。", "muted"));
    const toolbar = element("div", "", "actions app-actions");
    const menu = element("div", "", "app-menu");
    menu.hidden = true;
    const slot = element("div", "", "app-source");
    const list = element("div", "", "app-list");
    const pager = element("nav", "", "pager");
    pager.setAttribute("aria-label", "应用名单分页");
    const trial = element("div", "", "muted");
    trial.setAttribute("role", "status");
    const add = button("添加应用", () => {
      menu.hidden = !menu.hidden;
      add.setAttribute("aria-expanded", String(!menu.hidden));
    });
    add.setAttribute("aria-expanded", "false");
    const importList = button("导入", () => browse("import"));
    const exportList = button("导出", () => {
      clearSource();
      const chosen = selectedNames.size ? names.filter(n => selectedNames.has(n)) : names;
      slot.append(element("p", "仅包含应用名称，不包含路径、计划或授权信息。"));
      const save = items => work(async () => {
        const count = await api.application_file("export", items);
        if (count) clearSource();
        return count ? "已导出 " + count + " 个应用名称。" : "已取消导出。";
      });
      if (selectedNames.size) slot.append(button("导出已选 " + chosen.length + " 项", () => save(chosen)));
      slot.append(button("导出全部 " + names.length + " 项", () => save(names)), button("取消", clearSource));
    });
    const trialButton = button("试匹配", () => work(async () => {
      trial.textContent = "";
      if (api.preview_auto_rule) {
        const result = await api.preview_auto_rule(current());
        if (result.simulated_enable) trial.append(element("p", "规则草稿未启用；以下只预演启用后的结果。"));
        if (result.paused) trial.append(element("p", "正在运行的规则已暂停；预演不会恢复它。"));
        const labels = {
          write_unconfirmed: "上次写入结果未确认，请先回首页刷新核对。",
          snapshot_changed: "读取时计划或本轮规则已变化，请重新预演。",
          inventory_unverified: "未能核对完整计划和当前启用项。",
          higher_priority_unverified: "无法核对应用是否匹配，不能预测切换。",
          restore_missing: "未找到恢复计划，请先选择可用的恢复目标。",
          target_missing: "未找到目标计划，请先选择可用的电源计划。",
          manual_override: "本轮已手动接管，规则不会覆盖当前选择。",
          active_round_conflicts_with_draft: "当前轮次仍由已保存的规则控制。草稿不会在本轮直接生效；保存时须先选择恢复、保留或取消。",
          no_match: "尚未发现匹配的进程，请核对应用的主程序名称。",
        };
        const power = result.states?.[0]?.condition?.power_state;
        const powerLabel = {met: "当前供电满足条件。", not_met: "当前供电不满足所选条件。",
          unverified: "无法核对当前供电。"}[power];
        if (powerLabel) trial.append(element("p", powerLabel));
        const names = result.states?.flatMap(row => row.matched_names) || [];
        if (names.length) trial.append(element("p", "命中 " + names.length + " 个应用 · " + names.join("、")));
        const planName = id => plans.find(plan => plan.id === id)?.name || "待核对";
        if (result.status === "switch") trial.append(element("p", "将切换到「" + planName(result.target) + "」。"));
        else if (result.status === "keep") trial.append(element("p", "目标已经启用，不会重复切换。"));
        else if (result.status === "cooldown") trial.append(element("p", result.reason === "conditions_not_met" ?
          "供电条件不再满足；冷却后核对并恢复。" : "匹配应用均已退出；冷却后核对并恢复。"));
        else if (result.reason !== "no_match" || power !== "not_met")
          trial.append(element("p", labels[result.reason] || "无法核对规则。"));
        if (result.restore_target) trial.append(element("p", "最终恢复到「" + planName(result.restore_target) +
          "」；冷却 " + result.cooldown_seconds + " 秒。" + (result.restore_basis === "first_winner" ? "沿用本轮开始时的策略。" : "")));
        trial.append(element("p", "本次未保存规则，也未切换计划。"));
        return;
      }
      const matches = await api.check_processes(names);
      trial.textContent = matches.length ? "命中 " + matches.length + " 个应用 · " + matches.join("、") :
        "尚未发现匹配的进程，请核对游戏或应用的主程序名称。";
    }));
    trialButton.id = "check-processes";
    toolbar.append(add, importList, exportList, trialButton);
    menu.append(button("浏览 EXE 文件", () => browse("select")),
      button("从运行中选择", runningApps), button("输入进程名", manual));
    root.append(toolbar, menu, slot, list, pager, trial);

    function clearSource() {
      menu.hidden = true;
      add.setAttribute("aria-expanded", "false");
      slot.replaceChildren();
    }

    function updateNames(next) {
      names = next;
      selectedNames = new Set([...selectedNames].filter(name => names.includes(name)));
      trial.textContent = "";
      clearSource();
      drawNames();
      describe();
    }

    function drawNames() {
      displayPages(list, pager, names, name => {
        const line = element("div", "", "process-item");
        const mark = checkbox(line, name, selectedNames.has(name));
        mark.onchange = () => {
          if (mark.checked) selectedNames.add(name);
          else selectedNames.delete(name);
          exportList.textContent = selectedNames.size ? "导出 (" + selectedNames.size + ")" : "导出";
        };
        const remove = button("移除", () => updateNames(names.filter(n => n !== name)));
        remove.setAttribute("aria-label", "移除 " + name);
        line.append(remove);
        return line;
      }, 6);
      if (!names.length) list.append(emptyState("尚未添加应用，可直接选择未运行的 EXE。"));
      exportList.textContent = selectedNames.size ? "导出 (" + selectedNames.size + ")" : "导出";
      exportList.disabled = trialButton.disabled = !names.length;
    }

    function accept(result, importing = false) {
      if (!result) return;
      const errors = result.invalid;
      if (!importing && !errors.length && !result.merge.overflow) {
        updateNames(result.merge.names);
        return "新增 " + result.added.length + " 个，重复 " + result.duplicates + " 个。";
      }
      if (!importing) {
        if (errors.length) return "第 " + errors.join("、") + " 项无效。请填写本机 EXE 文件名，不能包含路径。";
        return "第 " + result.merge.overflow + " 项超出 64 个应用上限，未截断名单。";
      }
      clearSource();
      slot.append(element("strong", "导入预览"));
      const choice = selector(slot, "导入方式", [["merge", "合并到当前名单"], ["replace", "替换当前名单"]]);
      const summary = element("p");
      const details = element("details");
      const accept = button("确认导入到草稿", () => {
        const mode = result[choice.value];
        updateNames(mode.names);
        note("名单已放入规则草稿。保存规则后才会生效。");
      });
      slot.append(summary, details, accept, button("取消导入", clearSource));
      function describeImport() {
        const mode = result[choice.value];
        summary.textContent = "新增 " + result.added.length + " 个，重复 " + result.duplicates +
          " 个，无效 " + errors.length + " 个，将移除 " + mode.removed.length + " 个。" +
          (errors.length ? " 名单第 " + errors.join("、") + " 项无效。" : "") +
          (mode.overflow ? " 第 " + mode.overflow + " 项将超出 64 个应用上限。" : "");
        details.replaceChildren(element("summary", "查看新增和将移除的名称"),
          element("p", "新增 · " + (result.added.join("、") || "无")),
          element("p", "移除 · " + (mode.removed.join("、") || "无")));
        accept.disabled = !!errors.length || !!mode.overflow;
      }
      choice.onchange = describeImport;
      describeImport();
    }

    function browse(action) {
      clearSource();
      work(async () => accept(await api.application_file(action, names), action === "import"));
    }

    function addNames(incoming) {
      return work(async () => accept(await api.preview_processes(names, incoming)));
    }

    function manual() {
      clearSource();
      const field = element("input");
      field.type = "text";
      field.id = "rule-names";
      field.placeholder = "game.exe, studio.exe";
      field.setAttribute("aria-label", "输入进程名，用逗号分隔");
      function add() {
        addNames(field.value.split(/[,，]/).map(value => value.trim()));
      }
      field.onkeydown = e => {
        if (e.key === "Enter" && !e.isComposing) { e.preventDefault(); add(); }
      };
      slot.append(field, button("添加", add), button("取消", clearSource));
      field.focus();
    }

    function runningApps() {
      clearSource();
      work(async () => {
        const result = await api.behavior();
        const incoming = new Set();
        const appList = element("div", "", "running-apps");
        const controls = element("nav", "", "pager");
        displayPages(appList, controls, result.apps, app => {
          const item = element("div");
          const ch = checkbox(item, app.name + " · " + app.title, incoming.has(app.name));
          ch.onchange = () => ch.checked ? incoming.add(app.name) : incoming.delete(app.name);
          return item;
        }, 5);
        if (!result.apps.length) slot.append(emptyState(result.appsError || "未发现可添加的桌面应用。"));
        else slot.append(appList, controls, button("添加已选应用", () => addNames([...incoming])));
        slot.append(button("取消", clearSource));
      });
    }

    const options = () => [["", "请选择计划"], ...planOptions()];
    const grid = element("div", "", "fields");
    const target = selector(grid, "应用运行时启用", options(), original.TargetPlan);
    target.id = "rule-target-plan";
    const supply = data.ruleSupplyCondition === true ? selector(grid, "供电条件",
      [["any", "不限供电"], ["ac", "仅插电时"], ["battery", "仅使用电池时"]], original.Supply || "any") : null;
    if (supply) supply.id = "rule-supply-condition";
    const restore = selector(grid, supply ? "不再满足条件后" : "全部退出后", [["previous", "恢复上一个计划"], ["plan", "切换至指定计划"]], original.Restore);
    const fallback = selector(grid, "恢复到", options(), original.RestorePlan);
    fallback.id = "rule-fallback";
    const create = button("从预设创建副本", () => !importedDraft && presetPanel(id => {
      for (const input of [target, fallback]) {
        const chosen = input === target ? id : input.value;
        input.replaceChildren(...options().map(([key, name]) => option(key, name)));
        input.value = chosen;
      }
      describe();
      note("已选择新副本。取消规则编辑仍会保留该副本。");
      target.focus();
    }));
    create.id = "rule-create";
    const advanced = element("details");
    advanced.append(element("summary", "冷却时间与检查间隔"));
    const extra = element("div", "", "fields");
    const cooldown = field(extra, "冷却时间（3～120 秒）", element("input"));
    Object.assign(cooldown, {type: "number", min: 3, max: 120, required: true, value: original.CooldownSeconds});
    const interval = selector(extra, "检查间隔（秒）", [3, 4, 5].map(n => [n, n]), original.IntervalSeconds);
    advanced.append(extra);
    const summary = element("p", "", "rule-summary");
    summary.id = "rule-preview";
    root.append(grid, create, advanced, summary);
    if (api.list_auto_rule_drafts && api.save_auto_rule_draft) {
      const library = element("details");
      let sequence, pathDraft;
      library.append(element("summary", "独立规则草稿（不会运行）"),
        element("p", "将当前编辑内容另存为本机草稿，不替换运行中的规则。优先级数字越小越优先；上移或下移会立即保存草稿顺序。"));
      const draftName = field(library, "独立草稿名称", element("input"));
      draftName.type = "text";
      draftName.maxLength = 64;
      const canSaveConditions = typeof api.save_auto_rule_draft_with_condition === "function";
      const draftTrigger = canSaveConditions ? selector(library, "独立草稿的应用条件",
        [["running", "应用在运行"], ["foreground", "应用在前台"]], "running") : null;
      const draftSupply = canSaveConditions ? selector(library, "独立草稿的供电条件",
        [...(supply ? [["inherit", "沿用上面的供电选择"]] : []),
          ["any", "不限供电"], ["ac", "仅插电时"], ["battery", "仅使用电池时"]], supply ? "inherit" : "any") : null;
      const conditionLabel = condition => {
        const mode = condition?.app_match === "foreground" ? "应用在前台" : "应用在运行";
        const power = condition?.power === "ac" ? "仅插电" : condition?.power === "battery" ? "仅电池" : "不限供电";
        return mode + " · " + power;
      };
      if (canSaveConditions) library.append(element("p",
        "这里的两项条件用于独立草稿，须同时满足。另存不启用；下方「保存规则」不会保存这里的前台条件。"));
      const drafts = element("ol");
      drafts.setAttribute("aria-label", "已保存的独立规则草稿");
      const simulation = element("section");
      simulation.setAttribute("role", "status");
      const configuration = element("section");
      configuration.setAttribute("aria-live", "polite");
      const stagedSnapshot = element("section");
      stagedSnapshot.setAttribute("aria-live", "polite");
      const runtime = element("section");
      runtime.setAttribute("aria-live", "polite");
      let backupReview;
      function applyEditorConfig(config) {
        enabled.checked = config.Enabled;
        target.value = config.TargetPlan || "";
        restore.value = config.Restore;
        fallback.value = config.RestorePlan || "";
        if (supply) supply.value = config.Supply || "any";
        cooldown.value = config.CooldownSeconds;
        interval.value = config.IntervalSeconds;
        updateNames([...config.Processes]);
      }
      function freezeMappedFields(frozen) {
        for (const control of [toolbar, list, pager, grid, extra]) control.inert = frozen;
        draftName.disabled = frozen;
      }
      function finishImportedDraft() {
        freezeMappedFields(false);
        const previous = importedDraft;
        importedDraft = undefined;
        enabled.disabled = false;
        if (supply) supply.disabled = false;
        if (draftTrigger) {
          draftTrigger.disabled = draftSupply.disabled = false;
          draftTrigger.value = previous.conditions.trigger;
          draftSupply.value = previous.conditions.supply;
        }
        importLane.replaceChildren();
        importLane.hidden = true;
        draftName.value = "";
        selectedNames = previous.selectedNames;
        applyEditorConfig(previous.config);
      }
      function pristineForImport() {
        return !importedDraft && !dirty && !pathDraftDirty && draftName.value === "" &&
          !slot.hasChildNodes() && !selectedNames.size;
      }
      function eligibleEditorDraft(result) {
        const draft = result?.draft;
        const label = result?.draft_name;
        const samePlan = (id, select) => typeof id === "string" &&
          /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(id) &&
          plans.some(p => p.id === id) && [...select.options].some(o => o.value === id);
        return result?.status === "draft_ready" && result.read_only === true && result.persisted === false &&
          result.activation_available === false && typeof result.save_id === "string" && /^[0-9a-f]{32}$/.test(result.save_id) &&
          typeof label === "string" && label.length > 0 &&
          [...label].length <= 64 && !/[\\/:\u0000-\u001f\u007f]/.test(label) && draft?.Enabled === false &&
          Array.isArray(draft.Processes) && draft.Processes.length > 0 && draft.Processes.length <= 64 &&
          new Set(draft.Processes).size === draft.Processes.length && draft.Processes.every(name =>
            typeof name === "string" && name.length <= 128 && !/[\\/:\u0000-\u001f\u007f]/.test(name) && /\.exe$/i.test(name)) &&
          samePlan(draft.TargetPlan, target) && ["previous", "plan"].includes(draft.Restore) &&
          (draft.Restore === "previous" && draft.RestorePlan === null || samePlan(draft.RestorePlan, fallback)) &&
          Number.isInteger(draft.CooldownSeconds) && draft.CooldownSeconds >= 3 && draft.CooldownSeconds <= 120 &&
          [3, 4, 5].includes(draft.IntervalSeconds) && draft.Supply === undefined;
      }
      function beginImportedDraft(result, mappedLabels = []) {
        importedDraft = {config:current(), selectedNames:new Set(selectedNames), saveId:result.save_id, mayCorrect:true,
          conditions:draftTrigger && {trigger:draftTrigger.value,supply:draftSupply.value}};
        selectedNames.clear();
        enabled.disabled = true;
        if (supply) supply.disabled = true;
        if (draftTrigger) {
          draftTrigger.value = "running";
          draftSupply.value = "any";
          draftTrigger.disabled = draftSupply.disabled = true;
        }
        draftName.value = result.draft_name;
        importLane.hidden = false;
        importLane.replaceChildren(element("p", "已载入一条未保存、停用的独立草稿，只能另存为新草稿。迁移入口不编辑触发条件，正在生效的规则未变。"),
          button("放弃已载入草稿", () => {
            finishImportedDraft();
            note("已放弃未保存的备份草稿，原规则编辑器已恢复。");
          }));
        for (const label of mappedLabels) importLane.append(element("p", label));
        if (mappedLabels.length) {
          importLane.append(element("p", "仅按所核对的映射另存这条规则；原名称和条件保留。要重选，请放弃本次草稿，再重新预览备份。"));
          freezeMappedFields(true);
        }
        applyEditorConfig(result.draft);
      }
      function clearDraftResults() {
        simulation.replaceChildren();
        configuration.replaceChildren();
        stagedSnapshot.replaceChildren();
        runtime.replaceChildren();
        backupReview?.replaceChildren();
        ruleMigrationPane?.invalidate();
      }
      const validDraftRevision = value => typeof value === "string" && /^[0-9a-f]{64}$/.test(value);
      const draftListVisible = () => library.isConnected && library.open && dialog().open &&
        !document.hidden && window.desktopVisible !== false;
      async function removeDraft(rule, book) {
        if (!draftListVisible()) return "请在可见的本机窗口确认删除。";
        let changedVisibility = false, result;
        const invalidate = () => { changedVisibility = true; };
        const observer = new MutationObserver(invalidate);
        observer.observe(library, {attributes:true, attributeFilter:["open"]});
        document.addEventListener("visibilitychange", invalidate);
        window.addEventListener("ppm-desktop-visibility", invalidate);
        try {
          result = await api.delete_auto_rule_draft_locally(rule.id, book.revision);
        } catch {
          // The local request may have reached publication. Never replay it.
        } finally {
          if (observer.takeRecords().length) invalidate();
          observer.disconnect();
          document.removeEventListener("visibilitychange", invalidate);
          window.removeEventListener("ppm-desktop-visibility", invalidate);
        }
        if (!library.isConnected || !dialog().open) return "";
        if (!changedVisibility && draftListVisible() && result?.status === "cancelled") {
          return "已取消，未删除草稿。";
        }
        sequence?.beforeDraftEdit();
        requestAnimationFrame(() => {
          if (draftListVisible()) refreshDrafts.focus();
        });
        if (!changedVisibility && draftListVisible() && result?.status === "deleted" &&
            result.deleted_id === rule.id && validDraftRevision(result.revision) && result.revision !== book.revision) {
          renderDrafts({...book, revision:result.revision, rules:book.rules.filter(row => row.id !== rule.id)});
          return "已删除停用草稿。正在运行的规则、待用配置和电源计划未变。";
        }
        clearDraftResults();
        drafts.replaceChildren();
        if (!changedVisibility && draftListVisible() && ["changed", "blocked"].includes(result?.status)) {
          return "草稿列表或本机状态已变化，未删除。请重新查看已存草稿。";
        }
        return "未能核对删除结果。请先查看已存草稿，不要直接重试。";
      }
      function renderDrafts(book, movedId, direction) {
        sequence?.observeDrafts(book);
        pathDraft?.observeBook(book);
        clearDraftResults();
        let refocus;
        drafts.replaceChildren(...book.rules.map((rule, index) => {
          const targetName = plans.find(plan => plan.id === rule.target)?.name || "目标待核对";
          const item = element("li", "优先级 " + rule.order + " · " + rule.name + " · " + targetName + " · " +
            rule.matches.length + " 个匹配项" + (rule.condition ? " · " + conditionLabel(rule.condition) : ""));
          const hasPath = rule.matches.some(m => m.kind === "path");
          const load = button(hasPath ? "载入路径副本" : "载入为副本", () => {
            if (hasPath || rule.condition) return pathDraft?.load(rule, book);
            if (importedDraft) return note("请先另存或放弃已载入的备份草稿。当前编辑未改变。");
            if (dirty && !confirm("用这份草稿替换尚未保存的编辑内容？当前运行的规则不会改变。")) return;
            enabled.checked = false;
            target.value = rule.target || "";
            restore.value = rule.restore;
            fallback.value = rule.restore_plan || "";
            if (supply) supply.value = "any";
            if (draftTrigger) draftTrigger.value = rule.condition?.app_match || "running";
            if (draftSupply) draftSupply.value = rule.condition?.power || "any";
            cooldown.value = rule.cooldown;
            interval.value = book.interval_seconds;
            draftName.value = rule.name.slice(0, 58).replace(/[\uD800-\uDBFF]$/, "") + " 副本";
            updateNames(rule.matches.map(m => m.value));
            note("已载入为未启用的编辑草稿，当前规则未改变。");
          });
          load.setAttribute("aria-label", (hasPath ? "载入路径副本 " : "载入为副本 ") + rule.name);
          if (hasPath) {
            load.disabled = !pathDraft;
            item.append(element("span", " · 含完整路径，需完成本机绑定和原生验收。"));
            if (typeof api.bind_auto_rule_path_locally === "function" && validDraftRevision(book.revision)) {
              for (const [index, match] of rule.matches.entries()) {
                if (match.kind !== "path") continue;
                const action = button(match.bound ? "重新核对 " + match.value.split("\\").at(-1)
                  : "绑定 " + match.value.split("\\").at(-1), () => work(async () => {
                  if (!draftListVisible()) return "请在可见的本机窗口重新绑定。";
                  let changedVisibility = false, result;
                  const invalidate = () => { changedVisibility = true; };
                  const observer = new MutationObserver(invalidate);
                  observer.observe(library, {attributes:true, attributeFilter:["open"]});
                  document.addEventListener("visibilitychange", invalidate);
                  window.addEventListener("ppm-desktop-visibility", invalidate);
                  try { result = await api.bind_auto_rule_path_locally(rule.id, book.revision, index); }
                  catch { /* Unknown save outcome: refresh instead of replay. */ }
                  finally {
                    if (observer.takeRecords().length) invalidate();
                    observer.disconnect();
                    document.removeEventListener("visibilitychange", invalidate);
                    window.removeEventListener("ppm-desktop-visibility", invalidate);
                  }
                  if (!library.isConnected || !dialog().open) return "";
                  if (!changedVisibility && draftListVisible()) {
                    if (result?.status === "cancelled") return "已取消绑定，草稿未改变。";
                    if (result?.status === "different_path") return "请选择与草稿中完整路径相同的本机 EXE。";
                    if (result?.status === "bound" && validDraftRevision(result.book?.revision) &&
                        result.book.rules?.find(row => row.id === rule.id)?.matches?.[index]?.bound === true) {
                      renderDrafts(result.book);
                      return "已保存本机程序身份。未启用规则、未修改进程或切换计划。";
                    }
                  }
                  sequence?.beforeDraftEdit();
                  clearDraftResults();
                  drafts.replaceChildren();
                  return "未能核对绑定结果。请先查看已存草稿，不要直接重试。";
                }));
                action.title = match.value;
                action.setAttribute("aria-label", (match.bound ? "重新核对 " : "绑定 ") + match.value);
                item.append(element("span", (match.bound ? " · 已绑定 " : " · 未绑定 ") +
                  match.value.split("\\").at(-1)), action);
              }
            }
          }
          if (rule.condition && !hasPath) load.disabled = !canSaveConditions || !pathDraft;
          item.append(load);
          if (pathDraft && typeof api.update_auto_rule_draft_locally === "function" &&
              validDraftRevision(book.revision) && rule.enabled === false) {
            const edit = button("编辑此草稿", () => pathDraft.load(rule, book, true));
            edit.setAttribute("aria-label", "编辑此草稿 " + rule.name);
            item.append(edit);
          }
          if (api.move_auto_rule_draft && book.revision) {
            function move(action, label, disabled) {
              const control = button(label, () => work(async () => {
                sequence?.beforeDraftEdit();
                simulation.replaceChildren();
                configuration.replaceChildren();
                stagedSnapshot.replaceChildren();
                const updated = await api.move_auto_rule_draft(rule.id, action, book.revision);
                renderDrafts(updated, rule.id, action);
                const rank = updated.rules.find(candidate => candidate.id === rule.id).order;
                return "已将「" + rule.name + "」移到优先级 " + rank + "，运行中的规则未改变。";
              }));
              control.setAttribute("aria-label", label + " " + rule.name);
              control.disabled = disabled;
              return control;
            }
            const up = move("up", "上移", index === 0);
            const down = move("down", "下移", index === book.rules.length - 1);
            item.append(up, down);
            if (rule.id === movedId) refocus = direction === "up" && !up.disabled || down.disabled ? up : down;
          }
          if (typeof api.delete_auto_rule_draft_locally === "function" && validDraftRevision(book.revision) &&
              rule.enabled === false) {
            const remove = button("删除草稿", () => work(() => removeDraft(rule, book)));
            remove.setAttribute("aria-label", "删除草稿 " + rule.name);
            item.append(remove);
          }
          return item;
        }));
        if (refocus) requestAnimationFrame(() => { if (refocus.isConnected) refocus.focus(); });
      }
      const refreshDrafts = button("查看已存草稿", () => work(async () => {
        const book = await api.list_auto_rule_drafts();
        renderDrafts(book);
        return book.rules.length ? "" : "尚无独立规则草稿。";
      }));
      library.append(button("另存为独立草稿", () => work(async () => {
        sequence?.beforeDraftEdit();
        if (importedDraft) {
          const editor = importedDraft;
          const sending = editor.saveId;
          if (!sending) return "此次另存核对已结束。请先查看已存草稿；当前编辑内容保留。";
          if (document.hidden || window.desktopVisible === false) return "请在可见窗口手动另存。当前编辑内容保留。";
          const pane = ruleMigrationPane;
          const stamp = pane?.stamp();
          editor.saveId = undefined;
          let result;
          try { result = await api.save_loaded_rule_draft_from_backup(sending, draftName.value, current()); }
          catch { result = null; }
          if (importedDraft !== editor || !root.isConnected || !dialog().open) return "";
          if (pane !== ruleMigrationPane || stamp !== pane?.stamp() || document.hidden || window.desktopVisible === false) {
            return "窗口状态已变化，请先核对已存草稿。当前编辑内容保留。";
          }
          const retryId = result?.retry_save_id;
          if (editor.mayCorrect && result?.status === "blocked" && result.reason === "draft_name_conflict" &&
              result.read_only === true && result.persisted === false && result.activation_available === false &&
              typeof retryId === "string" && /^[0-9a-f]{32}$/.test(retryId) && retryId !== sending) {
            editor.saveId = retryId;
            editor.mayCorrect = false;
            return "已有同名草稿，未另存。请改名后手动点「另存为独立草稿」，可再试一次。当前编辑内容保留。";
          }
          if (result?.status !== "saved" || result.persisted !== true || result.activation_available !== false ||
              !Array.isArray(result.book?.rules)) {
            const reasons = {
              no_tail_rule_order:"已有草稿占用了最后一个顺序编号，不能追加；没有重排原有草稿。",
              drafts_changed:"原有独立草稿已变化，未另存或改动原有草稿。",
              draft_id_conflict:"发现原标识冲突，未另存。", draft_name_conflict:"已有同名草稿，未另存。",
              interval_conflict:"检查间隔不同，未另存或修改原有草稿。",
              inventory_unverified:"无法再次核对本机计划，未另存。", inventory_changed:"本机计划已变化，未另存。",
              mapped_draft_changed:"草稿与已核对的替代计划或原规则不一致，未另存。",
              visible_local_window_required:"本机窗口状态已变化，未另存。",
              backup_changed:"所选备份已经变化，未另存。",
              review_stale:"此次备份核对已失效，未另存。",
              review_expired:"此次备份核对已过期，未另存。",
              draft_scratch_cleanup_unconfirmed:"无法确认暂存清理或另存结果。请先核对已存草稿，不要自动重试。",
            };
            return (reasons[result?.reason] || "未收到可核对的另存结果，没有自动重试。请核对已存草稿。") + " 当前编辑内容保留。";
          }
          renderDrafts(result.book);
          finishImportedDraft();
        } else {
          if (canSaveConditions) {
            const condition = {app_match: draftTrigger.value,
              power: draftSupply.value === "inherit" ? supply.value : draftSupply.value};
            const draft = current();
            delete draft.Supply; // The independent choice is the only supply field sent.
            renderDrafts(await api.save_auto_rule_draft_with_condition(draftName.value, draft, condition));
          } else {
            if (current().Supply) return "当前桌面连接不支持把供电条件另存为独立草稿，未另存。";
            renderDrafts(await api.save_auto_rule_draft(draftName.value, current()));
          }
          draftName.value = "";
        }
        return "已另存为停用草稿，当前规则未改变。";
      })), refreshDrafts, drafts);
      if (typeof api.save_auto_rule_path_draft === "function") {
        pathDraft = rulePathDraftPane = appendRulePathDraft(library, api, {
          button, work, renderDrafts, markDirty: markPathDraft,
          invalidateDraftList() {
            sequence?.beforeDraftEdit();
            clearDraftResults();
            drafts.replaceChildren();
          },
        });
      }
      if (api.preview_rule_draft_backup && api.export_rule_draft_backup) {
        const backup = element("details");
        backup.id = "rule-draft-backup";
        backup.append(element("summary", "备份已保存的独立规则草稿"),
          element("p", "只导出单独的本机 JSON，不会导入、覆盖、启用规则或切换电源计划。"));
        const scope = selector(backup, "备份范围", [["redacted", "隐私备份（推荐）"], ["complete", "完整本机备份"]], "redacted");
        const disclosure = element("p", "隐私备份替换自定义名称，排除所有含完整路径匹配的规则，不把它们改成同名匹配。应用文件名和计划 GUID 仍会导出。完整备份不携带本机绑定身份，恢复后须重新绑定。");
        backupReview = element("section");
        backupReview.setAttribute("aria-live", "polite");
        scope.onchange = () => {
          backupReview.replaceChildren();
          disclosure.textContent = scope.value === "complete" ?
            "完整备份包含原名称、应用文件名、完整路径和计划 GUID，不含本机绑定，恢复后须重绑。保存前需在本机确认。请选择不会意外同步的位置。" :
            "隐私备份替换自定义名称，排除所有含完整路径匹配的规则，不把它们改成同名匹配。应用文件名和计划 GUID 仍会导出。";
        };
        const reasons = {
          no_saved_drafts: "没有已保存的独立规则草稿。",
          no_exportable_rules: "所有草稿都含完整路径，隐私备份不会导出这些规则。",
          drafts_unverified: "无法核对已保存的草稿。没有导出。",
          drafts_changed: "草稿在核对后已变化，请重新预览。没有导出。",
          visible_local_window_required: "窗口状态已变化，请在可见的本机窗口重新预览。没有导出。",
          invalid_local_destination: "请选择应用数据目录以外的本机新 JSON 位置。没有导出。",
          destination_exists: "所选文件已存在，没有覆盖。请重新预览并选择新文件名。",
          native_dialog_unavailable: "无法打开本机保存窗口。没有导出。",
          backup_busy: "正在处理另一项草稿备份。本次未执行。",
          review_expired: "预览已过期，请重新预览。没有导出。",
          review_stale: "此预览已失效，请重新预览。没有导出。",
          export_unconfirmed: "无法确认导出结果。请检查所选位置，软件没有自动重试。",
          backup_cleanup_unconfirmed: "无法确认导出及临时文件是否已清理。请在所选文件夹检查 .ppm-rule-backup- 开头的 .tmp 文件，其中可能包含原名称或完整路径。软件没有自动重试或删除无法核对的文件。",
        };
        const preview = button("预览草稿备份", () => work(async () => {
          backupReview.replaceChildren();
          const requested = scope.value;
          const shown = await api.preview_rule_draft_backup(requested);
          if (shown?.status !== "review_ready" || shown.scope !== requested || typeof shown.review_id !== "string") {
            backupReview.append(element("p", reasons[shown?.reason] || "无法核对草稿备份，未写入文件。"));
            return "";
          }
          backupReview.append(element("p", `JSON 版本 ${shown.format_version} · 拟导出 ${shown.rule_count} 条停用草稿。`));
          if (shown.excluded_path_rules) backupReview.append(element("p", `因含完整路径，排除 ${shown.excluded_path_rules} 条规则。这些规则不会被降级。`));
          if (shown.scope === "complete") backupReview.append(element("p", `完整备份将保留原名称，含 ${shown.full_path_count} 个完整应用路径。`));
          const save = button("选择新位置并导出", () => work(async () => {
            save.disabled = true;
            let result;
            try { result = await api.export_rule_draft_backup(shown.review_id); }
            catch { result = {reason:"export_unconfirmed"}; }
            const message = result?.status === "exported" ? `已导出 ${result.rule_count} 条停用草稿。规则和电源计划未改变。` :
              result?.status === "cancelled" ? "已取消，没有导出文件。" :
              reasons[result?.reason] || reasons.export_unconfirmed;
            backupReview.replaceChildren(element("p", message));
            requestAnimationFrame(() => { if (preview.isConnected) preview.focus(); });
            return "";
          }));
          backupReview.append(save);
          return "";
        }));
        backup.append(disclosure, preview, backupReview);
        if (api.preview_rule_draft_backup_import) {
          const migration = element("section");
          migration.id = "rule-draft-migration-preview";
          const output = element("section");
          output.setAttribute("aria-live", "polite");
          let previewEpoch = 0, disposed = false;
          const visible = () => !disposed && output.isConnected && dialog().open && library.open && backup.open &&
            !document.hidden && window.desktopVisible !== false;
          const invalidate = () => { ++previewEpoch; output.replaceChildren(); };
          // Native validation cannot prevent an already-computed bridge
          // reply from arriving after a hide/show. Never reopen from it.
          document.addEventListener("visibilitychange", invalidate);
          window.addEventListener("ppm-desktop-visibility", invalidate);
          const lifecycle = new MutationObserver(changes => {
            if (changes.some(change => change.oldValue !== null)) invalidate();
          });
          for (const details of [library, backup]) lifecycle.observe(details, {
            attributes:true, attributeFilter:["open"], attributeOldValue:true,
          });
          ruleMigrationPane = {invalidate, stamp:() => previewEpoch, dispose() {
            disposed = true;
            invalidate();
            lifecycle.disconnect();
            document.removeEventListener("visibilitychange", invalidate);
            window.removeEventListener("ppm-desktop-visibility", invalidate);
          }};
          const importReasons = {
            backup_busy: "正在处理另一项草稿备份，请稍后重新选择。",
            visible_local_window_required: "窗口状态已变化，请在可见的本机窗口重新选择。",
            native_dialog_unavailable: "无法打开本机文件选择窗口。",
            backup_file_unverified: "无法核对所选的本机 JSON 文件。",
            invalid_backup: "文件不是受支持的独立规则草稿备份，或者内容无法核对。",
            unsupported_backup_version: "此规则草稿备份的版本不受支持。",
            backup_changed: "备份在读取时发生变化，请重新选择。",
            backup_rule_not_loadable: "该规则不能原样载入单条编辑器。",
            backup_batch_not_loadable: "所选规则不满足原样批量另存条件。",
            draft_id_conflict: "与已存草稿的标识重复。",
            draft_name_conflict: "所选规则含同名冲突。",
            interval_conflict: "所选规则与已存草稿的共用检查间隔不同。",
            no_tail_rule_order: "已存草稿后的顺序编号不足，不会重排。",
            drafts_too_large: "另存后将超出草稿文件大小限制。",
            mapping_unverified: "无法核对所选的替代计划，请重新预览。",
            review_stale: "备份核对已失效，请重新选择。",
            review_expired: "备份核对已过期，请重新选择。",
            inventory_changed: "本机计划清单已变化，请重新预览。",
            inventory_unverified: "无法核对完整的本机计划或写入状态，请重新预览。",
            drafts_changed: "本机独立草稿已变化，请重新预览。",
            drafts_unverified: "无法核对本机独立草稿，请重新预览。",
          };
          const issueText = {
            no_application: "缺少匹配应用。", paths_unverified: "完整路径未核对，不会降级为同名匹配。",
            local_drafts_unverified: "无法核对已有草稿冲突。", local_id_conflict: "与已保存草稿的标识重复。",
            local_name_conflict: "与已保存草稿同名。", backup_name_conflict: "备份内部含同名草稿。",
            interval_conflict: "与已有草稿共用的检查间隔不同。",
            capacity_conflict: "与已有草稿合计可能超过数量上限。",
            path_native_review_unavailable: "路径规则的文字过长、含不可见字符或无法完整核对，只提供预览。",
            path_spelling_changed: "无法原样保留备份路径的拼写（包括大小写），只提供预览。",
            editor_cannot_preserve: "当前单条编辑器不能安全保留这条草稿，只提供核对。",
            editor_cannot_preserve_conditions: "备份保留了原有条件；迁移入口当前不支持带条件的规则，不会删减条件另存。",
          };
          const reference = {verified:"已核对 GUID",missing:"GUID 在本机不存在",unverified:"本机计划清单未核对",
            not_set:"未指定",previous:"仍为本轮之前的计划，未猜测具体计划"};
          const guid = value => typeof value === "string" && /^[0-9a-f]{8}(?:-[0-9a-f]{4}){3}-[0-9a-f]{12}$/i.test(value) ? `（${value}）` : "";
          const pick = button("从备份预览迁移", () => work(async () => {
            if (!visible()) return "";
            const request = ++previewEpoch;
            output.replaceChildren();
            let result;
            try { result = await api.preview_rule_draft_backup_import(); }
            catch { result = null; }
            if (request !== previewEpoch || !visible()) return "";
            if (result?.status === "cancelled") output.append(element("p", "已取消，没有导入。"));
            else if (result?.status !== "preview_ready" || result.read_only !== true || result.persisted !== false ||
                !Array.isArray(result.rows) || !Number.isInteger(result.can_review_count) || !Number.isInteger(result.needs_review_count)) {
              output.append(element("p", (importReasons[result?.reason] || "无法核对备份。") + " 没有导入或启用。"));
            } else {
              output.append(element("p", `可作为新草稿核对 ${result.can_review_count} 条，待核 ${result.needs_review_count} 条。尚未导入或启用。`));
              if (result.scope === "redacted") output.append(element("p", "隐私备份中替换的原名称和排除的完整路径规则无法恢复。"));
              const conditionalSupported = typeof api.save_conditional_rule_draft_backup === "function";
              const pathSupported = typeof api.save_path_rule_draft_backup === "function";
              output.append(element("p", (conditionalSupported ?
                "带触发条件的文件名规则可原样另存为停用草稿；不会编辑或删减条件。" :
                "带前台或供电条件的规则仅核对，暂不迁移。") + "完整路径不会在此显示或检查。" +
                (pathSupported && result.scope === "complete" ?
                  "兼容的完整路径规则可在本机确认原路径后另存为未绑定的停用草稿；需要另外完成本机绑定。" : "")));
              const rows = element("ol");
              rows.setAttribute("aria-label", "备份迁移结果");
              const batch = result.batch;
              const batchAvailable = typeof api.save_rule_draft_backup_batch === "function" &&
                result.inventory_verified === true && result.local_drafts_verified === true &&
                typeof result.load_review_id === "string" && Array.isArray(batch?.orders) &&
                Number.isInteger(batch.limit) && batch.limit >= 2 && batch.limit <= batch.orders.length &&
                [3, 4, 5].includes(batch.interval_seconds) && batch.orders.length <= 32 &&
                new Set(batch.orders).size === batch.orders.length &&
                batch.orders.every(order => Number.isInteger(order) && result.rows.some(row => row.order === order &&
                  row.enabled === false && row.path_count === 0 && row.target_state === "verified" &&
                  ["verified", "previous"].includes(row.restore_state) && Array.isArray(row.issues) &&
                  row.issues.every(issue => issue === "capacity_conflict")));
              const checked = new Set();
              const batchSummary = element("p");
              batchSummary.setAttribute("aria-live", "polite");
              const batchSave = button("确认批量另存停用草稿", () => work(async () => {
                if (request !== previewEpoch || !visible()) return "核对已失效，请重新选择备份。";
                if (importedDraft || data.issue || planStatus !== "ready" || window.workspace.unknown()) {
                  return "请先结束已载入草稿或核对本机计划。本次未另存。";
                }
                const orders = [...checked].sort((a, b) => a - b);
                if (orders.length < 2 || orders.length > batch.limit) return "";
                const stamp = ++previewEpoch;
                output.replaceChildren();
                let saved;
                try { saved = await api.save_rule_draft_backup_batch(result.load_review_id, orders); }
                catch { saved = null; }
                if (!library.isConnected || !dialog().open) return "";
                const current = stamp === previewEpoch && visible();
                if (current && saved?.status === "cancelled" && saved.persisted === false) {
                  return "已取消，没有批量另存。";
                }
                sequence?.beforeDraftEdit();
                clearDraftResults();
                drafts.replaceChildren();
                requestAnimationFrame(() => { if (draftListVisible()) refreshDrafts.focus(); });
                if (!current) {
                  return "窗口状态已变化，请先查看已存草稿核对结果，不要直接重试。";
                }
                if (saved?.status === "saved" && saved.persisted === true && saved.activation_available === false &&
                    saved.count === orders.length) {
                  return `已另存 ${saved.count} 条停用草稿。运行中的规则、待用配置和电源计划未变；可查看已存草稿。`;
                }
                if (saved?.status === "blocked" && saved.persisted === false && importReasons[saved.reason]) {
                  return importReasons[saved.reason] + " 没有批量另存，请重新预览。";
                }
                return "无法核对批量另存结果。请先查看已存草稿，不要直接重试。";
              }));
              function showBatch() {
                const orders = [...checked].sort((a, b) => a - b);
                batchSave.disabled = orders.length < 2 || orders.length > batch.limit;
                batchSummary.textContent = `已选 ${orders.length} 条` +
                  (orders.length ? `（备份顺序 ${orders.join("、")}）` : "") +
                  `；检查间隔 ${batch.interval_seconds} 秒，只可选择无名称或间隔冲突的规则，最多 ${batch.limit} 条。`;
              }
              const loadAvailable = typeof result.load_review_id === "string" &&
                typeof api.save_loaded_rule_draft_from_backup === "function";
              const localOptions = result.local_mapping_plans;
              const usableOptions = result.inventory_verified === true && result.local_drafts_verified === true &&
                Array.isArray(localOptions) && localOptions.length &&
                new Set(localOptions.map(row => row?.id)).size === localOptions.length &&
                localOptions.every(row => guid(row?.id) && plans.some(p => p.id === row.id && p.name === row.name));
              async function loadOne(row, choices, labels) {
                if (request !== previewEpoch || !visible()) return "核对已失效，请重新选择备份。";
                if (!pristineForImport()) return "正在编辑或已有未保存内容，请先完成或放弃原编辑；原内容未改变。";
                if (data.issue || planStatus !== "ready" || window.workspace.unknown()) return "本机设置或计划尚未核对，原编辑未改变。";
                const stamp = ++previewEpoch;
                output.replaceChildren();
                let loaded;
                try {
                  loaded = choices ? await api.load_mapped_rule_draft_from_backup(result.load_review_id, row.order, choices) :
                    await api.load_rule_draft_from_backup(result.load_review_id, row.order);
                } catch { loaded = null; }
                if (stamp !== previewEpoch || !visible()) return "";
                if (!pristineForImport() || data.issue || planStatus !== "ready" || window.workspace.unknown()) return "原编辑或计划状态已变化，未载入。";
                if (!eligibleEditorDraft(loaded) || choices && (
                    loaded.draft.TargetPlan !== (choices.target || row.target_id) ||
                    loaded.draft.RestorePlan !== (choices.restore_plan || row.restore_id || null) ||
                    loaded.draft.Restore !== (row.restore_state === "previous" ? "previous" : "plan"))) {
                  return (importReasons[loaded?.reason] || "无法核对该条备份草稿。") + " 原编辑未改变。";
                }
                beginImportedDraft(loaded, labels);
                return "已载入一条停用草稿。要保存请点「另存为独立草稿」。";
              }
              async function saveExact(row, choices = null, fullPath = false) {
                if (request !== previewEpoch || !visible()) return "核对已失效，请重新选择备份。";
                if (importedDraft || data.issue || planStatus !== "ready" || window.workspace.unknown()) {
                  return "请先结束已载入草稿或核对本机计划，本次未另存。";
                }
                const stamp = ++previewEpoch;
                output.replaceChildren();
                let saved;
                try {
                  saved = fullPath ? await api.save_path_rule_draft_backup(result.load_review_id, row.order, choices) :
                    await api.save_conditional_rule_draft_backup(result.load_review_id, row.order, choices);
                } catch { saved = null; }
                if (!library.isConnected || !dialog().open) return "";
                const current = stamp === previewEpoch && visible();
                if (current && saved?.status === "cancelled" && saved.persisted === false) return "已取消，没有另存。";
                sequence?.beforeDraftEdit();
                clearDraftResults();
                drafts.replaceChildren();
                requestAnimationFrame(() => { if (draftListVisible()) refreshDrafts.focus(); });
                if (!current) return "窗口状态已变化，请先查看已存草稿核对结果，不要直接重试。";
                if (saved?.status === "saved" && saved.persisted === true && saved.activation_available === false &&
                    saved.count === 1) {
                  if (fullPath) return (choices === null ? "已原样另存" : "已按所选映射另存") +
                    "一条未绑定的完整路径停用草稿；路径与触发条件未变，请到已存草稿另行绑定本机程序。运行中的规则和电源计划未变。";
                  return choices === null ? "已原样另存一条带条件的停用草稿；运行中的规则和电源计划未变。" :
                    "已按所选映射另存一条停用草稿；触发条件未变，运行中的规则和电源计划未变。";
                }
                if (saved?.status === "blocked" && saved.persisted === false && importReasons[saved.reason]) {
                  return importReasons[saved.reason] + " 没有另存，请重新预览。";
                }
                return "无法核对另存结果。请先查看已存草稿，不要直接重试。";
              }
              for (const row of result.rows) {
                const item = element("li");
                item.append(element("strong", `第 ${row.order} 位 · ${row.state === "can_review_as_new" ? "可核对" : "待核"}`));
                const label = row.local_label;
                if (row.path_count === 0 && ["redacted", "complete"].includes(result.scope) &&
                    typeof label?.name === "string" && label.name.trim() && [...label.name].length <= 64 &&
                    !/[\\/:\p{C}]/u.test(label.name) &&
                    Array.isArray(label.filenames) && label.filenames.length > 0 && label.filenames.length <= 64 &&
                    label.filenames.every(name => typeof name === "string" &&
                      /^[\p{L}\p{N}_ .()\-\[\]+&]{1,100}\.exe$/iu.test(name))) {
                  item.append(element("p", (result.scope === "redacted" ? "备份中的匿名名称：" : "备份规则：") + label.name),
                    element("p", "匹配文件名：" + label.filenames.join("、")));
                }
                item.append(element("p", `目标计划：${reference[row.target_state] || "待核"}${guid(row.target_id)}`),
                  element("p", `恢复计划：${reference[row.restore_state] || "待核"}${guid(row.restore_id)}`));
                const condition = row.condition;
                const knownCondition = ["running", "foreground"].includes(condition?.app_match) &&
                  ["any", "ac", "battery"].includes(condition?.power);
                if (knownCondition) item.append(element("p", "触发条件：" + conditionLabel(condition)));
                const conditional = conditionalSupported && knownCondition && row.path_count === 0 &&
                  row.enabled === false && Number.isInteger(row.order) && result.inventory_verified === true &&
                  result.local_drafts_verified === true && typeof result.load_review_id === "string";
                const fullPath = pathSupported && result.scope === "complete" &&
                  Number.isInteger(row.path_count) && row.path_count > 0 && row.path_count <= 8 &&
                  row.enabled === false && Number.isInteger(row.order) && result.inventory_verified === true &&
                  result.local_drafts_verified === true && typeof result.load_review_id === "string";
                if (row.path_count) item.append(element("p", `${row.path_count} 个完整路径匹配待人工核对。`));
                for (const code of row.issues || []) if (issueText[code]) item.append(element("p", issueText[code]));
                if (batchAvailable && batch.orders.includes(row.order)) {
                  const control = checkbox(item, "批量选择第 " + row.order + " 条");
                  control.addEventListener("change", () => {
                    if (control.checked) checked.add(row.order);
                    else checked.delete(row.order);
                    showBatch();
                  });
                }
                if (fullPath && row.path_save_available === true) {
                  item.append(button("另存第 " + row.order + " 条未绑定路径草稿", () => work(() => saveExact(row, null, true))));
                } else if (conditional && row.conditional_save_available === true) {
                  item.append(button("另存第 " + row.order + " 条带条件的停用草稿", () => work(() => saveExact(row))));
                } else if (row.editor_load_available === true && Number.isInteger(row.order) && loadAvailable &&
                    typeof api.load_rule_draft_from_backup === "function") {
                  item.append(button("载入第 " + row.order + " 条为停用草稿", () => work(() => loadOne(row))));
                } else if (usableOptions && (fullPath && row.path_mapping_available === true ||
                    conditional && row.conditional_mapping_available === true ||
                    row.editor_mapping_available === true && Number.isInteger(row.order) && loadAvailable &&
                    row.path_count === 0 && typeof api.load_mapped_rule_draft_from_backup === "function")) {
                  const required = [
                    ["target", "目标计划", row.target_state, row.target_id],
                    ["restore_plan", "恢复计划", row.restore_state, row.restore_id],
                  ].filter(([, , state]) => state === "missing");
                  if (required.length && required.every(([, , , id]) => guid(id) && !localOptions.some(p => p.id === id)) &&
                      ["missing", "verified"].includes(row.target_state) &&
                      ["missing", "verified", "previous"].includes(row.restore_state)) {
                    const panel = element("div", "", "fields");
                    const choices = {};
                    const replacements = required.map(([key, title, , original]) => {
                      const select = selector(panel, "选择替代" + title,
                        [["", "请选择本机计划"], ...localOptions.map(p => [p.id, p.name + guid(p.id)])], "");
                      return {key, title, original, select};
                    });
                    const report = element("div");
                    report.setAttribute("aria-live", "polite");
                    const conditionalMapping = conditional && row.conditional_mapping_available === true;
                    const pathMapping = fullPath && row.path_mapping_available === true;
                    const next = button(pathMapping ? "按映射另存第 " + row.order + " 条未绑定路径草稿" :
                      conditionalMapping ? "按映射另存第 " + row.order + " 条带条件的停用草稿" :
                      "按映射载入第 " + row.order + " 条为停用草稿", () => {
                      const labels = showMapping();
                      if (labels.length === replacements.length) return work(() => pathMapping || conditionalMapping ?
                        saveExact(row, {...choices}, pathMapping) : loadOne(row, {...choices}, labels));
                    });
                    function showMapping() {
                      const labels = [];
                      for (const {key, title, original, select} of replacements) {
                        const candidate = localOptions.find(p => p.id === select.value);
                        if (candidate) {
                          choices[key] = candidate.id;
                          labels.push(title + "：" + original + " → " + candidate.name + guid(candidate.id));
                        } else delete choices[key];
                      }
                      next.disabled = labels.length !== replacements.length;
                      report.replaceChildren(...labels.map(label => element("p", label)));
                      return labels;
                    }
                    panel.addEventListener("change", showMapping);
                    showMapping();
                    item.append(element("p", "原计划在本机不存在，可手动选择替代。不会自动匹配或启用。"), panel, report, next);
                  }
                }
                rows.append(item);
              }
              output.append(rows);
              if (batchAvailable) {
                showBatch();
                output.append(batchSummary, batchSave);
              }
            }
            return "";
          }));
          migration.append(element("h4", "导入备份前核对（只读）"),
            element("p", "选择本机备份，检查能否作为新的停用草稿。预览不覆盖或保存；可单条载入再另存，或勾选多条兼容规则并在本机确认批量另存。"), pick, output);
          backup.append(migration);
        }
        library.append(backup);
      }
      if (api.preview_saved_auto_rule_drafts) {
        library.append(element("p", "可假设全部草稿从当前计划开始新一轮；不会启用草稿、影响运行中的规则或切换计划。"),
          button("假设启用全部草稿并预演", () => work(async () => {
            simulation.replaceChildren();
            const result = await api.preview_saved_auto_rule_drafts(true);
            simulation.append(element("p", "本次快照 · 假设开启新一轮"));
            const labels = {
              write_unconfirmed: "上次写入结果未确认，请先刷新核对。",
              no_saved_drafts: "没有已保存的规则草稿。",
              snapshot_changed: "读取期间计划已变化，请重新预演。",
              inventory_unverified: "未能核对当前计划。",
              no_match: "当前没有草稿满足匹配条件。",
              higher_priority_unverified: "优先草稿的匹配无法确认，不能选用后续草稿。",
              target_missing: "获胜草稿没有可用的目标计划。",
              restore_missing: "缺少本轮恢复目标，不能预测切换。",
            };
            const planName = id => result.plan_names?.[id] || "待核对";
            const states = result.states || [];
            const winner = states.find(row => row.id === result.winner);
            if (result.status === "switch" || result.status === "keep") {
              const decision = result.status === "switch" ? "预计切换到" : "已经在目标计划";
              simulation.append(element("p", `优先采用「${winner.name}」：${decision}「${planName(result.target)}」。`));
              const basis = result.restore_basis === "explicit" ? "该草稿指定的计划" : "新一轮开始前的计划";
              const exit = states.some(row => row.condition) ? "所有匹配条件确认不再满足后" : "所有匹配应用退出后";
              simulation.append(element("p", `若此时开启新一轮，将沿用首胜草稿的恢复策略。${exit}冷却 ${result.cooldown_seconds} 秒，预计恢复到「${planName(result.restore_target)}」（${basis}）。`));
            } else simulation.append(element("p", labels[result.reason] || "无法核对草稿预演。"));
            if (states.length) {
              const order = element("ol");
              order.setAttribute("aria-label", "草稿预演优先顺序");
              for (const row of states) {
                const names = row.matched_names.join("、");
                const state = row.state === "unverified" ? "匹配待核对" : row.state === "not_running" ? "未匹配" :
                  row.id === result.winner ? "优先匹配" : result.waiting.includes(row.id) ? "已匹配，等待" : "已匹配";
                const f = row.condition;
                const app = {matched:"应用已匹配",not_matched:"应用未匹配",unverified:"应用状态待核对"}[f?.app_state];
                const power = {met:"供电满足",not_met:"供电不满足",unverified:"供电待核对",not_required:"不限供电"}[f?.power_state];
                const why = f ? ` · ${conditionLabel(f)}：${app || "应用状态待核对"}，${power || "供电待核对"}` : "";
                order.append(element("li", `第 ${row.order} 位 · ${row.name} · ${state}${names ? "：" + names : ""}${why}`));
              }
              simulation.append(order);
            }
            simulation.append(element("p", "这是假设预演，未保存或启用规则，也未切换计划。"));
          })), simulation);
      }
      sequence = appendRuleSequence(library, api, () =>
        planStatus === "ready" && !window.workspace.unknown() ? planOptions() : []);
      function renderRuleSnapshot(output, rows, label, showIds = false) {
        if (!rows?.length) return;
        const rules = element("ol");
        rules.setAttribute("aria-label", label);
        const findings = {
          missing_target: "目标计划缺失或未选。",
          missing_restore: "指定恢复计划缺失或未选。",
          missing_match: "未配置匹配应用。",
          path_matching_unavailable: "未完成完整路径的本机绑定，不能启用或降级为同名匹配。",
          path_match_conflict: "同一路径绑定不一致或与较宽的同名匹配冲突，请修正草稿。",
          too_many_bound_paths: "一次多规则会话最多核对 16 条不同完整路径。",
        };
        for (const row of rows) {
          const item = element("li");
          item.append(element("strong", `优先级 ${row.order} · ${row.name}`));
          const targetName = row.target_name || "待核对";
          const restoreName = row.restore === "previous" ? "本轮开始前的计划" : row.restore_name || "指定计划待核对";
          const targetId = showIds && row.target ? "（已存 GUID：" + row.target + "）" : "";
          const restoreId = showIds && row.restore === "plan" && row.restore_plan ?
            "（已存 GUID：" + row.restore_plan + "）" : "";
          item.append(element("p", "目标：" + targetName + targetId + "；恢复：" + restoreName + restoreId +
            "；冷却 " + row.cooldown + " 秒；触发：" + conditionLabel(row.condition) + "。"));
          if (row.matches?.length) item.append(element("p", "匹配：" +
            row.matches.map(match => match.kind === "path" ? "完整路径（在路径草稿中查看）" : "文件名 " + match.value).join("、")));
          for (const finding of row.findings || []) {
            item.append(element("p", findings[finding] || "此规则存在待核对项目。"));
          }
          rules.append(item);
        }
        output.append(rules);
      }
      if (api.review_saved_auto_rule_configuration) {
        library.append(button("审查已存多规则配置", () => work(async () => {
          configuration.replaceChildren();
          const result = await api.review_saved_auto_rule_configuration(true);
          configuration.append(element("h4", "已存配置的只读审查"));
          // Do not reuse or replace the independent running-process simulation above.
          if (result.legacy_round_active) configuration.append(element("p",
            "现有单规则仍有一轮在运行或尚未结束。本次审查不会接管、结束或覆盖它。"));
          if (result.legacy_round_changed) configuration.append(element("p", "审查期间现有轮次状态发生变化。"));
          if (result.write_unconfirmed) configuration.append(element("p", "上次写入结果未确认；请回到首页刷新核对。"));
          const reasons = {
            drafts_unverified: "无法读取可信的草稿配置；格式或完整路径不合法，或文件无法读取。原文件未修改。",
            drafts_changed: "审查期间草稿已变化，请重新审查。",
            empty_book: "没有已保存的规则草稿。",
            invalid_book: "草稿内容无法核对。",
            inventory_unverified: "计划清单不完整，无法确认草稿引用的计划。",
            rule_blocked: "部分草稿还有不能核对的项目。",
          };
          if (result.interval_seconds) configuration.append(element("p",
            "共用扫描间隔 " + result.interval_seconds + " 秒。首个生效草稿决定本轮恢复目标和冷却时间。"));
          configuration.append(element("p", result.status === "review_ready" ?
            "按本次计划清单核对，未发现这些草稿的配置缺项。" :
            reasons[result.reason] || "配置仍有不能核对的项目，请查看下方说明。"));
          renderRuleSnapshot(configuration, result.rules, "配置审查优先顺序");
          configuration.append(element("p", "此处仅审查，不能启用或应用多规则配置；本次审查没有写入或切换计划。"));
          if (result.stage_state === "already_staged") {
            configuration.append(element("p", "已有待用配置，不会覆盖。旧规则保持原状态，待用规则未启用。"));
          } else if (result.stage_state === "unverified") {
            configuration.append(element("p", "无法核对现有待用配置，未提供另存入口。"));
          } else if (result.stage_state === "blocked") {
            configuration.append(element("p", "当前不能另存待用配置；请处理上面的待核对项目并重新审查。"));
          } else if (result.stage_state === "available" && typeof result.stage_review_id === "string" &&
                     api.stage_saved_auto_rule_configuration) {
            const disposition = element("p");
            disposition.setAttribute("role", "status");
            const stage = button("另存为待用配置（不启用）", () => work(async () => {
              stage.disabled = true;
              disposition.textContent = "";
              const saved = await api.stage_saved_auto_rule_configuration(result.stage_review_id);
              if (saved.status !== "staged" || saved.armed !== false) {
                throw Error("未能确认另存结果，请重新审查后核对是否已有待用配置。");
              }
              stage.remove();
              stagedSnapshot.replaceChildren();
              runtime.replaceChildren();
              disposition.textContent = "已另存 " + saved.rule_count + " 条待用规则，尚未启用。旧规则保持原状态，没有切换计划。";
            }));
            configuration.append(element("p", "另存会写入独立的本机文件；不改变旧规则，也不会启动新规则。"), stage, disposition);
          }
        })), configuration);
      }
      if (api.inspect_staged_auto_rule_configuration) {
        library.append(button("查看待用配置快照", () => work(async () => {
          stagedSnapshot.replaceChildren();
          const result = await api.inspect_staged_auto_rule_configuration(true);
          stagedSnapshot.append(element("h4", "已另存的待用快照（未启用）"));
          if (result.snapshot_state === "saved") {
            const relations = {
              same: "当前草稿与待用快照的内容一致；两者仍独立保存。",
              different: "当前草稿与待用快照的内容不同；下方显示的是当时另存的规则。",
              unverified: "无法比对当前草稿；下方仍只显示已另存的规则。",
            };
            stagedSnapshot.append(element("p", relations[result.draft_relation]));
            stagedSnapshot.append(element("p", "已存扫描间隔：" + result.interval_seconds + " 秒；规则均未启用。"));
            stagedSnapshot.append(element("p", "计划名称来自当前清单；顺序、GUID 和规则字段来自待用文件。"));
            if (result.reason === "inventory_unverified") {
              stagedSnapshot.append(element("p", "无法核对当前计划清单；仍显示保存的计划 GUID。"));
            }
            renderRuleSnapshot(stagedSnapshot, result.rules, "待用快照优先顺序", true);
            if (result.archive_review_id && api.archive_staged_auto_rule_configuration) {
              const archive = button("将待用配置移入归档", () => work(async () => {
                const outcome = await api.archive_staged_auto_rule_configuration(result.archive_review_id);
                if (outcome.status === "cancelled") return "已取消，待用配置未移动。";
                if (outcome.status !== "archived") throw Error("无法确认归档结果，请重新查看待用配置。");
                configuration.replaceChildren();
                runtime.replaceChildren();
                stagedSnapshot.replaceChildren(
                  element("h4", "待用配置已归档（未启用）"),
                  element("p", "原配置仍保存在本机归档文件，没有删除或启用任何规则。"),
                  element("code", outcome.archive_name),
                  element("p", "如需保存新配置，请重新审查当前草稿。旧规则和电源计划未改变。"));
                return "";
              }));
              stagedSnapshot.append(archive);
            }
          } else {
            const states = {
              not_staged: "还没有另存的待用配置。",
              changed: "候选文件在读取时已变化，请重新查看。",
              unverified: "无法核对待用文件；没有载入规则，也未修改原文件。",
            };
            stagedSnapshot.append(element("p", states[result.snapshot_state] || "无法查看待用配置。"));
          }
          stagedSnapshot.append(element("p", "查看不会把快照载入编辑器，不会改写任何配置或切换计划。"));
        })), stagedSnapshot);
      }
      ruleSessionPane = localRuleSession.append(library, api);
      if (api.review_multi_rule_runtime_readiness) {
        library.append(button("检查多规则运行条件", () => work(async () => {
          runtime.replaceChildren();
          const checked = await api.review_multi_rule_runtime_readiness(true);
          runtime.append(element("h4", "多规则运行条件（只读）"));
          const lease = {
            desktop_held: "本次已取得桌面写入租约。本版本普通启动和登录启动共用租约；旧版本、其他 Windows 会话和外部工具不受约束。",
            not_held: "本次没有桌面写入租约。",
            unverified: "本次会话的桌面写入租约无法核对。",
          };
          const legacy = {
            round_active: "旧单规则仍有一轮未结束，本次检查不会停止或接管。",
            configured_enabled: "旧单规则配置为启用，本次检查不改变它。",
            paused: "旧单规则处于暂停，本次检查不会使它恢复。",
            disabled: "旧单规则未配置启用。",
          };
          const candidates = {
            verified_snapshot: "待用配置及其计划引用已核对，仍未启用。",
            absent: "没有待用配置。可在审查草稿后另存；另存不会启用规则。",
            changed: "读取时待用配置已变化，请重新检查。",
            inventory_unverified: "无法完整核对当前电源计划。",
            rule_blocked: "待用配置的计划引用或匹配方式有问题，请查看待用快照。",
            unverified: "待用配置无法核对，未读取为可用规则。",
          };
          runtime.append(element("p", lease[checked.session_lease] || "无法核对本次会话的写入租约。"));
          runtime.append(element("p", legacy[checked.legacy] || "无法核对旧规则状态。"));
          const candidate = candidates[checked.candidate] || "待用配置仍有项目无法核对。";
          runtime.append(element("p", (checked.candidate_count ? checked.candidate_count + " 条 · " : "") + candidate));
          const reasons = {
            runtime_not_connected: "多规则运行器尚未接管旧规则。",
            journal_not_connected: "尚未接入多规则日志的本机恢复确认。",
            startup_recovery_required: "已触发启动写入保护，普通刷新不能解除。",
            journal_provenance_unverified: "无法确认过去是否启用过多规则；没有日志也不能视为安全。",
            session_lease_unverified: "本次会话缺少已核对的桌面租约。",
            candidate_not_verified: "缺少已核对且仍停用的待用配置。",
            legacy_round_active: "必须先处理旧单规则正在运行或尚未结束的一轮。",
            power_write_unconfirmed: "有计划写入结果未确认；请先在现有页面刷新核对。",
            legacy_settings_unverified: "旧规则设置无法核对；请先核对现有设置。",
          };
          const list = element("ul");
          list.setAttribute("aria-label", "阻止多规则运行的条件");
          for (const code of checked.blockers || []) list.append(element("li", reasons[code] || "仍有条件无法核对。"));
          runtime.append(list, element("p", "此处只检查运行条件，不启用或停止规则。检查未写入设置、日志，也未切换电源计划。"));
        })), runtime);
      }
      appendRuleRecovery(library);
      root.append(library);
    } else appendRuleRecovery(root);
    body().append(root);
    function current() {
      return {Enabled: importedDraft ? false : enabled.checked, Processes: names, TargetPlan: target.value || null,
        Restore: restore.value, RestorePlan: fallback.value || null, CooldownSeconds: Number(cooldown.value),
        IntervalSeconds: Number(interval.value),
        ...(supply && supply.value !== "any" ? {Supply: supply.value} : {})};
    }
    const save = button("保存规则", () => work(async () => {
      if (importedDraft) return "备份草稿只能另存为独立停用草稿，不能覆盖运行中的规则。";
      const config = current();
      const reply = await window.workspace.decision(config.Enabled ? "替换自动切换规则" : "关闭自动切换");
      if (reply.choice === "cancel") return "已取消，旧规则仍然有效。";
      try {
        data.settings = await api.save_behavior({AutoSwitch: config}, reply.choice, reply.round);
        original = data.settings.AutoSwitch;
        updateNames([...original.Processes]);
        return original.Enabled ? "已保存并启用，下一次检查会按新规则处理。" : "规则已保存，自动切换已关闭。";
      } finally {
        if (reply.choice === "restore") await update(false, false);
        else await window.workspace.sync();
      }
    }), "primary");
    save.id = "rule-save";
    actions().append(button("取消", close), save);
    function describe() {
      trial.textContent = "";
      const config = current();
      const fixed = restore.value === "plan";
      fallback.parentElement.hidden = !fixed;
      const plan = select => plans.find(p => p.id === select.value)?.name;
      const missing = !plan(target) || fixed && !plan(fallback);
      const invalid = !cooldown.checkValidity() || !Number.isInteger(config.CooldownSeconds);
      const fault = invalid ? "请填写 3～120 之间的整数秒。" :
        missing ? "请选择有效的目标和恢复计划。" : !names.length ? "请添加应用。" : "";
      summary.textContent = "任一应用运行时切到“" + (plan(target) || "待选择") +
        "”" + (config.Supply === "ac" ? "（仅插电时）" : config.Supply === "battery" ? "（仅使用电池时）" : "") +
        (config.Supply ? "，全部退出或不再满足供电条件 " : "，全部退出 ") + (cooldown.value || "—") + " 秒后" +
        (fixed ? "切换到“" + (plan(fallback) || "待选择") + "”" : "恢复上一个计划") + "。" + fault;
      const changed = [...new Set([...Object.keys(original), ...Object.keys(config)])]
        .some(k => JSON.stringify(config[k]) !== JSON.stringify(original[k]));
      mark(!!importedDraft || changed);
      create.disabled = !!importedDraft || planStatus !== "ready" || window.workspace.unknown();
      save.disabled = !!importedDraft || !!data.issue || !changed || invalid || (enabled.checked && (!!fault || create.disabled));
    }
    enabled.onchange = describe;
    grid.onchange = extra.oninput = extra.onchange = describe;
    drawNames();
    describe();
    if (data.issue) note("设置文件无法核对。请先在常规设置中确认重置。");
  }

  return {init, open};
})();

