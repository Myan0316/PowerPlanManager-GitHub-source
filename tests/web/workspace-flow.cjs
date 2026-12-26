// Chromium, local mock bridge. The scenario data below never ships with the app.
const assert = require("node:assert/strict");
const fs = require("node:fs");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const url = pathToFileURL(path.resolve(__dirname, "../../src/web/index.html")).href;
const out = process.env.PPM_BROWSER_OUTPUT;
if (!out) throw Error("Set PPM_BROWSER_OUTPUT to an external evidence directory");
fs.mkdirSync(out, {recursive: true});

function fixture() {
  const key = i => "00000000-0000-4000-8000-" + String(i).padStart(12,"0");
  const plan = (name, i) => ({name, id: key(i), active: i === 1,
    timeouts: {display: {ac: 600, dc: 180}, sleep: {ac: 1800, dc: 900}}});
  window.hardwareFixture = (gpu, cpu = 2) => {
    const time = Date.now();
    const metrics = [
      {target:"cpu.total", metric:"utilization", status:"available", value:cpu},
      {target:"system.power", metric:"power_source", status:"available", value:"ac"},
      {target:"cpu.package", metric:"temperature", status:"unavailable", value:null},
    ];
    return {base:3.2,gpu,expiresAt:time+5000,sensorSnapshot:{status:"available",observed_at_ms:time,metrics}};
  };
  const test = window.fixture = {
    plans: [plan("日常办公", 1), plan("工作室", 2), plan("渲染", 3)],
    preferences: {Mode: "Light", Accent: "Ocean", Workspace: "normal"},
    settings: {CloseAction: "exit", AutoSwitch: {Enabled: false, Processes: [], TargetPlan: null,
      Restore: "previous", RestorePlan: null, CooldownSeconds: 8, IntervalSeconds: 4}},
    copies: {}, writes: [], scans: [], samples: 0, pauses: 0, controls: [], reads: [], homeReads: 0,
    active: 1, overview: "ready", history: [], mark: false, previewDelay: 0,
    rules: [], ruleDrafts: [], draftSimulations: [], sequenceCalls: [], configReviews: [], stagedRuleRequests: [], stagedRules: false, stagedCandidate: [], stagedInspections: [], readinessChecks: [], recoveryChecks: [], archiveRequests: [], archives: [], draftMoves: [], draftRevision: 0, snapshots: Array.from({length: 26}, (_, i) => ({
      Name: ["关闭显示器时间", "睡眠时间", "最大处理器状态"][i] || "设置选项 " + (i + 1),
      GroupName: ["显示", "睡眠", "处理器"][i] || "其他设置", GroupId: key(15 + Math.min(i, 3)),
      SettingId: key(100 + i), AcValue: 20, DcValue: 10, Min: 0, Max: 100,
      Increment: 1, Choices: [], ReadOnlyReason: i === 25 ? "本机参数只读" : ""
    }))
  };
  const copy = value => structuredClone(value);
  const revision = () => test.draftRevision.toString(16).padStart(64,"0");
  const wait = ms => new Promise(resolve => setTimeout(resolve, ms));
  function activate(id, record = true) {
    const previous = test.plans.find(item => item.active).id;
    test.previous = record ? {from: id, to: previous} : null;
    for (const p of test.plans) p.active = p.id === id;
    return copy(test.plans);
  }
  window.pywebview = {api: {
    operation: async (action, values) => {
      if (action === "appearance") return {value: copy(test.preferences)};
      if (action === "setAppearance") {
        if (test.failTheme) throw Error("文件不可写");
        Object.assign(test.preferences, {Mode: values.mode, Accent: values.accent});
        return {value: copy(test.preferences)};
      }
      if (action === "snapshot") {
        if (test.compareCase && !values.hidden) throw Error("缺少隐藏项");
        const rows = copy(test.snapshots);
        if (test.compareCase && values.id === test.plans[1].id) {
          if (test.compareCase === "fail") return {value:{SettingsError:"读取超时"}};
          if (test.compareCase === "empty") return {value:{Settings:[]}};
          if (test.compareCase === "many") rows.forEach(s => s.AcValue++);
          if (test.compareCase === "missing-side") {
            rows[0].AcValue = null;
            rows[0].DcValue++;
            rows[1].DcValue = null;
          }
          if (test.compareCase === "three") {
            rows[0].DcValue++;
            rows[1].AcValue++;
            rows[1].DcValue++;
            rows.splice(2, 1);
          }
        }
        return {value: {PlanId:values.id, Settings: rows}};
      }
      if (action === "visibility") return {value:{records:{},entries:test.snapshots.map(s=>({
        ...copy(s),Key:s.GroupId+"/"+s.SettingId,Kind:"单项设置",Snapshot:{Kind:"DWord",Hidden:true}
      }))}};
      if (action === "diagnostics") return {value:Object.fromEntries(["a","lastwake","waketimers","requests"]
        .map(key=>[key,{lines:Array(28).fill("较长的诊断记录"),raw:"raw"}]))};
      if (action === "saveBatch") {
        await wait(40);
        let stopped = false;
        const items = values.items.map(({groupId, settingId, expected, target}) => {
          const row = test.snapshots.find(s => s.GroupId === groupId && s.SettingId === settingId);
          const failed = !stopped && test.failOn === row.Name;
          if (!stopped) test.writes.push(["save", row.Name, target.ac ?? expected.ac, target.dc ?? expected.dc]);
          const reply = {groupId, settingId};
          for (const [side, field] of [["ac","AcValue"], ["dc","DcValue"]]) {
            const before = expected[side], next = target[side] ?? before;
            if (!failed && !stopped) row[field] = next;
            reply[side] = {before, target:next, observed:row[field],
              state:before === next ? "unchanged" : failed ? "failed" : stopped ? "notAttempted" : "verified"};
          }
          stopped ||= failed;
          return reply;
        });
        if (test.copies[values.id] && items.some(item => [item.ac,item.dc].some(side => side.state === "verified")))
          test.copies[values.id].custom = true;
        return {value:{requestId:values.requestId,planId:values.id,status:stopped?"partial":"verified",items}};
      }
      if (action === "presets") return {value: [{Id:"quiet", Name:"清凉静音", BaseId:key(1),
        Scene:"静音", Summary:"限制峰值性能"}]};
      if (action === "previewPreset") return {value:{Token:"fixture-token", Summary:"限制峰值性能", Items:[
        {...copy(test.snapshots[2]), Category:"处理器", Selected:true, Ac:{Current:20,Target:15}, Dc:{Current:10,Target:10,Note:"保持基底"}}
      ]}};
      if (action === "createPreset") {
        if (test.failCreate) throw Error("已取消授权");
        test.writes.push(["create", values.activate]);
        const created = plan(values.name, test.plans.length + 1);
        test.plans.push(created);
        return {value: {Complete:true, Failed:[], Activated:false, PlanId:created.id, Name:created.name}};
      }
      throw Error("Unexpected operation " + action);
    },
    preferences: async () => ({settings: copy(test.settings), login: {state:"off",message:"登录启动未启用"}, tray:true,
      ruleSupplyCondition: test.liveSupplyCondition === true}),
    save_preference: async (field,value) => {
      if (field!=="CloseAction" || !["exit","tray"].includes(value)) throw Error("Unexpected preference");
      test.settings[field]=value;
      return copy(test.settings);
    },
    system_accent: async () => "#2563eb",
    list_online_preset_samples_locally: async () => [{
      id:"fixture",title:"固定来源样本",attribution:"作者 / 快照",values:["样本原值"],limitation:"仅参考",
      sources:["https://github.com/example/fixture/blob/frozen/README.md"],preview:true,
    }],
    preview_online_preset_sample_locally: async (id, supply) => {
      (test.samplePreviews ||= []).push([id,supply]);
      if (test.holdSample) await new Promise(resolve => { test.wakeSample = resolve; });
      return {status:"preview_only",supply,rows:[
        {name:"关闭显示器",before:120,after:300,unit:"s"}, {name:"进入睡眠",before:240,after:240,unit:"s"},
      ]};
    },
    preview_pasted_draft: async raw => ({status:"preview_only",plan_id:JSON.parse(raw).plan_id,
      supply:"ac",changes:[],issues:[]}),
    set_workspace: async value => { test.preferences.Workspace = value; },
    plan_overview: async () => {
      test.unknown = false;
      return {plans: test.overview === "failed" ? [] : copy(test.plans), status:test.overview,
        message: test.overview === "ready" ? "" : "无法读取系统返回值，详细原因请查看日志。".repeat(10)};
    },
    list_plans: async () => { test.unknown = false; return copy(test.plans); },
    mark_draft: value => { test.mark = value; },
    activate: async (id, expected) => {
      if (test.plans.find(p => p.active).id !== expected) throw Error("活动计划已变化");
      test.writes.push(["activate", id]);
      return activate(id);
    },
    home_status: async () => {
      ++test.homeReads;
      return {
        settings: copy(test.settings), status: {enabled: test.settings.AutoSwitch.Enabled, round: 8,
          target: test.settings.AutoSwitch.TargetPlan, ...test.runtime},
        summary: test.runtime?.paused ? "已暂停" : test.runtime?.engaged ? "game.exe 等 2 个应用 · 已自动切换" :
          test.settings.AutoSwitch.Enabled ? "正在等待 game.exe" : "自动切换已关闭",
        previous: test.previous, copies: copy(test.copies), unknown: test.unknown, history: test.history,
        ...(test.powerStatus !== undefined ? {powerStatus:copy(test.powerStatus)} : {})
      };
    },
    behavior: async () => ({settings: copy(test.settings), apps: [
      {name:"game.exe", title:"游戏"}, {name:"GAME.EXE", title:"另一个窗口"}
    ]}),
    check_processes: async names => { test.scans.push(names); return names.filter(n => n === "game.exe"); },
    preview_auto_rule: async draft => {
      test.scans.push(draft.Processes);
      const matched=draft.Processes.filter(n=>n==="game.exe");
      const base=test.plans.find(p=>p.active).id;
      if (draft.Supply === "ac" && test.liveSupplyCondition)
        return {status:"idle", reason:"no_match", states:[{matched_names:[],condition:{power_state:"not_met"}}]};
      return {status: draft.TargetPlan ? "switch" : "blocked",
        reason:draft.TargetPlan ? "highest_priority_match" : "target_missing",
        target:draft.TargetPlan,restore_target:draft.Restore==="plan" ? draft.RestorePlan : base,
        restore_basis:draft.Restore,cooldown_seconds:draft.CooldownSeconds,
        states:[{matched_names:matched}],simulated_enable:!draft.Enabled};
    },
    list_auto_rule_drafts:async()=>({interval_seconds:4,rules:copy(test.ruleDrafts),revision:revision(),
      ...(test.conditionCapability === undefined ? {} : {condition_preview_available:test.conditionCapability})}),
    save_auto_rule_draft:async(name,draft)=>{
      test.ruleDrafts.push({id:key(201+test.ruleDrafts.length),order:1+test.ruleDrafts.length,
        name,target:draft.TargetPlan,enabled:false,
        restore:draft.Restore,restore_plan:draft.RestorePlan,cooldown:draft.CooldownSeconds,
        matches:draft.Processes.map(value=>({kind:"name",value}))});
      test.draftRevision++;
      return {interval_seconds:draft.IntervalSeconds,rules:copy(test.ruleDrafts),revision:revision()};
    },
    move_auto_rule_draft:async(id,direction,expected)=>{
      test.draftMoves.push([id,direction,expected]);
      if(expected!==revision()) throw Error("草稿列表已变化，请重新查看后再调整顺序。");
      const start=test.ruleDrafts.findIndex(row=>row.id===id);
      const end=start+(direction==="up"?-1:1);
      const from=test.ruleDrafts[start], to=test.ruleDrafts[end];
      [from.order,to.order]=[to.order,from.order];
      [test.ruleDrafts[start],test.ruleDrafts[end]]=[to,from];
      test.draftRevision++;
      return {interval_seconds:4,rules:copy(test.ruleDrafts),revision:revision()};
    },
    preview_saved_auto_rule_drafts:async hypothetical=>{
      test.draftSimulations.push(hypothetical);
      if(hypothetical!==true) throw Error("Missing explicit hypothetical choice");
      const active=test.plans.find(p=>p.active).id;
      const [first,...rest]=test.ruleDrafts;
      if(!first) return {status:"idle",reason:"no_saved_drafts"};
      return {status:"switch",winner:first.id,target:first.target,restore_target:active,
        restore_basis:"previous",cooldown_seconds:first.cooldown,waiting:rest.map(row=>row.id),
        plan_names:Object.fromEntries(test.plans.map(p=>[p.id,p.name])),
        states:test.ruleDrafts.map(row=>({id:row.id,name:row.name,order:row.order,state:"matched",matched_names:["game.exe"]}))};
    },
    preview_saved_auto_rule_sequence:async(steps,expected,conditions)=>{
      test.sequenceCalls.push([copy(steps),expected,...(conditions===undefined?[]:[copy(conditions)])]);
      const scope={hypothetical:true,read_only:true};
      if(expected!==revision())return {...scope,status:"blocked",reason:"drafts_changed",steps:[]};
      if(test.sequenceBlocked)return {...scope,status:"blocked",reason:test.sequenceBlocked,steps:[]};
      const view={...copy(test.sequenceReply),...scope};
      if(test.sequenceDelay)return new Promise(resolve=>{test.releaseSequence=()=>resolve(view);});
      return view;
    },
    review_saved_auto_rule_configuration:async confirmed=>{
      test.configReviews.push(confirmed);
      if(confirmed!==true) throw Error("Missing explicit read-only review");
      const ready=!!test.configurationStageReady;
      return {status:ready?"review_ready":"blocked",reason:ready?null:"rule_blocked",read_only:true,
        activation_available:false,legacy_round_active:true,interval_seconds:4,
        stage_state:test.stagedRules?"already_staged":ready?"available":"blocked",
        stage_review_id:ready&&!test.stagedRules?"stage-review-fixture":undefined,
        rules:test.ruleDrafts.map((row,i)=>({...row,
          target_name:test.plans.find(p=>p.id===row.target)?.name,
          restore_name:null,
          findings:i===1&&!ready?["path_matching_unavailable","missing_restore"]:[]}))};
    },
    stage_saved_auto_rule_configuration:async reviewId=>{
      test.stagedRuleRequests.push(reviewId);
      if(reviewId!=="stage-review-fixture"||test.stagedRules) throw Error("Invalid staging receipt");
      test.stagedRules=true;
      test.stagedCandidate=copy(test.ruleDrafts);
      return {status:"staged",armed:false,activation_available:false,rule_count:test.ruleDrafts.length};
    },
    inspect_staged_auto_rule_configuration:async confirmed=>{
      test.stagedInspections.push(confirmed);
      if(confirmed!==true) throw Error("Missing explicit read of staged candidate");
      const scope={read_only:true,armed:false,activation_available:false};
      if(!test.stagedRules) return {...scope,snapshot_state:"not_staged"};
      return {...scope,snapshot_state:"saved",interval_seconds:4,archive_review_id:"archive-fixture",
        draft_relation:JSON.stringify(test.ruleDrafts)===JSON.stringify(test.stagedCandidate)?"same":"different",
        rules:test.stagedCandidate.map((row,i)=>({...row,
          target_name:test.stagedPlanMissing&&i===1?null:test.plans.find(p=>p.id===row.target)?.name,
          findings:test.stagedPlanMissing&&i===1?["missing_target"]:[]}))};
    },
    archive_staged_auto_rule_configuration:async token=>{
      test.archiveRequests.push(token);
      if(token!=="archive-fixture"||!test.stagedRules) throw Error("Invalid archive receipt");
      if(!test.confirmArchive) return {status:"cancelled",activation_available:false};
      test.archives.push(copy(test.stagedCandidate));
      test.stagedRules=false;
      test.stagedCandidate=[];
      return {status:"archived",archive_name:"archived-auto-rules-fixture.json",activation_available:false};
    },
    review_multi_rule_runtime_readiness:async confirmed=>{
      test.readinessChecks.push(confirmed);
      if(confirmed!==true) throw Error("Missing explicit readiness inspection");
      return {status:"blocked",read_only:true,armed:false,activation_available:false,session_lease:"desktop_held",
        candidate:"verified_snapshot",candidate_count:test.stagedCandidate.length,journal:"invalid_provenance",
        legacy:"round_active",blockers:["runtime_not_connected",
          "journal_not_connected","journal_provenance_unverified","legacy_round_active"]};
    },
    review_rule_recovery_locally:async (...args)=>{
      test.recoveryChecks.push(args);
      if(args.length || test.recoveryState==="rejected") throw Error("private recovery error");
      const view={
        status:test.recoveryState || "unverified_history",read_only:true,
        acknowledgement_available:false,activation_available:false,provenance:"unverified",
        current_plan:{id:key(1),name:"本机当前 <计划>"},
        history:{state:"confirmed",expected_plan_id:key(2),target_plan_id:key(1),recorded_observed_plan_id:key(1)},
        comparison:"matches_target",historical_outcome:"unverified",
      };
      if(test.recoveryState) return {...view,current_plan:null,history:null,comparison:"unavailable",historical_outcome:null};
      return view;
    },
    preview_processes: async (existing, incoming) => {
      const names = [...new Set([...existing,...incoming.map(name=>name.toLowerCase())])];
      const added = names.filter(name=>!existing.includes(name));
      return {invalid:[],added,duplicates:incoming.length-added.length,merge:{names,overflow:0}};
    },
    save_behavior: async (value, choice, round) => {
      if (test.failRule) throw Error("设置文件不可写");
      test.rules.push([copy(value), choice, round]);
      test.settings = {...test.settings,...copy(value)};
      test.runtime = {};
      return copy(test.settings);
    },
    switch_control: async (action, choice, round) => {
      test.controls.push([action, choice, round]);
      test.runtime = {paused: action === "pause"};
      return "已按选择处理。";
    },
    preview_scenario: async preset => {
      test.reads.push(preset);
      await wait(test.previewDelay);
      const found = Object.entries(test.copies).find(([, item]) => item.preset === preset);
      const choice = found && test.plans.find(p => p.id === found[0]);
      const unsupported = preset === "battery";
      const impact = {complete:true, rows:[
        {Kind:"display_off", Name:"显示器", Side:"Ac", Current:900, Target:300, Changed:true},
        {Kind:"sleep_after", Name:"睡眠", Side:"Dc", Current:900, Target:600, Changed:true, Inherited:true},
      ]};
      return {
        preset, title: {quiet:"安静办公",performance:"游戏与渲染",overnight:"挂机下载",battery:"外出省电"}[preset],
        token: preset, base:test.plans[0].id, baseOptions:[test.plans[0]], principal:[], baseName:"日常办公", newName:"清凉静音", previousName:"日常办公",
        powerStatus: {source:"ac", battery_present:true}, impact,
        options: found ? [{...choice, kind:found[1].custom ? "custom" : "verified", stamp:"ok", impact}] : [],
        default: found ? (found[1].custom ? "" : found[0]) : unsupported ? "" : "new",
        create: !unsupported && (!found || found[1].custom),
        items: [], summary:"保留基底，使用测试预设。", targets: [{Ac:99, Name:"限制最高频率"}], skipped: [{name:"无线网卡",reason:"本机不可用"}],
        unavailable: unsupported ? "本机未检测到电池，离电参数无法生效。" : ""
      };
    },
    apply_scenario: async (preset, token, choice) => {
      if (preset !== token) throw Error("错误的预览");
      if (test.staleScenario) throw Error("电源设置已变化，请重新预览。");
      test.writes.push(["scenario", preset, choice]);
      if (test.unconfirmedScenario) return {Unconfirmed:true, Complete:false, Activated:false};
      if (test.holdScenario) await new Promise(resolve => { test.releaseScenario = resolve; });
      else await wait(70);
      if (test.partial) return {Complete:false, Name:"清凉静音", Failed:[{Name:"限制最高频率",Side:"Ac",Error:"权限不足"}]};
      const p = choice === "new" ? plan("清凉静音", test.plans.length + 1) : test.plans.find(p => p.id === choice);
      if (choice === "new") {
        test.plans.push(p);
        test.copies[p.id] = {preset, custom:false};
      }
      activate(p.id);
      return {PlanId:p.id, Complete:true, Activated:true, Name:p.name};
    },
    restore_previous: async (from, to) => { test.writes.push(["restore", from, to]); return activate(to, false); },
    begin_hardware: async () => 1,
    hardware_status: async () => {
      test.samples++;
      return window.hardwareFixture([{name:"GPU",usage:12,temperature:48}]);
    },
    pause_hardware: async () => { test.pauses++; }
  }};
}

function inspectFrame() {
  const issues = [];
  if (document.body.scrollHeight > innerHeight + 1 || document.body.scrollWidth > innerWidth + 1 ||
      document.documentElement.scrollHeight > innerHeight + 1 || document.documentElement.scrollWidth > innerWidth + 1) {
    issues.push("page scrolling");
  }
  const shown = el => el && el.getClientRects().length && !el.closest("[hidden]");
  // The short-window CSS deliberately scrolls these two panels, not the page.
  // Prove each control is reachable in its real scroll region before checking occlusion.
  const canScroll = area => area && area.scrollHeight > area.clientHeight + 1 &&
    /^(auto|scroll)$/.test(getComputedStyle(area).overflowY);
  const check = el => {
    if (!shown(el)) return;
    const area = el.closest("#scenarios, #pro-view article, .workspace-page");
    const scroll = canScroll(area);
    const original = scroll ? area.scrollTop : 0;
    try {
      if (scroll) {
        const item = el.getBoundingClientRect();
        const box = area.getBoundingClientRect();
        area.scrollTop += (item.top + item.height / 2) - (box.top + box.height / 2);
      }
      const r = el.getBoundingClientRect();
      if (r.x < -1 || r.y < -1 || r.right > innerWidth + 1 || r.bottom > innerHeight + 1 || r.height < 1 || r.width < 1) {
        issues.push("outside " + (el.id || el.dataset.preset || el.className || el.tagName));
      }
      const hit = document.elementFromPoint(r.x + r.width/2, r.y + r.height/2);
      if (!el.contains(hit) && hit !== el) issues.push("covered " + (el.id || el.className || el.tagName) + " by " + hit?.id);
    } finally {
      if (scroll) area.scrollTop = original;
    }
  };
  const panel = document.querySelector("#panel");
  const modal = document.querySelector("#draft-review[open],#finish-rule[open],#management[open]");
  const settings = document.querySelector("#settings[open]");
  if (modal) {
    modal.querySelectorAll("button").forEach(check);
    const heading = modal.querySelector("h2");
    if (heading.getBoundingClientRect().height < 19) issues.push("dialog title clipped");
    if (modal.querySelector("#finish-description")?.clientHeight < 22) issues.push("decision hidden");
    if (modal.scrollWidth > modal.clientWidth + 1 || modal.scrollHeight > modal.clientHeight + 1) {
      issues.push(modal.id + " overflow");
    }
    const changes = modal.querySelector("#draft-changes");
    if (changes && changes.clientHeight < 50) issues.push("insufficient space for change list " + changes.clientHeight);
  } else if (settings) {
    settings.querySelectorAll(":scope > .section button").forEach(check);
    if (settings.scrollWidth > settings.clientWidth + 1 || settings.scrollHeight > settings.clientHeight + 1)
      issues.push("settings dialog overflow");
    for (const area of settings.querySelectorAll("#preferences,#settings-nav")) {
      if (shown(area) && area.scrollWidth > area.clientWidth + 1) issues.push(area.id + " horizontal overflow");
    }
  } else if (panel.open) {
    panel.querySelectorAll(".section button, #search, #save-all, #save-setting, #visibility, #refresh-settings, .sticky-actions button, .step-nav button, #vis-detail button, .pager button").forEach(check);
    if (panel.scrollWidth > panel.clientWidth + 1 || panel.scrollHeight > panel.clientHeight + 1) issues.push("dialog overflow");
  } else {
    document.querySelectorAll("header button,#current button,#automation button,#verify,#scenarios button,#scenario-selection button,#scenario-preview button,article button:not(#management button),#back-to-plan,.tools button").forEach(check);
    for (const node of document.querySelectorAll("#current,#automation,#normal-view,#pro-view,article,#scenarios,.plan-actions,.mode-switch,.utility,#scenario-preview")) {
      const allowedVertical = node.matches("#scenarios, #pro-view article") && canScroll(node);
      if (shown(node) && ((!allowedVertical && node.scrollHeight > node.clientHeight + 1) ||
                             node.scrollWidth > node.clientWidth + 1)) {
        issues.push((node.id || node.tagName) + " overflow " + (node.scrollWidth-node.clientWidth) + "x" + (node.scrollHeight-node.clientHeight));
      }
    }
    const active = document.querySelector("#active-plan");
    if (!active.getBoundingClientRect().width) issues.push("active plan hidden");
  }
  return [...new Set(issues)];
}

function geometry(scale) {
  const cases = [];
  const entry = (kind, w, h) => {
    const supported = w / scale >= 380 && h / scale >= (w / scale >= 620 ? 340 : 400);
    cases.push({kind, scale, w, h, supported, width:Math.floor(w / scale) - 16, height:Math.floor(h / scale) - 39});
  };
  for (const [name,w,h] of [["Compact",800,560],["Standard",940,620],["Large",1200,800]]) {
    entry(name, Math.min(1920, w * scale), Math.min(1040, h * scale));
  }
  for (const [w,h] of [[1920,1040],[2560,1400]]) {
    for (const [part,names] of [[2,["left","right"]],[3,["leftThird","middleThird","rightThird"]],
      [1.5,["leftWide","rightWide"]]]) for (const name of names) entry(w+"-"+name, Math.floor(w/part), h);
    for (const name of ["topLeft","topRight","bottomLeft","bottomRight"]) entry(w+"-"+name, w/2, h/2);
  }
  return cases;
}

(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY ? {executablePath:process.env.PPM_CHROMIUM_BINARY} : {channel:"chrome"};
  const browser = await chromium.launch({...launch,headless:true});
  const report = {version:browser.version(), checks:[], errors:[], layout:[], failures:[]};
  const dismissNext = new WeakSet();
  const testPage = async (density = 1, smokeOnly = false) => {
    const page = await browser.newPage({viewport:{width:924,height:581}, deviceScaleFactor:density});
    page.setDefaultTimeout(4000);
    page.on("pageerror", e => report.errors.push(e.stack));
    page.on("dialog", d => dismissNext.delete(page) ? d.dismiss() : d.accept());
    if (smokeOnly) {
      // Mirror the packaged hidden startup bridge. The full dashboard must
      // boot and refresh with no PlanApi, policy state or generic writer.
      await page.addInitScript({content:`(${fixture.toString()})(); (() => {
        const original = window.pywebview.api;
        window.fixture.smokeReads = 0;
        window.pywebview.api = {
          operation: async (action, values) => {
            if (action !== "appearance" || !values || Object.keys(values).length) throw Error("Read-only smoke");
            return original.operation(action, values);
          },
          system_accent: original.system_accent,
          plan_overview: async () => {
            ++window.fixture.smokeReads;
            return original.plan_overview();
          },
        };
      })();`});
    } else await page.addInitScript(fixture);
    await page.goto(url);
    await page.waitForFunction(() => document.querySelector("#plans").dataset.status === "ready" && !busy);
    return page;
  };
  try {
    const supplyPage = await testPage();
    try {
      await supplyPage.setViewportSize({width:364,height:460});
      await supplyPage.evaluate(() => {
        fixture.liveSupplyCondition = true;
        Object.assign(fixture.settings.AutoSwitch,{Processes:["game.exe"],TargetPlan:fixture.plans[1].id});
      });
      await supplyPage.locator("#settings-button").click();
      const settings = supplyPage.locator("#settings");
      await settings.locator('#settings-nav [data-tab="rules"]').click();
      const supply = settings.locator("#rule-supply-condition");
      assert.equal(await supply.inputValue(),"any");
      await supply.selectOption("ac");
      await supplyPage.locator("#check-processes").click();
      await settings.getByText("当前供电不满足所选条件。",{exact:true}).waitFor();
      assert.deepEqual(await supplyPage.evaluate(() => [fixture.rules,fixture.writes]),[[],[]]);
      await supplyPage.locator("#rule-enabled").click();
      await supplyPage.locator("#rule-save").click();
      await supplyPage.waitForFunction(() => fixture.rules.length === 1 && !busy && !working);
      assert.equal(await supplyPage.evaluate(() => fixture.rules[0][0].AutoSwitch.Supply),"ac");
      assert.equal(await supplyPage.evaluate(() => fixture.rules[0][0].AutoSwitch.Enabled),true);
    } finally {
      await supplyPage.close();
    }
    report.checks.push("optional supply rule selects, previews without writing and saves explicit live constraint at narrow width");

    const samples = await testPage();
    try {
      const network = [];
      samples.on("request", request => { if (/^https?:/.test(request.url())) network.push(request.url()); });
      await samples.setViewportSize({width:420,height:460});
      await samples.locator("#mode-pro").click();
      await samples.locator('#workspace-nav [data-workspace="plans"]').click();
      if (await samples.locator("#browse-plans").isVisible()) await samples.locator("#browse-plans").click();
      await samples.getByRole("button", {name:"从预设创建",exact:true}).click();
      const fold = samples.getByText("网上配置样本（只读）", {exact:true});
      await fold.click();
      const source = samples.getByRole("textbox",{name:"固定来源样本 来源 1"});
      assert.equal(await source.inputValue(),"https://github.com/example/fixture/blob/frozen/README.md");
      await samples.getByRole("button",{name:"复制来源地址 1"}).click();
      await samples.getByText(/已复制来源地址|已选中地址/).waitFor();
      const show = samples.getByRole("button",{name:"预览本机差异（不应用）"});
      assert.equal(await show.isDisabled(),true);
      await samples.getByLabel("预览供电侧").selectOption("dc");
      await show.click();
      await samples.getByText("关闭显示器：120 秒 → 300 秒",{exact:true}).waitFor();
      assert.equal(await samples.getByText("进入睡眠：240 秒 → 240 秒",{exact:true}).count(),1);
      assert.deepEqual(await samples.evaluate(() => [fixture.samplePreviews, fixture.writes]),
        [[["fixture","dc"]],[]]);
      await samples.evaluate(() => { fixture.holdSample = true; });
      await show.click();
      await samples.waitForFunction(() => !!fixture.wakeSample);
      await samples.evaluate(() => {
        window.desktopEvent({type:"visibility",visible:false});
        window.desktopEvent({type:"visibility",visible:true});
        fixture.wakeSample();
      });
      await show.waitFor();
      assert.equal(await samples.getByText("关闭显示器：120 秒 → 300 秒",{exact:true}).count(),0);
      assert.deepEqual(network, []);
      assert.deepEqual(await samples.evaluate(() => fixture.writes),[]);
    } finally {
      await samples.close();
    }
    report.checks.push("pinned sample disclosure copies source without fetching and previews a single side with no writes");

    // Use actual browser input: locator visibility alone does not catch a
    // zero-height scrollport that leaves parameter controls behind the pager.
    for (const [width,height,compact] of [[364,361,true],[604,301,true],[420,460,false],[924,581,false]]) {
      const page = await testPage();
      await page.setViewportSize({width,height});
      await page.locator("#mode-pro").click();
      await page.locator('#workspace-nav [data-workspace="overview"]').click();
      await page.getByRole("button",{name:/按任务操作/}).click();
      await page.locator("#task-open-editor").click();
      const editor = page.locator("#editor-view");
      const rows = page.locator("#setting-list");
      const first = rows.locator(".parameter-row").first();
      const label = first.locator(".parameter-name");
      const next = page.locator("#setting-pages").getByRole("button",{name:"下一页"});
      const save = page.locator("#save-all");
      const pointer = async locator => {
        const target = await locator.evaluate(n => {
          const r = n.getBoundingClientRect();
          const x = r.x + r.width / 2, y = r.y + r.height / 2;
          return {x,y,hit:n.contains(document.elementFromPoint(x,y))};
        });
        assert.ok(target.hit, `pointer misses ${locator} at ${width}×${height}: ${target.x},${target.y}`);
        return target;
      };
      const clickAt = async locator => {
        const {x,y} = await pointer(locator);
        await page.mouse.click(x,y);
      };
      const wheelEditor = async () => {
        // Scroll over a visible bit of the header, filters, pager or footer,
        // not over the nested row list, which has its own scroll position.
        const point = await editor.evaluate(async n => {
          await Promise.allSettled(n.getAnimations().map(a => a.finished));
          const r = n.getBoundingClientRect(), x = r.left + r.width / 2;
          for (let y = r.top + 4; y < r.bottom - 3; y += 3) {
            const hit = document.elementFromPoint(x,y);
            if (hit?.closest(".editor-head,.editor-filters,#setting-pages,.editor-actions")) return {x,y};
          }
          return null;
        });
        assert.ok(point,`editor chrome is not exposed at ${width}×${height}`);
        await page.mouse.move(point.x,point.y);
        await page.evaluate(() => new Promise(resolve => requestAnimationFrame(() => requestAnimationFrame(resolve))));
        // Chromium may latch the first wheel event onto the preceding scroll
        // region after keyboard paging. Retarget a second gesture if necessary.
        await page.mouse.wheel(0,600);
        const atEnd = () => {
          const n = el("editor-view");
          return n.scrollTop >= n.scrollHeight - n.clientHeight - 1;
        };
        try {
          await page.waitForFunction(atEnd, null, {timeout:500});
        } catch (error) {
          if (error.name !== "TimeoutError") throw error;
          await page.mouse.move(point.x+2,point.y);
          await page.mouse.wheel(0,600);
          await page.waitForFunction(atEnd);
        }
      };
      const checkFocus = async locator => {
        assert.equal(await locator.evaluate(n=>n===document.activeElement && n.matches(":focus-visible")),true);
        await pointer(locator);
      };
      await label.waitFor();
      assert.match(await label.textContent(), /关闭显示器时间/);
      const rowHeight = (await first.boundingBox()).height;
      assert.ok(await rows.evaluate(n=>n.clientHeight) >= rowHeight,
        `first row does not fit in the list at ${width}×${height}`);
      if (compact) {
        await clickAt(label);
        assert.equal(await label.getAttribute("aria-expanded"),"true");
        await page.keyboard.press("Tab");
        const input = first.locator("[data-side=ac]");
        await checkFocus(input);
        await page.keyboard.press("Shift+Tab");
        await checkFocus(label);
        await page.keyboard.press("Enter");
        assert.equal(await label.getAttribute("aria-expanded"),"false");
        await checkFocus(label);
        // Scroll over the editor (outside its nested row list) with a real wheel.
        const before = await editor.evaluate(n=>n.scrollTop);
        await wheelEditor();
        await page.waitForFunction(prior => el("editor-view").scrollTop > prior, before);
        await clickAt(next);
        await page.locator("#setting-pages").getByText("2 / 3").waitFor();
        assert.match(await label.textContent(), /设置选项 11/);
        assert.equal(await rows.evaluate(n=>n===document.activeElement && n.scrollTop===0),true);
        await page.keyboard.press("Tab");
        await checkFocus(label);
        await page.keyboard.press("Tab");
        const secondPageInput = first.locator("[data-side=ac]");
        await checkFocus(secondPageInput);
        await page.keyboard.press("Control+a");
        await page.keyboard.type("31");
        assert.equal(await save.isEnabled(),true);
        await wheelEditor();
        await clickAt(save);
        await page.locator("#draft-review[open]").waitFor();
        assert.match(await page.locator("#draft-changes").textContent(),/设置选项 11.*31/);
        assert.deepEqual(await page.evaluate(()=>fixture.writes),[]);
        await page.locator("#cancel-drafts").click();
        await pointer(save);
        const reopen = async () => {
          await page.locator('#workspace-nav [data-workspace="overview"]').click();
          await page.getByRole("button",{name:/按任务操作/}).click();
          await page.locator("#task-open-editor").click();
          await page.waitForFunction(()=>!el("setting-list").hasAttribute("aria-busy"));
        };
        await reopen();
        await checkFocus(secondPageInput);
        assert.equal(await secondPageInput.inputValue(),"31");
        await page.keyboard.press("Control+f");
        await checkFocus(page.locator("#search"));
        await wheelEditor();
        await page.waitForFunction(()=>document.activeElement.getBoundingClientRect().bottom <
          el("editor-view").getBoundingClientRect().top);
        await reopen();
        await checkFocus(page.locator("#search"));
      } else {
        assert.equal(await editor.evaluate(n=>getComputedStyle(n).overflowY),"visible");
        await pointer(label);
        await pointer(next);
        await pointer(save);
      }
      await page.close();
    }
    report.checks.push("advanced parameters: real pointer, wheel, keyboard focus, paging and draft review in compact windows; standard actions stay fixed");

    const smoke = await testPage(1, true);
    assert.equal(await smoke.evaluate(() => fixture.smokeReads), 1);
    const refreshStarted = await smoke.evaluate(() => {
      const button = document.querySelector("#refresh");
      button.click();
      return busy === true && document.querySelector("#plans").dataset.status === "loading";
    });
    assert.equal(refreshStarted, true);
    await smoke.waitForFunction(() => fixture.smokeReads === 2 &&
        document.querySelector("#plans").dataset.status === "ready" && !busy);
    assert.equal(await smoke.locator("#active-plan").textContent(), "日常办公");
    await smoke.locator("#live-plan").focus();
    await smoke.keyboard.press("Enter");
    const smokeDetails = smoke.getByRole("dialog", {name:"当前计划与自动切换"});
    await smokeDetails.getByText("自动切换状态待核对", {exact:true}).waitFor();
    assert.equal(await smokeDetails.getByText("自动切换已关闭", {exact:true}).count(),0);
    await smoke.keyboard.press("Escape");
    await smoke.waitForFunction(() => !el("panel").open && document.activeElement === el("live-plan"));
    assert.equal(await smoke.evaluate(() => fixture.smokeReads), 2);
    assert.deepEqual(await smoke.evaluate(() => fixture.writes), []);
    await smoke.close();
    report.checks.push("packaged hidden read-only bridge supports dashboard boot and a fresh refresh");

    const switching = await testPage();
    try {
      await switching.setViewportSize({width:1080,height:760});
      await switching.emulateMedia({reducedMotion:"no-preference",forcedColors:"none"});
      await switching.click("#mode-pro");
      await switching.click("#workspace-nav [data-workspace=plans]");
      await switching.locator("#plans button").nth(1).click();
      const actions = switching.locator(".plan-primary-actions");
      const editor = actions.locator("[data-tool=advanced]");
      const initial = await editor.boundingBox();
      await switching.click("#activate");
      await switching.waitForFunction(() => el("activate").hidden && !busy);
      await actions.evaluate(node => Promise.all(node.getAnimations().map(a => a.finished)));
      const final = await editor.boundingBox();
      assert.ok(final.width > initial.width && final.x < initial.x);
      assert.equal(final.x, (await actions.boundingBox()).x);
      assert.equal(final.x + final.width, initial.x + initial.width);
      assert.equal(await switching.locator("#message").textContent(), "");
      assert.equal(await switching.locator("#state").textContent(), "");
    } finally {
      await switching.close();
    }

    const motion = await testPage();
    try {
      await motion.setViewportSize({width:364,height:361});
      const card = motion.locator("#scenarios [data-preset=quiet]");
      const panel = motion.locator("#panel");
      const planButton = motion.locator("#live-plan");
      for (const [reducedMotion, forcedColors] of [
        ["no-preference", "none"], ["reduce", "none"], ["no-preference", "active"],
      ]) {
        const enabled = reducedMotion === "no-preference" && forcedColors === "none";
        await motion.emulateMedia({reducedMotion,forcedColors});
        await card.hover();
        const style = await card.evaluate(node => {
          const css = getComputedStyle(node);
          return [css.transitionProperty,css.transitionDuration.split(",")[0]];
        });
        assert.deepEqual(style,enabled ? ["background-color, border-color","0.14s"] : ["none","0s"]);
        const before = await card.boundingBox();
        await card.focus();
        await motion.keyboard.press("Enter");
        assert.equal(await card.getAttribute("aria-pressed"),"true");
        await motion.locator("#scenario-preview").waitFor({state:"visible"});
        assert.equal(await motion.locator("#preview-title").evaluate(n => n === document.activeElement),true);
        await motion.keyboard.press("Escape");
        assert.equal(await motion.locator("#scenario-preview").isHidden(),true);
        assert.deepEqual(await card.boundingBox(),before);
        if (forcedColors === "active") {
          assert.deepEqual(await card.evaluate(node => {
            const css = getComputedStyle(node);
            return [css.outlineStyle,css.outlineWidth];
          }),["dashed","3px"]);
        }
        await planButton.focus();
        await motion.keyboard.press("Enter");
        assert.deepEqual(await panel.evaluate(node => {
          const css = getComputedStyle(node);
          return [node.open,node.contains(document.activeElement),css.animationName,css.animationDuration,css.animationIterationCount];
        }),[true,true,enabled ? "ppm-dialog-enter" : "none",enabled ? "0.21s" : "0s","1"]);
        await motion.keyboard.press("Escape");
        await motion.waitForFunction(() => !el("panel").open && document.activeElement === el("live-plan"));
      }
      await motion.waitForFunction(() => fixture.reads.length === 3);
      assert.deepEqual(await motion.evaluate(() => fixture.writes),[]);
      await motion.evaluate(() => { fixture.reads = []; });
      await motion.emulateMedia({reducedMotion:"no-preference",forcedColors:"none"});
      await motion.locator("#mode-pro").focus();
      await motion.keyboard.press("Enter");
      await motion.locator("#pro-overview").waitFor();
      assert.equal(await motion.locator("#mode-pro").getAttribute("aria-pressed"),"true");
      for (const selector of ["#mode-pro","#workspace-nav button[aria-current=page]","#pro-overview .professional-feature"]) {
        assert.equal(await motion.locator(selector).first().evaluate(node => getComputedStyle(node).transitionDuration.split(",")[0]),"0.14s");
      }
      await motion.locator('#pro-overview [data-workspace=tasks]').click();
      const task = motion.locator("#pro-tasks [data-task-tool=compare]");
      await task.waitFor();
      assert.equal(await task.evaluate(node => getComputedStyle(node).transitionDuration.split(",")[0]),"0.14s");
      assert.deepEqual(await motion.evaluate(() => [fixture.reads,fixture.writes,fixture.samples]),[[],[],0]);
      const routeState = () => motion.evaluate(() => ({
        screen:document.documentElement.dataset.screen,
        marked:[...document.querySelectorAll(".workspace-route-entering")].map(node => node.id),
        focus:document.activeElement.id,
      }));
      assert.deepEqual(await routeState(),{screen:"tasks",marked:["pro-tasks"],focus:"pro-tasks-title"});
      assert.equal(await motion.locator("#pro-tasks").evaluate(node => getComputedStyle(node).animationDuration),"0.14s");
      // Prove that a refresh cannot restart or replace the current entrance.
      assert.equal(await motion.evaluate(async () => {
        const page = el("pro-tasks");
        const onPage = () => page.getAnimations().find(a => a.animationName === "ppm-local-panel-enter");
        if (onPage()) await onPage().finished;
        await workspace.sync();
        workspace.renderStatus();
        return onPage() === undefined && !page.hidden;
      }),true);
      const rapid = await motion.evaluate(() => {
        const route = name => el("workspace-nav").querySelector('[data-workspace="' + name + '"]');
        route("rules").click();
        route("processes").click();
        route("overview").click();
        return {
          pages:[...document.querySelectorAll(".workspace-route-entering")].map(node => node.id),
          focus:document.activeElement.id,
          current:route("overview").getAttribute("aria-current"),
          oldHidden:el("pro-tasks").hidden && el("pro-rules").hidden && el("pro-processes").hidden,
        };
      });
      assert.deepEqual(rapid,{pages:["pro-overview"],focus:"pro-overview-title",current:"page",oldHidden:true});
      for (const [reducedMotion, forcedColors] of [["reduce","none"],["no-preference","active"]]) {
        await motion.emulateMedia({reducedMotion,forcedColors});
        await motion.waitForFunction(() => !document.querySelector(".workspace-route-entering"));
        await motion.locator("#mode-normal").focus();
        await motion.keyboard.press("Enter");
        assert.equal(await motion.locator("#mode-normal").getAttribute("aria-pressed"),"true");
        assert.equal(await motion.locator("#normal-view").isVisible(),true);
        assert.deepEqual((await routeState()).marked,[]);
        await motion.locator("#mode-pro").focus();
        await motion.keyboard.press("Enter");
        await motion.locator("#pro-overview").waitFor();
        assert.deepEqual((await routeState()).marked,[]);
      }
      await motion.emulateMedia({reducedMotion:"no-preference",forcedColors:"none"});
      assert.deepEqual((await routeState()).marked,[]);
      await motion.locator("#mode-normal").focus();
      await motion.keyboard.press("Enter");
      assert.equal(await motion.locator("#mode-normal").getAttribute("aria-pressed"),"true");
      assert.deepEqual((await routeState()).marked,["normal-view"]);
      assert.deepEqual(await motion.evaluate(() => [fixture.reads,fixture.writes,fixture.samples]),[[],[],0]);
      await motion.locator("#mode-pro").click();
      await motion.locator("#show-monitor").focus();
      await motion.keyboard.press("Enter");
      await motion.waitForFunction(() => fixture.samples > 0);
      const monitorExit = await motion.evaluate(() => {
        const pauses = fixture.pauses, samples = fixture.samples;
        el("workspace-nav").querySelector('[data-workspace=overview]').click();
        return [el("monitor-view").hidden,!workspace.monitorVisible(),fixture.pauses-pauses,fixture.samples-samples];
      });
      assert.deepEqual(monitorExit,[true,true,1,0]);

      await motion.locator("#settings-button").click();
      await motion.locator('#settings-nav [data-tab=rules]').click();
      const ruleSwitch = motion.getByRole("switch",{name:"启用自动切换"});
      const add = motion.getByRole("button",{name:"添加应用",exact:true});
      const appMenu = motion.locator("#preferences .app-menu");
      const dropdown = motion.locator("#rule-target-plan");
      const summary = motion.locator("#preferences summary").getByText("冷却时间与检查间隔",{exact:true});
      const disclosure = summary.locator("..");
      await motion.evaluate(() => {
        fixture.disclosureStarts = 0;
        document.addEventListener("animationstart", e => {
          if (e.target.matches?.("details.workspace-details-entering") && e.animationName === "ppm-local-panel-enter") {
            fixture.disclosureStarts++;
          }
        });
      });
      for (const [reducedMotion,forcedColors] of [
        ["no-preference","none"], ["reduce","none"], ["no-preference","active"],
      ]) {
        const enabled = reducedMotion === "no-preference" && forcedColors === "none";
        await motion.emulateMedia({reducedMotion,forcedColors});
        await ruleSwitch.focus();
        await motion.keyboard.press("Space");
        assert.equal(await ruleSwitch.isChecked(),true);
        const style = await ruleSwitch.evaluate(node => {
          const css = getComputedStyle(node);
          const thumb = getComputedStyle(node,"::before");
          return [css.appearance,css.transitionDuration.split(",")[0],thumb.transitionDuration.split(",")[0]];
        });
        assert.deepEqual(style,[forcedColors === "active" ? "auto" : "none",enabled ? "0.14s" : "0s",enabled ? "0.14s" : "0s"]);
        if (forcedColors === "active") {
          assert.equal(await ruleSwitch.evaluate(n => getComputedStyle(n,"::before").display),"none");
        } else {
          await motion.waitForFunction(() => new DOMMatrix(getComputedStyle(el("rule-enabled"),"::before").transform).m41 === 17);
        }
        await motion.keyboard.press("Space");
        assert.equal(await ruleSwitch.isChecked(),false);
        await dropdown.focus();
        assert.equal(await dropdown.evaluate(n => getComputedStyle(n).transitionDuration.split(",")[0]),enabled ? "0.14s" : "0s");
        if (await dropdown.evaluate(n => getComputedStyle(n).appearance === "base-select")) {
          // Chromium's native customizable picker opens before choosing. No
          // app-level input emulation or implicit commit while navigating.
          await motion.keyboard.press("ArrowDown");
          await motion.waitForFunction(() => el("rule-target-plan").matches(":open"));
          assert.equal(await dropdown.evaluate(n => n.selectedIndex),0);
          await motion.keyboard.press("ArrowDown");
          await motion.keyboard.press("Enter");
          await motion.waitForFunction(() => !el("rule-target-plan").matches(":open"));
          assert.equal(await dropdown.evaluate(n => n.selectedIndex),1);
          await dropdown.focus();
          await motion.keyboard.press("ArrowDown");
          await motion.waitForFunction(() => el("rule-target-plan").matches(":open"));
          await motion.keyboard.press("Home");
          await motion.keyboard.press("Enter");
          await motion.waitForFunction(() => !el("rule-target-plan").matches(":open"));
          assert.equal(await dropdown.evaluate(n => n.selectedIndex),0);
        } else {
          await motion.keyboard.press("ArrowDown");
          assert.equal(await dropdown.evaluate(n => n.selectedIndex),1);
          await motion.keyboard.press("Home");
          assert.equal(await dropdown.evaluate(n => n.selectedIndex),0);
        }
        const beforeDisclosure = await motion.evaluate(() => fixture.disclosureStarts);
        await summary.focus();
        await motion.keyboard.press("Enter");
        assert.equal(await disclosure.evaluate(node => node.open),true);
        if (enabled) await motion.waitForFunction(before => fixture.disclosureStarts === before + 1,beforeDisclosure);
        else assert.equal(await disclosure.evaluate(node => getComputedStyle(node).animationName),"none");
        await motion.keyboard.press("Enter");
        assert.equal(await disclosure.evaluate(node => node.open),false);
        assert.equal(await summary.evaluate(node => node === document.activeElement),true);
        await add.focus();
        await motion.keyboard.press("Enter");
        assert.equal(await add.getAttribute("aria-expanded"),"true");
        assert.equal(await appMenu.isVisible(),true);
        assert.equal(await appMenu.evaluate(n => getComputedStyle(n).animationName),enabled ? "ppm-local-panel-enter" : "none");
        await motion.keyboard.press("Enter");
        assert.equal(await add.getAttribute("aria-expanded"),"false");
        assert.equal(await appMenu.isHidden(),true);
        assert.equal(await add.evaluate(node => node === document.activeElement),true);
      }
      assert.deepEqual(await motion.evaluate(() => [fixture.reads,fixture.writes,fixture.scans]),[[],[],[]]);
      await motion.emulateMedia({reducedMotion:"no-preference",forcedColors:"none"});
      await motion.locator("#settings-close").click();
      await motion.locator("#mode-normal").click();
      await motion.locator("#scenarios [data-preset=quiet]").click();
      const skipped = motion.locator("#preview-impact summary").getByText(/本机有.*项不完全支持/);
      const skippedDetails = skipped.locator("..");
      // Programmatic open does not reserve or replay an entrance.
      assert.deepEqual(await skippedDetails.evaluate(node => {
        node.open = true;
        const result = [node.open,getComputedStyle(node).animationName];
        node.open = false;
        return result;
      }),[true,"none"]);
      const beforePreviewDisclosure = await motion.evaluate(() => fixture.disclosureStarts);
      await skipped.focus();
      await motion.keyboard.press("Enter");
      assert.equal(await skippedDetails.evaluate(node => node.open),true);
      await motion.waitForFunction(before => fixture.disclosureStarts === before + 1,beforePreviewDisclosure);
      await motion.keyboard.press("Enter");
      assert.equal(await skippedDetails.evaluate(node => node.open),false);
      assert.equal(await skipped.evaluate(node => node === document.activeElement),true);
      assert.deepEqual(await motion.evaluate(() => [fixture.reads,fixture.writes,fixture.scans]),[["quiet"],[],[]]);
    } finally {
      await motion.close();
    }
    report.checks.push("short transitions preserve focus, immediate route and control state, monitor pause and geometry; disable under reduced motion and forced colors");

    const p = await testPage();
    const click = selector => p.locator(selector).click();
    const idle = () => p.waitForFunction(() => !working && !busy);
    const openAppearance = async () => {
      await click("#settings-button");
      await click('#settings-nav [data-tab="appearance"]');
      await p.locator(".swatches").waitFor({state:"visible"});
    };
    const shot = name => p.screenshot({path:path.join(out,name+".png")});
    const read = key => p.evaluate(key => fixture[key],key);
    const card = name => '[data-preset="' + name + '"]';
    const preview = async name => {
      await click(card(name));
      await p.waitForFunction(() => !document.querySelector("#scenario-preview").hidden &&
        !document.querySelector("#preview-impact").textContent.includes("正在核对"));
    };
    const checkFrame = async name => assert.deepEqual(await p.evaluate(inspectFrame),[],name);
    assert.equal(await read("samples"),0);
    assert.equal(await p.locator("#workspace-status").evaluate(node =>
      node.getBoundingClientRect().top >= document.getElementById("normal-view").getBoundingClientRect().bottom),true);
    assert.equal(await p.locator("#scenarios [data-preset]").count(),4);
    assert.match(await p.locator("#rule-summary").textContent(),/自动切换已关闭/);
    assert.equal(await p.locator("#current").getAttribute("data-verified"),"true");
    assert.equal(await p.locator("#apply-preview").isHidden(),true);
    await p.locator(card("quiet")).focus();
    assert.deepEqual(await read("reads"),[]);
    await p.keyboard.press("Enter");
    await p.waitForFunction(() => !el("apply-preview").disabled && !el("apply-preview").hidden);
    assert.equal(await p.locator(card("quiet")).getAttribute("aria-pressed"),"true");
    assert.equal(await p.locator("#scenario-preview").isVisible(),true);
    assert.match(await p.locator("#preview-impact").textContent(),/当前计划：日常办公/);
    assert.match(await p.locator("#preview-impact").textContent(),/熄屏时间.*15 分钟.*5 分钟/);
    assert.deepEqual(await read("reads"),["quiet"]);
    assert.deepEqual(await read("writes"),[]);
    await p.keyboard.press("Escape");
    assert.equal(await p.evaluate(()=>document.activeElement.dataset.preset),"quiet");
    await p.evaluate(() => { fixture.reads = []; });
    assert.equal(await read("samples"),0);
    const activeColor = () => p.locator("#current .status-title").evaluate(node => getComputedStyle(node).color);
    const verifiedColor = await activeColor();
    await p.evaluate(async () => {
      fixture.unknown = true;
      await workspace.sync();
      const original = api.home_status;
      api.home_status = () => new Promise(resolve => {
        fixture.releaseHome = () => {
          fixture.unknown = false;
          api.home_status = original;
          original().then(resolve);
        };
      });
    });
    await click("#verify");
    await p.waitForFunction(() => typeof fixture.releaseHome === "function" && planStatus === "ready" &&
      plans.some(plan => plan.active));
    // The plan inventory is already ready again, but the home readback has
    // not resolved. Do not mistake the cached active plan for confirmation.
    assert.equal(await p.locator("#current").getAttribute("data-verified"),"false");
    assert.notEqual(await activeColor(),verifiedColor);
    assert.equal(await p.locator("#current .status-title").textContent(),"待核对");
    assert.equal(await p.locator("#active-plan").textContent(),"当前计划未确认");
    assert.doesNotMatch(await p.locator("#live-plan").getAttribute("aria-label"),/当前启用|日常办公/);
    assert.equal(await p.locator(card("quiet")).isDisabled(),true);
    await p.evaluate(() => fixture.releaseHome());
    await idle();
    assert.equal(await p.locator("#current").getAttribute("data-verified"),"true");
    assert.equal(await activeColor(),verifiedColor);
    assert.match(await p.locator("#live-plan").getAttribute("aria-label"),/当前启用.*日常办公/);
    assert.deepEqual(await read("writes"),[]);
    assert.equal(await p.locator(card("quiet")).isDisabled(),false);
    const powerLabels = () => p.evaluate(() =>
      ["current-supply","overview-supply","task-live-supply"].map(id => el(id).textContent));
    assert.deepEqual(await powerLabels(), ["供电未读取","供电未读取","供电未读取"]);
    const originalViewport = p.viewportSize();
    const livePlan = p.locator("#live-plan");
    const supplyDetail = p.getByRole("dialog", {name:"当前计划与自动切换"}).locator("#detail-supply");
    const homeReadsBeforeOpening = await read("homeReads");
    for (const [width, height] of [[720,500],[719,500],[364,361]]) {
      await p.setViewportSize({width,height});
      assert.equal(await p.locator("#current-supply").isVisible(), width > 719);
      await livePlan.focus();
      await p.keyboard.press("Enter");
      await supplyDetail.waitFor({state:"visible"});
      assert.equal(await supplyDetail.textContent(), "供电未读取");
      await checkFrame("supply details at " + width);
      if (width === 364) break;
      await p.keyboard.press("Escape");
      await p.waitForFunction(() => !el("panel").open && document.activeElement === el("live-plan"));
    }
    assert.equal(await read("homeReads"),homeReadsBeforeOpening);
    for (const [supply, expected] of [
      [{source:"ac",battery_present:false}, "接通电源"],
      [{source:"ac",battery_present:null}, "接通电源"],
      [{source:"battery",battery_present:true}, "使用电池"],
      [{source:null,battery_present:false}, "供电无法确认"],
      [{source:"battery",battery_present:false}, "供电无法确认"]
    ]) {
      await p.evaluate(async powerStatus => {fixture.powerStatus=powerStatus; await workspace.sync();}, supply);
      assert.deepEqual(await powerLabels(), Array(3).fill(expected));
      assert.equal(await p.locator("#current").getAttribute("data-verified"),"true");
      const noBattery = supply.source === "ac" && supply.battery_present === false;
      const line = expected === "供电无法确认" ? expected :
        "供电（最近一次刷新）：" + expected + (noBattery ? "；未检测到电池。" : "。");
      assert.equal(await supplyDetail.textContent(),line);
      if (noBattery) assert.match(await p.locator("#current-supply").getAttribute("title"),/未检测到电池/);
    }
    await p.evaluate(async () => {
      const original = api.home_status;
      let releaseOld;
      api.home_status = () => new Promise(resolve => {
        releaseOld = async () => resolve({...await original(), powerStatus:{source:"ac",battery_present:false}});
      });
      const old = workspace.sync();
      api.home_status = original;
      fixture.powerStatus = {source:"battery",battery_present:true};
      await workspace.sync();
      await releaseOld();
      await old;
    });
    assert.deepEqual(await powerLabels(), ["使用电池","使用电池","使用电池"]);
    assert.equal(await supplyDetail.textContent(),"供电（最近一次刷新）：使用电池。");
    await p.evaluate(async () => {delete fixture.powerStatus; await workspace.sync();});
    assert.deepEqual(await powerLabels(), ["供电未读取","供电未读取","供电未读取"]);
    assert.equal(await supplyDetail.textContent(),"供电未读取");
    const homeReadsBeforeClosing = await read("homeReads");
    await p.keyboard.press("Escape");
    await p.waitForFunction(() => !el("panel").open && document.activeElement === el("live-plan"));
    assert.equal(await read("homeReads"),homeReadsBeforeClosing);
    await p.setViewportSize(originalViewport);
    const checkDetailRule = async expected => {
      const reads = await read("homeReads");
      await livePlan.focus();
      await p.keyboard.press("Enter");
      const details = p.getByRole("dialog", {name:"当前计划与自动切换"});
      await details.getByText(expected, {exact:true}).waitFor();
      if (expected !== "自动切换已关闭")
        assert.equal(await details.getByText("自动切换已关闭", {exact:true}).count(),0);
      await p.keyboard.press("Escape");
      await p.waitForFunction(() => !el("panel").open && document.activeElement === el("live-plan"));
      assert.equal(await read("homeReads"),reads);
    };
    await checkDetailRule("自动切换已关闭");
    for (const mode of ["missing","blank"]) {
      await p.evaluate(async mode => {
        const original = api.home_status;
        api.home_status = async () => {
          const snapshot = await original();
          if (mode === "missing") delete snapshot.summary;
          else snapshot.summary = "   ";
          return snapshot;
        };
        try { await workspace.sync(); }
        finally { api.home_status = original; }
      },mode);
      await checkDetailRule("自动切换状态待核对");
    }
    await p.evaluate(async () => {
      fixture.settings.AutoSwitch.Enabled = true;
      await workspace.sync();
    });
    await checkDetailRule("正在等待 game.exe");
    await p.evaluate(async () => {
      fixture.settings.AutoSwitch.Enabled = false;
      await workspace.sync();
    });
    assert.equal(await read("samples"),0);
    assert.deepEqual(await read("writes"),[]);
    report.checks.push("plan details never label missing rule evidence as disabled; confirmed disabled and active summaries still display");
    report.checks.push("home refresh projects supply to all three views and the existing keyboard details; narrow details are read-only and held old replies cannot overwrite");
    report.checks.push("cached active plan stays unverified in text, color and ARIA until home readback resolves");
    await shot("home-normal");
    await openAppearance();
    assert.equal(await p.locator(".swatches input").count(),7);
    for (const [width, height] of [[1200,800],[940,620],[800,560],[720,500],[420,460]]) {
      await p.setViewportSize({width,height});
      await checkFrame("appearance");
      const rect = await p.locator(".theme-options").boundingBox();
      assert.ok(rect.width >= 200 && rect.width <= 240, String(rect.width));
      assert.ok(await p.locator(".swatches label").evaluateAll(nodes=>nodes.every(n=>n.offsetWidth>=32)));
      await shot("appearance-"+width);
    }
    await p.locator(".theme-options input:checked").focus();
    await p.keyboard.press("ArrowRight");
    assert.equal((await read("preferences")).Mode,"Dark");
    await click(".swatches input[value=Forest]");
    assert.equal((await read("preferences")).Accent,"Forest");
    await shot("appearance-dark");
    await p.evaluate(()=>{fixture.failTheme=true;});
    await click(".swatches input[value=Rose]");
    assert.match(await p.locator(".swatches + .preference-note").textContent(),/已恢复原值/);
    assert.ok(await p.locator(".swatches input[value=Forest]").isChecked());
    await p.evaluate(()=>{fixture.failTheme=false;});
    await click(".theme-options input[value=Light]");
    await click(".swatches input[value=Ocean]");
    await click("#settings-close");
    await p.setViewportSize({width:924,height:581});
    report.checks.push("theme controls, keyboard selection, persistence and failure rollback");
    await checkFrame("normal");
    for (const reducedMotion of ["no-preference","reduce"]) {
      await p.emulateMedia({reducedMotion});
      const rect = await p.locator(card("quiet")).boundingBox();
      await p.mouse.move(rect.x+30,rect.y+30);
      await p.mouse.down();
      assert.equal(await p.locator(card("quiet")).evaluate(n => n.matches(":active")),true);
      await p.mouse.move(1,1);
      await p.mouse.up();
      assert.deepEqual(await read("reads"), reducedMotion === "reduce" ? ["quiet","overnight","quiet"] : []);
      const previousReads = (await read("reads")).length;
      await p.evaluate(() => {fixture.previewDelay = 100;});
      await click(card("quiet"));
      await p.waitForFunction(n => fixture.reads.length === n + 1, previousReads);
      await p.evaluate(() => {
        document.querySelector("[data-preset=performance]").click();
        document.querySelector("[data-preset=overnight]").click();
      });
      await p.waitForFunction(() => document.querySelector("#apply-preview").disabled === false);
      assert.equal(await p.locator("#preview-title").textContent(),"挂机下载");
      assert.doesNotMatch(await p.locator("#preview-impact").textContent(),/正在核对/);
      assert.deepEqual((await read("reads")).slice(previousReads),["quiet", "overnight"]);
      await p.keyboard.press("Escape");
      assert.equal(await p.evaluate(()=>document.activeElement.dataset.preset),"overnight");
      await p.locator(card("quiet")).focus();
      await p.keyboard.press("Enter");
      await p.waitForFunction(() => !document.querySelector("#apply-preview").disabled);
      await p.keyboard.press("Escape");
      assert.equal(await p.evaluate(()=>document.activeElement.dataset.preset),"quiet");
      assert.deepEqual(await read("writes"),[]);
    }
    report.checks.push("card activation previews without writes, latest selection wins, keyboard cancel returns focus, reduced motion");
    await p.evaluate(() => {fixture.previewDelay = 0;});
    await preview("battery");
    assert.match(await p.locator("#preview-impact").textContent(),/未检测到电池/);
    assert.ok(await p.locator("#apply-preview").isDisabled());
    // Explicitly absent battery is different from mains power or missing capability evidence.
    await p.evaluate(async () => {
      fixture.powerStatus = {source:"ac", battery_present:false};
      await workspace.sync();
    });
    assert.equal(await p.locator(card("battery")).isDisabled(),true);
    assert.match(await p.locator(card("battery")).textContent(),/此设备没有可用电池/);
    await p.evaluate(async () => {
      fixture.powerStatus = undefined;
      await workspace.sync();
    });

    await preview("quiet");
    await p.evaluate(() => { fixture.staleScenario = true; });
    await click("#apply-preview");
    await idle();
    assert.equal(await p.locator("#apply-preview").textContent(),"重新预览");
    assert.deepEqual(await read("writes"),[]);
    await p.evaluate(() => { fixture.staleScenario = false; });
    await click("#apply-preview");
    await p.waitForFunction(() => !el("apply-preview").disabled && el("apply-preview").textContent === "启用安静办公");
    await p.keyboard.press("Escape");
    assert.deepEqual(await read("writes"),[]);
    await preview("quiet");
    await shot("home-preview");
    await checkFrame("preview");
    await p.evaluate(() => {
      fixture.holdScenario = true;
      const button = document.querySelector("#apply-preview");
      button.click();
      button.click();
    });
    await p.waitForFunction(() => typeof fixture.releaseScenario === "function");
    assert.equal(await p.locator("#active-plan").textContent(),"日常办公");
    assert.equal((await read("writes")).length,1);
    await p.evaluate(() => {
      fixture.holdScenario = false;
      const release = fixture.releaseScenario;
      delete fixture.releaseScenario;
      release();
    });
    await idle();
    assert.equal((await read("writes")).length,1);
    assert.equal(await p.locator("#active-plan").textContent(),"清凉静音");
    assert.match(await p.locator("#scenario-outcome-message").textContent(),/正在使用“清凉静音”/);
    assert.equal(await p.locator(card("quiet")).getAttribute("data-current"),"true");
    await preview("quiet");
    assert.equal(await p.locator("#apply-preview").isHidden(),true);
    assert.match(await p.locator("#preview-impact").textContent(),/无需切换/);
    await p.keyboard.press("Escape");
    assert.equal((await read("writes")).length,1);
    assert.match(await p.locator("#restore-plan").textContent(),/日常办公/);
    await shot("home-applied");
    await click("#restore-plan");
    await idle();
    assert.equal(await p.locator("#active-plan").textContent(),"日常办公");
    await preview("quiet");
    await click("#apply-preview");
    await idle();
    assert.equal((await read("plans")).length,4);
    await click("#mode-pro");
    assert.equal(await p.evaluate(()=>workspace.monitorVisible()),false);
    assert.equal(await read("samples"),0);
    const primaryNav = p.getByRole("navigation", {name:"专业模式导航"});
    assert.deepEqual(await primaryNav.getByRole("button").allTextContents(),
      ["概览","电源计划","应用规则","实时监控","硬件信息","进程工具"]);
    assert.equal(await primaryNav.getByRole("button", {name:"概览"}).getAttribute("aria-current"),"page");
    assert.equal(await primaryNav.evaluate(n => n.getBoundingClientRect().right <=
      document.getElementById("pro-overview").getBoundingClientRect().left),true);
    const writesBeforeNavigation = await read("writes");
    const searchTasks = p.getByRole("searchbox", {name:"搜索功能"});
    await searchTasks.fill("CPU拓扑");
    await p.getByText("找到 1 项功能。").waitFor();
    assert.equal(await p.getByRole("button", {name:"选择两个计划"}).isVisible(),false);
    await searchTasks.fill("没有匹配");
    await p.getByText(/未找到功能/).waitFor();
    await searchTasks.fill("");
    await shot("home-professional-overview");
    assert.match(await p.locator("#professional-header-plan").textContent(),/清凉静音.*当前启用/);
    assert.equal(await p.locator("#overview-supply").textContent(),"供电未读取");
    assert.match(await p.locator("#overview-display").textContent(),/插电.*电池/);
    assert.equal(await p.locator("#overview-rule-label").textContent(),"关闭");
    const configureOverview = p.getByRole("button", {name:/^设置自动切换/});
    await configureOverview.waitFor();
    assert.equal(await configureOverview.getByText("自动切换已关闭",{exact:true}).isVisible(),true);
    await primaryNav.getByRole("button", {name:"电源计划"}).click();
    await p.locator("#plans").getByRole("button", {name:/工作室/}).click();
    await primaryNav.getByRole("button", {name:"概览"}).click();
    await p.getByRole("button", {name:"查看计划",exact:true}).click();
    assert.equal(await p.locator("#name").textContent(),"清凉静音");
    await primaryNav.getByRole("button", {name:"概览"}).click();
    await p.getByRole("button", {name:/按任务操作/}).click();
    await p.getByRole("heading", {name:"按任务完成高级调整"}).waitFor();
    await p.getByRole("button", {name:"选择两个计划"}).click();
    await p.getByRole("dialog", {name:"电源计划对比"}).waitFor();
    await click("#close-panel");
    await p.getByRole("button", {name:"打开参数详情"}).click();
    await idle();
    await p.locator("#search").fill("关闭显示器时间");
    const taskAc = p.locator("#setting-list .parameter-row input[data-side=ac]");
    await taskAc.fill("32");
    await click("#save-all");
    const taskReview = p.locator("#draft-review");
    await taskReview.waitFor();
    assert.match(await taskReview.locator("#draft-changes").textContent(),/关闭显示器时间.*32/);
    assert.deepEqual(await read("writes"),writesBeforeNavigation);
    await click("#cancel-drafts");
    await click("#discard-drafts");
    await click("#back-editor");
    assert.equal(await p.evaluate(()=>document.activeElement.id),"task-open-editor");
    await p.getByRole("button", {name:"检查自动切换"}).click();
    await p.locator("#settings #rule-runtime").waitFor({state:"visible"});
    await click("#settings-close");
    await p.getByRole("button", {name:/浏览诊断工具/}).click();
    await p.getByRole("dialog", {name:"睡眠问题诊断"}).waitFor();
    await click("#close-panel");
    await primaryNav.getByRole("button", {name:"应用规则"}).click();
    await p.getByRole("heading", {name:"应用规则", exact:true}).waitFor();
    await p.getByRole("button", {name:"编辑自动切换规则"}).click();
    await p.locator("#settings #rule-runtime").waitFor({state:"visible"});
    await click("#settings-close");
    await p.getByRole("button", {name:"完整生效原因"}).click();
    await p.getByRole("dialog", {name:"当前计划与自动切换"}).waitFor();
    await click("#close-panel");
    await p.setViewportSize({width:420,height:460});
    await p.evaluate(() => {
      fixture.processSamples = [];
      api.list_process_metrics = () => new Promise(resolve => fixture.processSamples.push(resolve));
    });
    await primaryNav.getByRole("button", {name:"进程工具"}).click();
    await p.getByRole("button", {name:"读取应用进程信息"}).waitFor();
    assert.equal(await primaryNav.evaluate(n => n.scrollWidth <= n.clientWidth &&
      n.getBoundingClientRect().bottom <= document.getElementById("pro-processes").getBoundingClientRect().top),true);
    await checkFrame("narrow professional tools navigation");
    await p.waitForFunction(() => fixture.processSamples.length === 1);
    await primaryNav.getByRole("button", {name:"概览"}).click();
    await primaryNav.getByRole("button", {name:"进程工具"}).click();
    await p.waitForFunction(() => fixture.processSamples.length === 2);
    await p.evaluate(() => {
      const sample = name => ({status:"available", processes:[{pid:123,name,cpu:12,memory_mb:100,threads:4}]});
      fixture.processSamples[1](sample("current.exe"));
      fixture.processSamples[0](sample("stale.exe"));
    });
    await p.locator("#pa-tbody").getByText("current.exe", {exact:true}).waitFor();
    assert.doesNotMatch(await p.locator("#pa-tbody").textContent(), /stale.exe/);
    for (const [width,height] of [[364,361], [604,301], [840,500], [841,500], [924,581]]) {
      await p.setViewportSize({width,height});
      await p.locator(".pa-grp-list .pa-grp").first().waitFor();
      assert.equal(await p.evaluate(() => {
        const page = el("pro-processes"), nav = el("workspace-nav");
        const entries = [...nav.querySelectorAll("[data-workspace]")];
        return page.scrollWidth <= page.clientWidth + 1 &&
          [".pa-grp-list", ".pa-tbl-wrap", ".pa-detail"].every(selector =>
            page.querySelector(selector).clientHeight >= 36) &&
          (innerWidth > 840 || (entries.every(b => b.offsetTop === entries[0].offsetTop) &&
            !nav.querySelector(".nav-indicator")?.offsetWidth));
      }),true,"process tools and navigation at " + width);
    }
    await p.setViewportSize({width:924,height:581});
    await p.locator("header").getByRole("button", {name:"设置",exact:true}).click();
    await p.getByRole("dialog", {name:"设置"}).waitFor();
    await click("#settings-close");
    assert.equal(await read("samples"),0);
    assert.deepEqual(await read("writes"),writesBeforeNavigation);
    await primaryNav.getByRole("button", {name:"电源计划"}).click();
    await click("#plans button:last-child");
    await shot("home-pro");
    await checkFrame("pro");
    await click("#manage-plan");
    await checkFrame("management dialog");
    assert.equal(await p.evaluate(()=>workspace.monitorVisible()),false);
    assert.ok(await p.locator("#management [data-tool=delete]").isDisabled());
    await p.keyboard.press("Escape");
    await p.locator("#management").waitFor({state:"hidden"});
    assert.equal(await p.evaluate(()=>document.activeElement.id),"manage-plan");
    assert.equal(await p.evaluate(()=>workspace.monitorVisible()),false);
    const priorSamples = await read("samples");
    const priorPauses = await read("pauses");
    await click("#show-monitor");
    await p.locator("#monitor .hardware-gpu").first().waitFor({state:"visible"});
    assert.equal(await p.evaluate(()=>workspace.monitorVisible()),true);
    assert.ok(await read("samples") > priorSamples);
    await click("#back-monitor");
    await p.locator("#monitor-view").waitFor({state:"hidden"});
    await p.waitForFunction(previous => fixture.pauses > previous, priorPauses);
    assert.equal(await p.evaluate(()=>document.activeElement.id),"show-monitor");
    const pausesFromSidebar = await read("pauses");
    await primaryNav.getByRole("button", {name:"实时监控", exact:true}).click();
    await p.locator("#monitor .hardware-gpu").first().waitFor({state:"visible"});
    await primaryNav.getByRole("button", {name:"概览"}).click();
    await p.locator("#monitor-view").waitFor({state:"hidden"});
    await p.waitForFunction(previous => fixture.pauses > previous, pausesFromSidebar);
    assert.equal(await p.evaluate(()=>workspace.monitorVisible()),false);
    await primaryNav.getByRole("button", {name:"电源计划"}).click();
    const activationY = () => p.locator("#activate").evaluate(n=>n.getBoundingClientRect().y);
    const beforeLongSample = await activationY();
    await p.evaluate(() => showHardware(window.hardwareFixture([{name:"显卡".repeat(80),usage:100,clock:3500}],100)));
    assert.ok((await p.locator("#monitor .hardware-gpu").first().textContent()).includes("显卡".repeat(80)));
    assert.equal(await activationY(),beforeLongSample);
    report.checks.push("battery unavailable, double commit blocked, apply and restore, reuse, explicit monitor sampling and pause");
    report.checks.push("professional sidebar and task cards exercise comparison, AC preview/return, rules and diagnostics without writes; monitor leaves pause");
    await click("[data-tool=advanced]");
    await idle();
    const pauseCount = await read("pauses");
    assert.ok(pauseCount >= 1);
    await p.locator(".category-choice").filter({hasText:"显示"}).click();
    await p.locator("#setting-list [data-side=ac]").fill("31");
    await p.locator(".category-choice").filter({hasText:"睡眠"}).click();
    await p.locator("#setting-list [data-side=dc]").fill("19");
    await p.locator("#search").fill("睡眠");
    await p.locator("#setting-list [data-side=dc]").focus();
    await openAppearance();
    assert.equal(await p.locator(".window-sizes, #window-zone").count(), 0);
    await p.setViewportSize({width:420,height:630});
    await click("#settings-close");
    assert.equal(await p.locator("#search").inputValue(),"睡眠");
    await click("#mode-normal");
    await p.locator("#return-drafts").waitFor({state:"visible"});
    assert.match(await p.locator("#return-drafts").textContent(),/继续编辑清凉静音 · 2 项/);
    await shot("home-parked");
    await openAppearance();
    await click("#settings-close");
    assert.equal(await read("mark"),true);
    await click("#return-drafts");
    assert.equal(await p.locator("#setting-list [data-side=dc]").inputValue(),"19");
    assert.equal(await p.locator("#search").inputValue(),"睡眠");
    await click("#save-all");
    assert.equal(await p.locator("#draft-changes li").count(),2);
    await p.keyboard.press("Escape");
    assert.equal(await p.evaluate(()=>document.activeElement.id),"save-all");
    assert.equal((await read("writes")).length,3);
    await p.evaluate(()=>{fixture.failOn="睡眠时间";});
    await click("#save-all");
    await click("#confirm-drafts");
    await idle();
    await p.getByRole("heading",{name:"1 项已保存，1 项需处理。"}).waitFor();
    assert.equal(await p.evaluate(()=>parameterEditor.current().drafts.size),1);
    await click("#cancel-drafts");
    await click("#refresh");
    await idle();
    await p.evaluate(()=>{fixture.failOn=null;});
    await click("#save-all");
    await click("#confirm-drafts");
    await idle();
    assert.equal(await p.evaluate(()=>parameterEditor.current().drafts.size),0);
    assert.equal((await read("writes")).filter(w=>w[1]==="关闭显示器时间").length,1);
    await p.locator("#draft-review").waitFor({state:"hidden"});
    await click("#mode-normal");
    assert.match(await p.locator(card("quiet")).textContent(),/自定义/);
    await preview("quiet");
    assert.ok(await p.locator("#apply-preview").isDisabled());
    await p.keyboard.press("Escape");
    report.checks.push("drafts across groups, size and mode changes, no implicit save, partial stop, reconcile and retry, custom copy");
    await p.setViewportSize({width:924,height:581});
    await click("#settings-button");
    const settingsDialog = p.locator("#settings");
    const settingsIdle = () => p.waitForFunction(()=>!document.querySelector("#settings").hasAttribute("aria-busy"));
    const closeAction = settingsDialog.getByRole("combobox",{name:"关闭窗口时"});
    await settingsDialog.getByRole("button",{name:"常规",exact:true}).click();
    await closeAction.selectOption({label:"收入托盘"});
    await settingsIdle();
    await settingsDialog.getByText("已保存。",{exact:true}).waitFor();
    assert.equal((await read("settings")).CloseAction,"tray");
    await closeAction.selectOption({label:"退出程序"});
    await settingsIdle();
    assert.equal((await read("settings")).CloseAction,"exit");
    await settingsDialog.getByRole("button",{name:"自动切换",exact:true}).click();
    await idle();
    await settingsDialog.getByRole("button",{name:"添加应用",exact:true}).click();
    await settingsDialog.getByRole("button",{name:"输入进程名"}).click();
    await p.locator("#rule-names").fill("Game.EXE, game.exe, test.exe");
    await settingsDialog.getByRole("button",{name:"添加",exact:true}).click();
    await settingsIdle();
    await click("#check-processes");
    await settingsIdle();
    assert.deepEqual(await read("scans"),[["game.exe","test.exe"]]);
    assert.deepEqual(await read("rules"),[]);
    await settingsDialog.getByText(/未启用；以下只预演启用后的结果/).waitFor();
    await settingsDialog.getByText(/未找到目标计划/).waitFor();
    await click("#rule-create");
    await idle();
    await click("#close-panel");
    assert.deepEqual((await settingsDialog.locator(".app-list .process-item label").allTextContents()).map(name=>name.trim()),["game.exe","test.exe"]);
    await click("#rule-create");
    await idle();
    await p.locator("#panel").getByLabel("基底计划").selectOption((await read("plans"))[0].id);
    await idle();
    await p.evaluate(()=>{fixture.failCreate=true;});
    await click(".sticky-actions .primary");
    await idle();
    assert.match(await p.locator("#panel-message").textContent(),/取消授权/);
    await p.evaluate(()=>{fixture.failCreate=false;});
    await click(".sticky-actions .primary");
    await idle();
    assert.deepEqual((await read("writes")).at(-1),["create",false]);
    assert.equal(await p.locator("#rule-target-plan").inputValue(),(await read("plans")).at(-1).id);
    const beforeTrial = await read("writes");
    await click("#check-processes");
    await settingsIdle();
    await settingsDialog.getByText(/将切换到「.+」/).waitFor();
    await settingsDialog.getByText(/最终恢复到「.+」；冷却 8 秒/).waitFor();
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    const drafts = settingsDialog.getByText("独立规则草稿（不会运行）",{exact:true});
    await drafts.click();
    await settingsDialog.getByRole("textbox",{name:"独立草稿名称"}).fill("晚间游戏");
    await settingsDialog.getByRole("button",{name:"另存为独立草稿"}).click();
    await settingsIdle();
    await settingsDialog.getByText("已另存为停用草稿，当前规则未改变。",{exact:true}).waitFor();
    await settingsDialog.getByRole("list",{name:"已保存的独立规则草稿"}).getByText(/晚间游戏/).waitFor();
    assert.equal((await read("ruleDrafts"))[0].enabled,false);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    await settingsDialog.getByRole("textbox",{name:"独立草稿名称"}).fill("备用游戏草稿");
    await settingsDialog.getByRole("button",{name:"另存为独立草稿"}).click();
    await settingsIdle();
    assert.deepEqual(await read("draftSimulations"),[]);
    const draftsBeforeSimulation = await read("ruleDrafts");
    assert.equal(draftsBeforeSimulation.length,2);
    await settingsDialog.getByRole("button",{name:"假设启用全部草稿并预演"}).click();
    await settingsIdle();
    await settingsDialog.getByText(/优先采用「晚间游戏」/).waitFor();
    await settingsDialog.getByText(/预计恢复到「.+」（新一轮开始前的计划）/).waitFor();
    await settingsDialog.getByRole("list",{name:"草稿预演优先顺序"}).getByText(/第 2 位 · 备用游戏草稿 · 已匹配，等待/).waitFor();
    assert.deepEqual(await read("draftSimulations"),[true]);
    assert.deepEqual(await read("ruleDrafts"),draftsBeforeSimulation);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).waitFor();
    assert.deepEqual(await read("configReviews"),[]);
    await settingsDialog.getByRole("button",{name:"审查已存多规则配置"}).click();
    await settingsIdle();
    await settingsDialog.getByRole("heading",{name:"已存配置的只读审查"}).waitFor();
    await settingsDialog.getByText(/现有单规则仍有一轮在运行或尚未结束/).waitFor();
    await settingsDialog.getByText(/此处仅审查，不能启用或应用多规则配置/).waitFor();
    const configOrder = settingsDialog.getByRole("list",{name:"配置审查优先顺序"});
    await configOrder.getByText(/优先级 1 · 晚间游戏/).waitFor();
    await configOrder.getByText(/优先级 2 · 备用游戏草稿/).waitFor();
    await configOrder.getByText(/未完成完整路径的本机绑定，不能启用或降级为同名匹配/).waitFor();
    await configOrder.getByText("指定恢复计划缺失或未选。",{exact:true}).waitFor();
    assert.equal(await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).count(),1);
    assert.deepEqual(await read("configReviews"),[true]);
    assert.deepEqual(await read("draftSimulations"),[true]);
    assert.deepEqual(await read("ruleDrafts"),draftsBeforeSimulation);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    const stageConfiguration=settingsDialog.getByRole("button",{name:"另存为待用配置（不启用）",exact:true});
    assert.equal(await stageConfiguration.count(),0);
    await p.evaluate(()=>{fixture.configurationStageReady=true;});
    await settingsDialog.getByRole("button",{name:"审查已存多规则配置"}).click();
    await settingsIdle();
    await stageConfiguration.waitFor();
    assert.deepEqual(await read("stagedRuleRequests"),[]);
    await stageConfiguration.click();
    await settingsIdle();
    await settingsDialog.getByText("已另存 2 条待用规则，尚未启用。旧规则保持原状态，没有切换计划。",{exact:true}).waitFor();
    assert.deepEqual(await read("stagedRuleRequests"),["stage-review-fixture"]);
    assert.deepEqual(await read("draftSimulations"),[true]);
    assert.deepEqual(await read("ruleDrafts"),draftsBeforeSimulation);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    await settingsDialog.getByRole("button",{name:"审查已存多规则配置"}).click();
    await settingsIdle();
    await settingsDialog.getByText("已有待用配置，不会覆盖。旧规则保持原状态，待用规则未启用。",{exact:true}).waitFor();
    assert.equal(await stageConfiguration.count(),0);
    assert.equal(await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).count(),1);
    await settingsDialog.getByRole("button",{name:"查看已存草稿"}).click();
    await settingsIdle();
    assert.equal(await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).count(),0);
    await settingsDialog.getByRole("button",{name:"假设启用全部草稿并预演"}).click();
    await settingsIdle();
    await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).waitFor();
    const inspectConfiguration=settingsDialog.getByRole("button",{name:"查看待用配置快照",exact:true});
    assert.deepEqual(await read("stagedInspections"),[]);
    await inspectConfiguration.click();
    await settingsIdle();
    await settingsDialog.getByText("当前草稿与待用快照的内容一致；两者仍独立保存。",{exact:true}).waitFor();
    await settingsDialog.getByRole("textbox",{name:"独立草稿名称"}).fill("第三份草稿");
    await settingsDialog.getByRole("button",{name:"另存为独立草稿"}).click();
    await settingsIdle();
    assert.equal(await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).count(),0);
    assert.deepEqual(await read("draftSimulations"),[true,true]);
    assert.equal(await settingsDialog.getByRole("heading",{name:"已另存的待用快照（未启用）"}).count(),0);
    await inspectConfiguration.click();
    await settingsIdle();
    await settingsDialog.getByRole("heading",{name:"已另存的待用快照（未启用）"}).waitFor();
    await settingsDialog.getByText("当前草稿与待用快照的内容不同；下方显示的是当时另存的规则。",{exact:true}).waitFor();
    await settingsDialog.getByText("已存扫描间隔：4 秒；规则均未启用。",{exact:true}).waitFor();
    const stagedOrder=settingsDialog.getByRole("list",{name:"待用快照优先顺序"});
    await stagedOrder.getByText(/优先级 1 · 晚间游戏/).waitFor();
    await stagedOrder.getByText(/优先级 2 · 备用游戏草稿/).waitFor();
    assert.equal(await stagedOrder.getByText(/第三份草稿/).count(),0);
    assert.equal(await stagedOrder.getByText(/已存 GUID：/).count(),2);
    assert.deepEqual(await read("stagedInspections"),[true,true]);
    assert.deepEqual(await read("readinessChecks"),[]);
    await settingsDialog.getByRole("button",{name:"检查多规则运行条件",exact:true}).click();
    await settingsIdle();
    await settingsDialog.getByRole("heading",{name:"多规则运行条件（只读）"}).waitFor();
    await settingsDialog.getByText(/本版本普通启动和登录启动共用租约；旧版本、其他 Windows 会话和外部工具不受约束/).waitFor();
    const blockers=settingsDialog.getByRole("list",{name:"阻止多规则运行的条件"});
    await blockers.getByText("尚未接入多规则日志的本机恢复确认。",{exact:true}).waitFor();
    await blockers.getByText("必须先处理旧单规则正在运行或尚未结束的一轮。",{exact:true}).waitFor();
    assert.equal(await settingsDialog.getByRole("button",{name:"启用多规则",exact:true}).count(),0);
    assert.deepEqual(await read("readinessChecks"),[true]);
    const seeRecovery=settingsDialog.getByRole("button",{name:"查看启动写入保护记录",exact:true});
    const recovery=settingsDialog.getByRole("region",{name:"启动写入保护记录",exact:true});
    assert.deepEqual(await read("recoveryChecks"),[]);
    await seeRecovery.focus();
    await p.keyboard.press("Enter");
    await settingsIdle();
    await recovery.getByRole("heading",{name:"启动写入保护记录（只读）"}).waitFor();
    await recovery.getByText("当前 Windows 电源计划：本机当前 <计划>",{exact:true}).waitFor();
    assert.equal(await recovery.locator("code").nth(0).textContent(),"00000000-0000-4000-8000-000000000001");
    assert.equal(await recovery.locator("p").filter({hasText:"历史预期原计划 GUID："}).locator("code").textContent(),
      "00000000-0000-4000-8000-000000000002");
    assert.equal(await recovery.locator("p").filter({hasText:"历史目标计划 GUID："}).locator("code").textContent(),
      "00000000-0000-4000-8000-000000000001");
    await recovery.getByText("仅比较当前 GUID：与历史目标计划相同。",{exact:true}).waitFor();
    await recovery.getByText("历史结果未核实。当前计划相符不代表此前写入成功。",{exact:true}).waitFor();
    assert.equal(await recovery.getByRole("button").count(),0);
    assert.equal(await blockers.isVisible(),true);
    for (const [index,[state,message]] of [
      ["no_history","未找到历史记录；即使没有记录，也不能据此解除已触发的启动写入保护。"],
      ["history_changed","读取时记录已变化，请重新查看。"],
      ["rejected","无法核对启动写入保护记录。"],
    ].entries()) {
      if (index > 0) {
        await p.evaluate(()=>{delete fixture.recoveryState;});
        await seeRecovery.click();
        await settingsIdle();
        assert.equal(await recovery.locator("code").count(),4);
      }
      await p.evaluate(value=>{fixture.recoveryState=value;},state);
      await seeRecovery.click();
      await settingsIdle();
      await recovery.getByText(message,{exact:true}).waitFor();
      assert.equal(await recovery.locator("code").count(),0);
      assert.doesNotMatch(await recovery.innerText(),/本机当前|历史目标计划 GUID|private recovery error/);
    }
    assert.deepEqual(await read("recoveryChecks"),[[],[],[],[],[],[]]);
    assert.deepEqual(await read("stagedRuleRequests"),["stage-review-fixture"]);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    await p.evaluate(()=>{fixture.stagedPlanMissing=true;});
    await inspectConfiguration.click();
    await settingsIdle();
    await stagedOrder.getByText("目标计划缺失或未选。",{exact:true}).waitFor();
    assert.equal(await stagedOrder.getByText(/已存 GUID：/).count(),2);
    assert.deepEqual(await read("stagedRuleRequests"),["stage-review-fixture"]);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    const upBackup = settingsDialog.getByRole("button",{name:"上移 备用游戏草稿",exact:true});
    const downBackup = settingsDialog.getByRole("button",{name:"下移 备用游戏草稿",exact:true});
    assert.equal(await settingsDialog.getByRole("button",{name:"上移 晚间游戏",exact:true}).isDisabled(),true);
    assert.equal(await settingsDialog.getByRole("button",{name:"下移 第三份草稿",exact:true}).isDisabled(),true);
    const beforeMoves = await read("ruleDrafts");
    await p.evaluate(()=>{fixture.draftRevision++;});
    await upBackup.click();
    await settingsIdle();
    await settingsDialog.getByText("草稿列表已变化，请重新查看后再调整顺序。",{exact:true}).waitFor();
    assert.deepEqual(await read("ruleDrafts"),beforeMoves);
    await settingsDialog.getByRole("button",{name:"查看已存草稿"}).click();
    await settingsIdle();
    await settingsDialog.getByRole("button",{name:"假设启用全部草稿并预演"}).click();
    await settingsIdle();
    await settingsDialog.getByText(/优先采用「晚间游戏」/).waitFor();
    await upBackup.click();
    await settingsIdle();
    await settingsDialog.getByText(/已将「备用游戏草稿」移到优先级 1/).waitFor();
    assert.equal(await upBackup.isDisabled(),true);
    assert.equal(await settingsDialog.getByText("本次快照 · 假设开启新一轮",{exact:true}).count(),0);
    await settingsDialog.getByRole("button",{name:"假设启用全部草稿并预演"}).click();
    await settingsIdle();
    await settingsDialog.getByText(/优先采用「备用游戏草稿」/).waitFor();
    await downBackup.click();
    await settingsIdle();
    await settingsDialog.getByText(/已将「备用游戏草稿」移到优先级 2/).waitFor();
    assert.deepEqual(await read("ruleDrafts"),beforeMoves);
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    await inspectConfiguration.click();
    await settingsIdle();
    const archiveConfiguration=settingsDialog.getByRole("button",{name:"将待用配置移入归档",exact:true});
    await archiveConfiguration.waitFor();
    assert.deepEqual(await read("archiveRequests"),[]);
    await archiveConfiguration.click();
    await settingsIdle();
    await settingsDialog.getByText("已取消，待用配置未移动。",{exact:true}).waitFor();
    assert.deepEqual(await read("stagedCandidate"),draftsBeforeSimulation);
    await p.evaluate(()=>{fixture.confirmArchive=true;});
    await archiveConfiguration.click();
    await settingsIdle();
    await settingsDialog.getByRole("heading",{name:"待用配置已归档（未启用）"}).waitFor();
    await settingsDialog.getByText("archived-auto-rules-fixture.json",{exact:true}).waitFor();
    assert.deepEqual(await read("archives"),[draftsBeforeSimulation]);
    assert.deepEqual(await read("archiveRequests"),["archive-fixture","archive-fixture"]);
    assert.equal(await archiveConfiguration.count(),0);
    await settingsDialog.getByRole("button",{name:"审查已存多规则配置"}).click();
    await settingsIdle();
    await stageConfiguration.waitFor();
    assert.deepEqual(await read("writes"),beforeTrial);
    assert.deepEqual(await read("rules"),[]);
    dismissNext.add(p);
    await settingsDialog.getByRole("button",{name:"载入为副本 晚间游戏"}).click();
    assert.equal(await settingsDialog.getByRole("textbox",{name:"独立草稿名称"}).inputValue(),"");
    await settingsDialog.getByRole("button",{name:"载入为副本 晚间游戏"}).click();
    await settingsDialog.getByText("已载入为未启用的编辑草稿，当前规则未改变。",{exact:true}).waitFor();
    assert.equal(await p.locator("#rule-enabled").isChecked(),false);
    assert.deepEqual(await read("rules"),[]);
    await drafts.click();
    await click("#rule-enabled");
    assert.match(await p.locator("#rule-preview").textContent(),/全部退出 8 秒后恢复上一个计划/);
    await shot("rule-wizard");
    await p.evaluate(()=>{fixture.failRule=true;});
    await click("#rule-save");
    await settingsIdle();
    assert.deepEqual(await read("rules"),[]);
    await p.evaluate(()=>{fixture.failRule=false;});
    await click("#rule-save");
    await settingsIdle();
    assert.equal((await read("rules"))[0][0].AutoSwitch.Enabled,true);
    await settingsDialog.getByText("已保存并启用，下一次检查会按新规则处理。",{exact:true}).waitFor();
    await settingsDialog.getByRole("button",{name:"完成",exact:true}).click();
    await p.evaluate(async () => {
      fixture.runtime = {engaged:true, process:"game.exe", count:2, restore:fixture.plans[0].id};
      await workspace.sync();
    });
    await click("#control-rule");
    await p.locator("#finish-rule").waitFor({state:"visible"});
    await p.setViewportSize({width:364,height:361});
    await shot("rule-decision-small");
    await checkFrame("rule decision in narrow zone");
    await p.setViewportSize({width:924,height:581});
    await p.keyboard.press("Escape");
    await idle();
    assert.deepEqual(await read("controls"),[]);
    await click("#control-rule");
    await click("#finish-rule [value=cancel]");
    await idle();
    assert.deepEqual(await read("controls"),[]);
    await click("#control-rule");
    await click("#finish-rule [value=keep]");
    await idle();
    assert.deepEqual((await read("controls"))[0],["pause","keep",8]);
    await click("#control-rule");
    await idle();
    assert.equal((await read("controls")).at(-1)[0],"resume");
    report.checks.push("one-shot matching, disabled draft save, editable draft priority, independent configuration review, explicit dormant save, snapshot inspection and archival, read-only runtime readiness and startup recovery history, hypothetical ranked preview, rule choices and resume");
    const writesBeforeUnconfirmed = (await read("writes")).length;
    await p.evaluate(()=>{fixture.unconfirmedScenario=true;});
    await preview("performance");
    await click("#apply-preview");
    await idle();
    assert.match(await p.locator("#scenario-outcome-message").textContent(),/无法确认是否已切换/);
    assert.equal(await p.locator(card("performance")).isDisabled(),true);
    assert.equal((await read("writes")).length,writesBeforeUnconfirmed+1);
    await click("#scenario-recheck");
    await idle();
    assert.match(await p.locator("#scenario-outcome-message").textContent(),/已核对，当前正在使用/);
    assert.equal(await p.locator(card("performance")).isDisabled(),false);
    assert.equal((await read("writes")).length,writesBeforeUnconfirmed+1);
    await p.evaluate(()=>{fixture.unconfirmedScenario=false;});
    await p.evaluate(()=>{fixture.partial=true;});
    await preview("performance");
    await click("#apply-preview");
    await idle();
    assert.match(await p.locator("#scenario-outcome-message").textContent(),/权限不足/);
    for (const value of ["partial","failed","ready"]) {
      await p.evaluate(v=>{fixture.overview=v;},value);
      await click("#live-plan");
      await p.locator("#panel").getByRole("button",{name:"刷新并核对"}).click();
      await idle();
      if(value!=="ready") {
        assert.equal(await p.locator("#active-plan").textContent(),"无法确认");
        assert.equal(await p.locator(card("quiet")).isDisabled(),true);
        await checkFrame(value);
      }
    }
    await p.emulateMedia({forcedColors:"active",reducedMotion:"reduce"});
    await preview("performance");
    await p.locator("#cancel-preview").focus();
    await shot("home-contrast");
    await p.keyboard.press("Escape");
    await p.emulateMedia({forcedColors:"none"});
    await p.evaluate(()=>{document.documentElement.dataset.dark="true";});
    await shot("home-dark");
    report.checks.push("partial apply, read failure and refresh, forced colors and dark mode");
    await p.evaluate(()=>{document.documentElement.dataset.dark="false";fixture.partial=false;});
    await click("#mode-pro");
    await p.waitForFunction(()=>document.documentElement.dataset.mode==="pro");
    if (await p.locator("#back-editor").isVisible()) await click("#back-editor");
    await primaryNav.getByRole("button", {name:"电源计划"}).click();
    if (await p.locator("#browse-plans").isVisible()) await click("#browse-plans");
    await click("[data-tool=compare]");
    await idle();
    const compare = async (scenario, index=1) => {
      await p.evaluate(value=>{fixture.compareCase=value;}, scenario);
      await p.locator(".compare-plans select").last().selectOption({index});
      await idle();
    };
    await p.locator(".compare-plans select").first().selectOption({index:0});
    await idle();
    await compare("same",1);
    assert.equal(await p.locator(".compare-count").textContent(),"未发现不同的设置");
    await compare("same",0);
    assert.match(await p.locator(".compare-count").textContent(),/不同的计划/);
    await compare("three");
    assert.equal(await p.locator(".compare-count").textContent(),"共 3 项差异");
    assert.equal(await p.locator(".comparison h3").count(),3);
    assert.equal(await p.locator(".compare-side").count(),5);
    assert.doesNotMatch(await p.locator(".comparison").first().textContent(),/插电|00000000/);
    assert.match(await p.locator(".comparison").first().textContent(),/电池/);
    assert.match(await p.locator(".comparison").last().textContent(),/未提供/);
    await shot("compare-three");
    await compare("missing-side");
    assert.equal(await p.locator(".compare-count").textContent(),"共 1 项已确认差异；2 项含无法核对的值");
    // The earlier partial save and retry changed these shared fixture indices.
    const missingAc = p.locator(".comparison").filter({hasText:"关闭显示器时间"});
    assert.match(await missingAc.locator(".compare-side").first().textContent(),/插电.*31.*无法核对/);
    assert.match(await missingAc.locator(".compare-side").last().textContent(),/电池.*10.*11/);
    const missingDc = p.locator(".comparison").filter({hasText:"睡眠时间"});
    assert.equal(await missingDc.locator(".compare-side").count(),1);
    assert.match(await missingDc.locator(".compare-side").textContent(),/电池.*19.*无法核对/);
    const oldSize=p.viewportSize();
    await p.setViewportSize({width:420,height:460});
    await checkFrame("narrow comparison");
    await shot("compare-narrow");
    await p.setViewportSize(oldSize);
    for (const scenario of ["fail","empty"]) {
      await compare(scenario);
      assert.equal(await p.locator(".compare-count").textContent(),"");
      assert.match(await p.locator(".compare-results").textContent(),/无法读取.*重试/);
      assert.equal(await p.locator(".comparison").count(),0);
    }
    await p.evaluate(()=>{fixture.compareCase="many";});
    await click(".compare-results button");
    await idle();
    assert.equal(await p.locator(".comparison").count(),8);
    await click(".pager button:last-child");
    assert.match(await p.locator(".pager span").textContent(),/2 \/ 4/);
    assert.equal(await p.locator(".comparison").first().locator("h3").count(),1);
    await p.evaluate(()=>{fixture.compareCase=null;});
    await click("#close-panel");
    await click("[data-tool=advanced]");
    await idle();
    await p.locator("#category-nav button").first().click();
    await p.locator("#setting-count").getByText("26 项",{exact:true}).waitFor();
    for (let i=0;i<10;i++) {
      await p.locator("#setting-list .parameter-row").nth(i).locator("[data-side=ac]").fill(String(40+i));
    }
    await shot("advanced-with-drafts");
    await click("#save-all");
    await shot("draft-review");
    await checkFrame("draft review");
    const perPage = await p.locator("#draft-changes li").count();
    assert.ok(perPage > 0 && perPage < 10);
    const changes = p.locator("#draft-changes");
    await changes.locator("li").last().scrollIntoViewIfNeeded();
    assert.ok(await changes.evaluate(list => {
      const tail = list.lastElementChild.getBoundingClientRect();
      const box = list.getBoundingClientRect();
      return tail.top < box.bottom && tail.bottom > box.top && list.scrollWidth <= list.clientWidth + 1;
    }));
    await click("#draft-pages button:last-child");
    assert.equal(await p.locator("#draft-changes").evaluate(n=>n.start),perPage+1);
    await p.keyboard.press("Escape");
    assert.equal(await p.evaluate(()=>parameterEditor.current().drafts.size),10);
    assert.equal(await p.evaluate(()=>document.activeElement.id),"save-all");
    await click("#back-editor");
    if (await p.locator("#browse-plans").isVisible()) await click("#browse-plans");
    await click("#more-tools");
    await click('#tools-menu [data-tool=visibility]');
    await idle();
    await p.setViewportSize({width:364,height:361});
    await p.locator("#vis-search").fill("设置选项");
    await p.locator("#vis-list button").first().waitFor({state:"visible"});
    await checkFrame("visibility narrow");
    await shot("visibility-small");
    await click("#close-panel");
    await click('[data-tool=advanced]');
    await idle();
    for (const viewport of [{width:364,height:361},{width:604,height:301}]) {
      await p.setViewportSize(viewport);
      assert.equal(await p.evaluate(()=>parameterEditor.current().drafts.size),10);
      await shot("draft-retained-"+viewport.width);
      await checkFrame("retained drafts "+viewport.width);
    }
    await p.setViewportSize({width:364,height:361});
    await click("#discard-drafts");
    assert.equal(await p.evaluate(()=>parameterEditor.current().drafts.size),0);
    await click("#back-editor");
    if (await p.locator("#browse-plans").isVisible()) await click("#browse-plans");
    await click("#more-tools");
    await click("[data-tool=diagnostics]");
    await idle();
    await checkFrame("diagnostics narrow");
    assert.deepEqual(await p.locator(".diagnostics-content h3").allTextContents(),
      ["可能阻止睡眠的程序","上次唤醒来源","计划唤醒时间","设备支持的睡眠状态"]);
    await shot("diagnostics");
    await click("#close-panel");
    await click("#settings-button");
    await click('#settings-nav [data-tab="rules"]');
    await idle();
    await checkFrame("wizard narrow");
    await click("#settings-close");
    report.checks.push("comparison and draft paging, visibility navigation, diagnostics and rule actions in minimum height");
    await p.evaluate(async () => {
      await desktopEvent({type:"visibility", visible:false});
      for (const plan of fixture.plans) plan.active = plan === fixture.plans[1];
      await desktopEvent({type:"activate", plan:fixture.plans[2].id, expected:fixture.plans[1].id});
    });
    assert.equal(await p.locator("#active-plan").textContent(),"渲染");
    await p.evaluate(() => {
      desktopEvent({type:"visibility", visible:true});
      desktopEvent({type:"open", tool:"behavior"});
    });
    await p.locator("#settings #rule-runtime").waitFor({state:"visible"});
    await idle();
    assert.equal(await p.locator("#rule-runtime").textContent(),"正在等待 game.exe");
    assert.match(await p.locator("#configure-rule").getAttribute("aria-label"),/正在等待 game\.exe/);
    await click("#settings-close");
    await p.evaluate(()=>desktopEvent({type:"open", tool:"pause"}));
    assert.equal((await read("controls")).at(-1)[0],"pause");
    await p.evaluate(()=>desktopEvent({type:"open", tool:"resume"}));
    assert.equal((await read("controls")).at(-1)[0],"resume");
    report.checks.push("tray respects current menu plan, panel request survives show refresh, pause and resume");
    await p.close();

    // Separate renderer: the sequence builder must not save, scan, or change
    // the concurrent legacy rule editor or current Windows plan.
    const seq = await testPage();
    const testState = () => seq.evaluate(() => ({
      writes:fixture.writes,scans:fixture.scans,enabled:fixture.settings.AutoSwitch.Enabled,
      drafts:fixture.ruleDrafts,plan:fixture.plans.find(p=>p.active).id,
      calls:fixture.sequenceCalls,
    }));
    const IDs = await seq.evaluate(() => {
      const [a,b,c] = fixture.plans.map(p=>p.id);
      const make = (i,name,kind,value,target) => ({
        id:"00000000-0000-4000-8000-"+String(i).padStart(12,"0"),order:i,
        name,target,enabled:false,restore:"previous",restore_plan:null,cooldown:8,matches:[{kind,value}]
      });
      const [game,render,pathRule] = fixture.ruleDrafts = [
        make(1,"游戏优先","name","game.exe",c),
        make(2,"渲染","name","render.exe",b),
        make(3,"仅路径匹配","path","C:\\分类\\机密\\private.exe",c),
      ];
      fixture.draftRevision=4;
      const policy={restore_rule:render.id,restore_target:a,restore_basis:"previous",cooldown_seconds:8};
      const row=(at,before,after,attrs={})=>({at_seconds:at,active_before:before,active_after:after,
        status:"idle",reason:"no_match",explanation:"no_match",winner:null,waiting:[],previous_winner:null,
        unverified_rule:null,manual_plan:null,...policy,...attrs});
      fixture.sequenceReply={status:"preview_ready",initial_plan:a,
        plan_names:Object.fromEntries(fixture.plans.map(p=>[p.id,p.name])),
        steps:[
          row(0,a,b,{status:"switch",reason:"first_winner",explanation:"first_winner",winner:render.id}),
          row(5,b,b,{status:"keep",reason:"handoff",explanation:"same_winner",winner:render.id}),
          row(10,b,c,{status:"switch",reason:"handoff",explanation:"handoff",winner:game.id,previous_winner:render.id,waiting:[render.id]}),
          row(15,c,c,{status:"cooldown",reason:"all_apps_exited",explanation:"all_apps_exited"}),
          row(20,c,c,{status:"blocked",reason:"target_missing",explanation:"target_missing",waiting:[render.id,game.id]}),
          row(25,c,c,{status:"blocked",reason:"higher_priority_unverified",explanation:"higher_priority_unverified",unverified_rule:pathRule.id}),
          row(30,c,a,{status:"held",reason:"manual_override",explanation:"manual_override",manual_plan:a}),
          row(35,a,a,{status:"released",reason:"manual_override",explanation:"manual_override"}),
        ]};
      return {a,b,c};
    });
    const before = await testState();
    await seq.setViewportSize({width:364,height:361});
    const dialog = seq.getByRole("dialog");
    const openRule = async () => {
      await seq.locator("#configure-rule").click();
      await dialog.getByText("独立规则草稿（不会运行）",{exact:true}).click();
    };
    await openRule();
    const entry = dialog.getByRole("button",{name:"启动与退出顺序预演",exact:true});
    await entry.focus();
    await seq.keyboard.press("Enter");
    const builder = dialog.getByRole("region",{name:"启动与退出顺序预演"});
    const start = builder.getByRole("button",{name:"开始顺序预演",exact:true});
    await start.waitFor();
    assert.equal(await builder.getByText("加入前台与供电条件（仅预演）",{exact:true}).count(),0);
    assert.equal(await builder.getByLabel("private.exe",{exact:true}).count(),1);
    assert.doesNotMatch(await builder.textContent(),/分类|机密|C:\\/);
    assert.equal(await builder.getByRole("spinbutton").count(),0);
    const append = builder.getByRole("button",{name:"在末尾添加步骤"});
    const remove = builder.getByRole("button",{name:"删除所选步骤"});
    const selector = builder.getByLabel("选择要编辑的步骤");
    const seconds = builder.getByLabel("时间（整数秒）");
    const manual = builder.getByLabel("模拟手动选择电源计划（可选）");
    const pick = name => builder.getByLabel(name,{exact:true});
    // A supported native animated select owns the first Escape. The sequence
    // retains its draft steps until the second explicit Escape dismisses it.
    if (await selector.evaluate(n => getComputedStyle(n).appearance === "base-select")) {
      await pick("render.exe").check();
      await append.click();
      const selectedStep = await selector.inputValue();
      await selector.click();
      await seq.waitForFunction(() => document.querySelector("#preferences select:open") !== null);
      await seq.keyboard.press("Escape");
      await seq.waitForFunction(() => document.querySelector("#preferences select:open") === null);
      assert.equal(await builder.isVisible(), true);
      assert.equal(await selector.inputValue(), selectedStep);
      assert.equal(await seconds.inputValue(), "5");
      assert.equal(await pick("render.exe").isChecked(), true);
      await seq.keyboard.press("Escape");
      await builder.waitFor({state:"hidden"});
      assert.equal(await entry.evaluate(n=>n===document.activeElement),true);
      await entry.click();
      await start.waitFor();
    }
    await pick("render.exe").check();
    await append.click();
    assert.equal(await seconds.inputValue(),"5");
    assert.equal(await pick("render.exe").isChecked(),true);
    await seconds.fill("0");
    assert.equal(await start.getAttribute("aria-disabled"),"true");
    await seconds.fill("601");
    assert.equal(await start.getAttribute("aria-disabled"),"true");
    assert.equal((await testState()).calls.length,0);
    await seconds.fill("5");
    await append.click();
    await pick("game.exe").check();
    await append.click();
    await pick("game.exe").uncheck();
    await pick("render.exe").uncheck();
    await append.click();
    await pick("game.exe").check();
    await pick("render.exe").check();
    await append.click();
    await pick("game.exe").uncheck();
    await pick("render.exe").uncheck();
    await pick("private.exe").check();
    await append.click();
    await pick("private.exe").uncheck();
    await pick("game.exe").check();
    await manual.selectOption(IDs.a);
    await append.click();
    assert.equal(await manual.inputValue(),"");
    await pick("game.exe").uncheck();
    for (let i=8;i<12;i++) await append.click();
    assert.equal(await append.isDisabled(),true);
    for (let i=12;i>8;i--) await remove.click();
    assert.equal(await selector.locator("option").count(),8);
    assert.equal(await seq.evaluate(()=>document.activeElement.tagName),"SELECT");
    await start.focus();
    await seq.keyboard.press("Enter");
    const output=builder.getByRole("region",{name:"顺序预演结果"});
    const results=output.locator("li");
    const timeLine = output.getByRole("heading",{name:"模拟时间线"});
    await timeLine.waitFor();
    assert.equal(await timeLine.evaluate(node=>node===document.activeElement),true);
    assert.equal(await results.count(),8);
    assert.match(await results.nth(0).textContent(),/日常办公.*工作室.*本轮首次采用.*渲染/);
    assert.match(await results.nth(1).textContent(),/继续采用.*渲染/);
    assert.doesNotMatch(await results.nth(1).textContent(),/交接/);
    assert.match(await results.nth(2).textContent(),/从.*渲染.*交接给.*游戏优先.*未采用.*渲染.*恢复策略.*渲染.*日常办公.*冷却 8 秒/);
    assert.match(await results.nth(3).textContent(),/仍在等待冷却/);
    assert.match(await results.nth(4).textContent(),/目标计划不可用.*游戏优先.*渲染.*本步不据此恢复/);
    assert.doesNotMatch(await results.nth(4).textContent(),/没有匹配/);
    assert.match(await results.nth(5).textContent(),/匹配待核对.*仅路径匹配/);
    assert.match(await results.nth(6).textContent(),/渲染.*日常办公.*模拟手动选择.*接管.*本步不据此恢复/);
    assert.match(await results.nth(7).textContent(),/本轮结束，保留手动选择/);
    assert.doesNotMatch(await output.textContent(),/分类|机密|C:\\/);
    const request = (await testState()).calls[0];
    assert.deepEqual(request, [[
      {at_seconds:0,running:["render.exe"]},{at_seconds:5,running:["render.exe"]},
      {at_seconds:10,running:["render.exe","game.exe"]},{at_seconds:15,running:[]},
      {at_seconds:20,running:["game.exe","render.exe"]},{at_seconds:25,running:["private.exe"]},
      {at_seconds:30,running:["game.exe"],manual_plan:IDs.a},{at_seconds:35,running:[]}
    ],"4".padStart(64,"0")]);
    assert.deepEqual(await seq.evaluate(inspectFrame),[]);
    assert.equal(await builder.evaluate(node=>node.scrollWidth <= node.clientWidth+1),true);
    await seq.screenshot({path:path.join(out,"rule-sequence-narrow-MOCK.png")});
    await results.nth(2).locator("strong").scrollIntoViewIfNeeded();
    await seq.screenshot({path:path.join(out,"rule-sequence-handoff-MOCK.png")});
    // Editing invalidates an in-flight result; closing while still in flight
    // remains available by keyboard and never writes or displays a late result.
    await seq.evaluate(()=>{fixture.sequenceDelay=true;});
    await start.click();
    await seq.waitForFunction(()=>typeof fixture.releaseSequence==="function");
    await seconds.fill("36");
    await seq.evaluate(()=>{fixture.releaseSequence();delete fixture.releaseSequence;});
    assert.equal(await output.getByRole("heading").count(),0);
    await seconds.fill("35");
    await start.click();
    await seq.waitForFunction(()=>typeof fixture.releaseSequence==="function");
    await start.focus();
    await seq.keyboard.press("Escape");
    await builder.waitFor({state:"hidden"});
    assert.equal(await entry.evaluate(node=>node===document.activeElement),true);
    await seq.evaluate(()=>{fixture.releaseSequence();delete fixture.releaseSequence;fixture.sequenceDelay=false;});
    assert.equal(await output.getByRole("heading").count(),0);
    await entry.click();
    await start.waitFor();
    await seq.evaluate(()=>{fixture.draftRevision++;});
    await start.click();
    await builder.getByText("已存草稿已变化，请关闭预演并重新打开。",{exact:true}).waitFor();
    assert.equal(await output.getByRole("heading").count(),0);
    await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    await entry.click();
    await start.waitFor();
    await seq.evaluate(()=>{fixture.sequenceBlocked="write_unconfirmed";});
    await start.click();
    await builder.getByText("上次写入结果未确认，请先刷新核对。",{exact:true}).waitFor();
    assert.equal(await output.getByRole("heading").count(),0);
    await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    await entry.click();
    await start.waitFor();
    await seq.evaluate(()=> {
      fixture.sequenceBlocked=null;
      const view = fixture.sequenceReply;
      const [first,cooling] = [view.steps[0],view.steps[3]];
      view.steps = [first,{...cooling,at_seconds:5,active_before:first.active_after,active_after:first.active_after},
        {...cooling,at_seconds:15,status:"switch",reason:"restore",explanation:"restore",
          active_before:first.active_after,active_after:view.initial_plan}];
    });
    await pick("render.exe").check();
    await append.click();
    await pick("render.exe").uncheck();
    await append.click();
    await seconds.fill("15");
    await start.click();
    await timeLine.waitFor();
    assert.match(await results.nth(2).textContent(),/工作室.*日常办公.*冷却结束，本步模拟恢复/);
    await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    const ruleIDs = await seq.evaluate(() => {
      fixture.conditionCapability=true;
      const view=fixture.sequenceReply;
      const [game,render]=fixture.ruleDrafts;
      const [a,,c] = fixture.plans.map(p=>p.id);
      const [first,cooling] = view.steps;
      const finding=(rule,app_match,power,app_state,power_state)=>({
        rule_id:rule.id,app_match,power,app_state,power_state,
        state:app_state==="not_matched"||power_state==="not_met"?"not_matched":
          app_state==="unverified"||power_state==="unverified"?"unverified":"matched"
      });
      const row=(at, status, reason, before, after, app, power, renderPower, fields={})=>({
        ...cooling,at_seconds:at,status,reason,explanation:reason,active_before:before,active_after:after,
        restore_rule:game.id,condition_findings:[finding(game,"foreground","ac",app,power),
          finding(render,"running","battery","not_matched",renderPower)],...fields
      });
      view.steps=[
        row(0,"switch","first_winner",a,c,"matched","met","not_met",{winner:game.id}),
        row(5,"cooldown","conditions_not_met",c,c,"not_matched","met","not_met"),
        row(10,"blocked","higher_priority_unverified",c,c,"matched","unverified","unverified",{unverified_rule:game.id}),
        row(15,"cooldown","conditions_not_met",c,c,"matched","not_met","met"),
        row(20,"held","manual_override",c,a,"not_matched","not_met","met",{manual_plan:a}),
        row(25,"held","manual_override",a,a,"matched","met","not_met"),
        row(30,"cooldown","all_apps_exited",a,a,"not_matched","met","not_met"),
        row(35,"cooldown","all_apps_exited",a,a,"not_matched","met","not_met"),
        row(40,"released","manual_override",a,a,"not_matched","unverified","not_met"),
      ];
      return [game.id,render.id];
    });
    await entry.click();
    await start.waitFor();
    await builder.getByText("加入前台与供电条件（仅预演）",{exact:true}).focus();
    await seq.keyboard.press("Enter");
    await builder.getByLabel("应用条件").selectOption("foreground");
    await builder.getByLabel("供电条件").selectOption("ac");
    await builder.getByLabel("要设条件的草稿").selectOption(ruleIDs[1]);
    await builder.getByLabel("供电条件").selectOption("battery");
    const foreground = builder.getByLabel("模拟前台窗口");
    const supply = builder.getByLabel("模拟供电",{exact:true});
    await pick("game.exe").check();
    assert.deepEqual(await foreground.locator("option").allTextContents(),["前台无法核对","其他窗口","game.exe"]);
    await foreground.selectOption("game.exe");
    await supply.selectOption("ac");
    await append.click();
    await foreground.focus();
    await seq.keyboard.press("ArrowUp");
    if (await foreground.evaluate(n => getComputedStyle(n).appearance === "base-select")) {
      await seq.waitForFunction(() => document.querySelector("#preferences select:open") !== null);
      assert.equal(await foreground.inputValue(),"game.exe");
      await seq.keyboard.press("ArrowUp");
      await seq.keyboard.press("Enter");
      await seq.waitForFunction(() => document.querySelector("#preferences select:open") === null);
    }
    assert.equal(await foreground.inputValue(),"@other");
    await append.click();
    await foreground.selectOption("game.exe");
    await supply.selectOption("");
    await append.click();
    await supply.selectOption("battery");
    await append.click();
    await foreground.selectOption("@other");
    await manual.selectOption(IDs.a);
    await append.click();
    await foreground.selectOption("game.exe");
    await supply.selectOption("ac_no_battery");
    await append.click();
    await pick("game.exe").uncheck();
    assert.equal(await foreground.inputValue(),"");
    assert.equal(await foreground.locator("option",{hasText:"game.exe"}).count(),0);
    await append.click();
    await append.click();
    await supply.selectOption("no_battery");
    await start.click();
    await timeLine.waitFor();
    assert.equal(await results.count(),9);
    assert.match(await results.nth(1).textContent(),/条件不再满足.*前台：不满足.*接通电源：满足/);
    assert.doesNotMatch(await results.nth(1).textContent(),/应用已退出/);
    assert.match(await results.nth(2).textContent(),/优先规则的匹配无法核对.*接通电源：待核对/);
    assert.match(await results.nth(3).textContent(),/条件不再满足.*使用电池：满足/);
    for(const i of [4,5]) {
      assert.match(await results.nth(i).textContent(),/由手动选择接管.*本步不据此恢复/);
      assert.doesNotMatch(await results.nth(i).textContent(),/本步模拟恢复|本轮结束/);
    }
    assert.match(await results.nth(6).textContent(),/匹配应用已退出/);
    assert.match(await results.nth(8).textContent(),/保留手动选择.*接通电源：待核对.*使用电池：不满足/);
    const [conditionSteps,conditionRev,configured] = (await testState()).calls.at(-1);
    assert.equal(conditionRev,"5".padStart(64,"0"));
    assert.deepEqual(configured,[{rule_id:ruleIDs[0],app_match:"foreground",power:"ac"},
      {rule_id:ruleIDs[1],app_match:"running",power:"battery"}]);
    assert.deepEqual(conditionSteps[0],{at_seconds:0,running:["game.exe"],
      foreground:{status:"app",name:"game.exe"},power:{source:"ac",battery_present:null}});
    assert.deepEqual(conditionSteps[4],{at_seconds:20,running:["game.exe"],manual_plan:IDs.a,
      foreground:{status:"other"},power:{source:"battery",battery_present:true}});
    assert.equal(conditionSteps[6].foreground,null);
    assert.deepEqual(conditionSteps[8].power,{source:null,battery_present:false});
    assert.deepEqual(await seq.evaluate(inspectFrame),[]);
    await results.nth(1).locator("strong").scrollIntoViewIfNeeded();
    await seq.screenshot({path:path.join(out,"rule-sequence-conditions-MOCK.png")});
    const consistent = await seq.evaluate(()=>structuredClone(fixture.sequenceReply.steps[0]));
    for (const changed of [{winner:ruleIDs[1]}, {waiting:[ruleIDs[1]]}, {unverified_rule:ruleIDs[0]}]) {
      await seq.evaluate(row=>{fixture.sequenceReply.steps[0]=row;},{...consistent,...changed});
      await start.click();
      await builder.getByText(/没有展示这一轮计划变化/).waitFor();
      assert.equal(await timeLine.count(),0);
    }
    await seq.evaluate(row=>{fixture.sequenceReply.steps[0]=row;},consistent);
    await start.click();
    await timeLine.waitFor();
    assert.match(await results.first().textContent(),/本轮首次采用.*游戏优先.*满足条件/);
    await seq.evaluate(()=>{fixture.sequenceReply.steps[0].condition_findings=[];});
    await start.click();
    await builder.getByText(/没有展示这一轮计划变化/).waitFor();
    assert.equal(await timeLine.count(),0);
    await seq.evaluate(()=>{
      fixture.sequenceReply.steps[0].condition_findings=fixture.sequenceReply.steps[1].condition_findings;
      fixture.sequenceDelay=true;
    });
    await start.click();
    await seq.waitForFunction(()=>typeof fixture.releaseSequence==="function");
    await supply.selectOption("ac");
    await seq.evaluate(()=>{fixture.releaseSequence();delete fixture.releaseSequence;fixture.sequenceDelay=false;});
    assert.equal(await timeLine.count(),0);
    await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    await seq.evaluate(()=>{fixture.conditionCapability="true";});
    await entry.click();
    await start.waitFor();
    assert.equal(await builder.getByText("加入前台与供电条件（仅预演）",{exact:true}).count(),0);
    await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    // A shared, newer draft-list observation outranks an opening read still
    // in flight, even when neither result changes the draft revision.
    for (const newCapability of [undefined, true]) {
      await seq.evaluate(newCapability=>{
        const original = api.list_auto_rule_drafts;
        fixture.conditionCapability = newCapability === true ? undefined : true;
        api.list_auto_rule_drafts = async () => {
          api.list_auto_rule_drafts = original;
          const oldBook = await original();
          fixture.conditionCapability = newCapability;
          return new Promise(resolve=>{fixture.releaseDraftBook=()=>resolve(oldBook);});
        };
      }, newCapability);
      await entry.focus();
      await seq.keyboard.press("Enter");
      await seq.waitForFunction(()=>typeof fixture.releaseDraftBook==="function");
      assert.equal(await start.count(),0);
      const reloadDrafts = dialog.getByRole("button",{name:"查看已存草稿",exact:true});
      await reloadDrafts.focus();
      await seq.keyboard.press("Enter");
      await start.waitFor();
      await seq.evaluate(()=>{fixture.releaseDraftBook();delete fixture.releaseDraftBook;});
      const conditionEntry = builder.getByText("加入前台与供电条件（仅预演）",{exact:true});
      assert.equal(await conditionEntry.count(), newCapability ? 1 : 0);
      if (newCapability) {
        await conditionEntry.focus();
        await seq.keyboard.press("Enter");
        await builder.getByLabel("应用条件").selectOption("foreground");
        await pick("game.exe").check();
        await builder.getByLabel("模拟前台窗口").selectOption("game.exe");
      }
      const n = (await testState()).calls.length;
      await start.focus();
      await seq.keyboard.press("Enter");
      await seq.waitForFunction(n=>fixture.sequenceCalls.length > n,n);
      const last = (await testState()).calls.at(-1);
      assert.equal(last.length,newCapability ? 3 : 2);
      assert.equal(last[1],"5".padStart(64,"0"));
      if (newCapability) {
        assert.deepEqual(last[2],[{rule_id:ruleIDs[0],app_match:"foreground",power:"any"}]);
      }
      await builder.getByRole("button",{name:"关闭顺序预演"}).click();
    }
    await seq.locator("#settings-close").click();
    await seq.evaluate(()=>{delete api.preview_saved_auto_rule_sequence;});
    await openRule();
    await dialog.getByText("当前桌面连接不支持启动与退出顺序预演。",{exact:true}).waitFor();
    assert.equal(await entry.count(),0);
    assert.equal(await dialog.getByRole("button",{name:"假设启用全部草稿并预演"}).isVisible(),true);
    const {calls,...after}=await testState();
    assert.equal(calls.length,15);
    assert.deepEqual(after,{writes:before.writes,scans:before.scans,enabled:before.enabled,drafts:before.drafts,plan:before.plan});
    report.checks.push("read-only rule sequence handles conditional foreground/supply, true exits and persistent takeover, rejects incomplete evidence, and retains two-argument legacy compatibility");
    const savedPaths = dialog.getByRole("button",{name:"查看已存草稿",exact:true});
    await savedPaths.click();
    const copyPath = dialog.getByRole("button",{name:"载入路径副本 仅路径匹配",exact:true});
    await copyPath.waitFor();
    assert.equal(await copyPath.isDisabled(),true);
    await seq.locator("#settings-close").click();
    await seq.evaluate(() => {
      fixture.pathSaves = [];
      api.save_auto_rule_path_draft = async (name, draft) => {
        fixture.pathSaves.push([name,draft]);
        const rules = fixture.ruleDrafts;
        rules.push({...rules.at(-1),name,id:fixture.plans[0].id,order:rules.length+1,
          target:draft.TargetPlan,matches:draft.Paths.map(value=>({kind:"path",value}))});
        fixture.draftRevision++;
        return {...await api.list_auto_rule_drafts(),status:"saved",activation_available:false};
      };
    });
    await openRule();
    await savedPaths.click();
    await copyPath.click();
    const pathEditor = dialog.locator("#rule-path-draft");
    const pathInput = pathEditor.getByRole("textbox",{name:"完整 EXE 路径（每行一个）",exact:true});
    const savePath = pathEditor.getByRole("button",{name:"另存为完整路径草稿",exact:true});
    assert.equal(await pathInput.inputValue(),"C:\\分类\\机密\\private.exe");
    assert.equal(await seq.evaluate(()=>fixture.mark),true);
    assert.equal(await seq.locator("#rule-target-plan").inputValue(),"");
    await pathInput.fill("private.exe");
    await savePath.click();
    await dialog.getByText(/请填写本机 EXE 完整路径/).waitFor();
    assert.deepEqual(await seq.evaluate(()=>fixture.pathSaves),[]);
    await pathInput.fill("C:\\Games\\Other\\private.exe");
    await savePath.click();
    await dialog.getByText(/已另存为停用的完整路径草稿/).waitFor();
    assert.equal(await seq.evaluate(()=>fixture.mark),false);
    const [sent] = await seq.evaluate(()=>fixture.pathSaves);
    assert.deepEqual(sent,["仅路径匹配 副本",{Paths:["C:\\Games\\Other\\private.exe"],FileNames:[],
      TargetPlan:IDs.c,Restore:"previous",RestorePlan:null,CooldownSeconds:8,IntervalSeconds:4}]);
    const pathAfter = await testState();
    assert.deepEqual(pathAfter.drafts.slice(0,-1),before.drafts);
    assert.deepEqual(pathAfter.scans,before.scans);
    assert.deepEqual(pathAfter.writes,before.writes);
    assert.equal(pathAfter.enabled,before.enabled);
    assert.equal(pathAfter.plan,before.plan);
    await copyPath.click();
    await pathInput.fill("C:\\Games\\Late\\private.exe");
    await seq.evaluate(() => {
      api.save_auto_rule_path_draft = () => new Promise(resolve => {
        fixture.latePathSave = async () => resolve({
          ...await api.list_auto_rule_drafts(),status:"saved",activation_available:false,
        });
      });
    });
    await savePath.click();
    await seq.waitForFunction(()=>typeof fixture.latePathSave==="function");
    await seq.evaluate(async () => {
      for (const visible of [false,true]) {
        window.desktopVisible = visible;
        window.dispatchEvent(new Event("ppm-desktop-visibility"));
      }
      await fixture.latePathSave();
    });
    await dialog.getByText(/请先查看已存草稿，不要直接重试/).waitFor();
    assert.equal(await pathInput.inputValue(),"C:\\Games\\Late\\private.exe");
    assert.equal(await seq.evaluate(()=>fixture.mark),true);
    report.checks.push("local full-path draft copy retains path semantics and explicit disabled save without touching the live filename rule");
    const removeDraft = dialog.getByRole("button",{name:"删除草稿 仅路径匹配",exact:true});
    const deletedId = pathAfter.drafts.find(row => row.name === "仅路径匹配").id;
    assert.equal(await removeDraft.count(),0); // Older bridge cannot delete.
    await seq.evaluate(() => {
      fixture.deletions = [];
      api.delete_auto_rule_draft_locally = async (id,revision) => {
        fixture.deletions.push([id,revision]);
        if (fixture.deleteDraftReply === "lost") throw Error("private local exception");
        if (fixture.deleteDraftReply !== "deleted") return {status:"cancelled"};
        fixture.ruleDrafts = fixture.ruleDrafts.filter(row => row.id !== id);
        fixture.draftRevision++;
        return {status:"deleted",deleted_id:id,revision:(await api.list_auto_rule_drafts()).revision};
      };
    });
    await savedPaths.click();
    await removeDraft.click();
    await dialog.getByText("已取消，未删除草稿。",{exact:true}).waitFor();
    assert.deepEqual((await testState()).drafts,pathAfter.drafts);
    await seq.evaluate(()=>{fixture.deleteDraftReply="lost";});
    await removeDraft.click();
    await dialog.getByText("未能核对删除结果。请先查看已存草稿，不要直接重试。",{exact:true}).waitFor();
    assert.equal(await removeDraft.count(),0);
    assert.deepEqual((await testState()).drafts,pathAfter.drafts);
    await savedPaths.click();
    const revision = await seq.evaluate(async() => (await api.list_auto_rule_drafts()).revision);
    await seq.evaluate(()=>{fixture.deleteDraftReply="deleted";});
    await removeDraft.click();
    await dialog.getByText("已删除停用草稿。正在运行的规则、待用配置和电源计划未变。",{exact:true}).waitFor();
    assert.deepEqual(await seq.evaluate(()=>fixture.deletions.at(-1)),[deletedId,revision]);
    assert.deepEqual(await testState(),{...pathAfter,drafts:pathAfter.drafts.filter(row=>row.id!==deletedId)});
    assert.equal(await pathInput.inputValue(),"C:\\Games\\Late\\private.exe");
    assert.equal(await seq.evaluate(()=>fixture.mark),true);
    report.checks.push("delete confirms a single stopped draft, clears uncertain results without replay, and preserves live state, other ranks and local edits");
    const editRule = dialog.getByRole("button",{name:"编辑此草稿 渲染",exact:true});
    assert.equal(await editRule.count(),0);
    await seq.evaluate(() => {
      fixture.edits = [];
      api.update_auto_rule_draft_locally = async (id, revision, name, draft) => {
        fixture.edits.push([id,revision,name,draft]);
        if (fixture.editDraftReply === "lost") throw Error("private local exception");
        if (fixture.editDraftReply === "path_downgrade") return {status:"path_downgrade"};
        const row = fixture.ruleDrafts.find(item => item.id === id);
        Object.assign(row,{name,matches:draft.FileNames.map(value=>({kind:"name",value}))});
        fixture.draftRevision++;
        return {status:"updated",updated_id:id,draft:row,revision:(await api.list_auto_rule_drafts()).revision};
      };
      fixture.editDraftReply = "path_downgrade";
    });
    await savedPaths.click();
    await dialog.getByRole("button",{name:"编辑此草稿 仅路径匹配 副本",exact:true}).click();
    const pathEditSave = pathEditor.getByRole("button",{name:"保存此草稿的修改",exact:true});
    await pathEditor.getByRole("textbox",{name:"文件名匹配（每行一个）",exact:true}).fill("private.exe");
    await pathEditSave.click();
    await dialog.getByText(/不能新增范围更宽的文件名匹配/).waitFor();
    assert.equal(await pathInput.inputValue(),"C:\\Games\\Other\\private.exe");
    assert.equal(await pathEditSave.isEnabled(),true);
    await seq.evaluate(()=>{fixture.edits=[]; fixture.editDraftReply="lost";});
    const editBefore = await testState();
    const editRevision = await seq.evaluate(async()=> (await api.list_auto_rule_drafts()).revision);
    await editRule.click();
    const editName = pathEditor.getByRole("textbox",{name:"草稿名称",exact:true});
    const matchName = pathEditor.getByRole("textbox",{name:"文件名匹配（每行一个）",exact:true});
    const saveEdit = pathEditor.getByRole("button",{name:"保存此草稿的修改",exact:true});
    assert.equal(await editName.inputValue(),"渲染");
    assert.equal(await pathInput.inputValue(),"");
    await editName.fill("渲染新版");
    await matchName.fill("new-render.exe");
    await saveEdit.click();
    await dialog.getByText(/未收到可核对的保存结果/).waitFor();
    assert.equal(await editName.inputValue(),"渲染新版");
    assert.equal(await saveEdit.isDisabled(),true);
    assert.equal(await editRule.count(),0);
    assert.equal(await seq.evaluate(()=>fixture.edits.length),1);
    await savedPaths.click();
    await editRule.click();
    await editName.fill("渲染新版");
    await matchName.fill("new-render.exe");
    await seq.evaluate(()=>{fixture.editDraftReply="updated";});
    await saveEdit.click();
    await dialog.getByText(/已更新停用草稿/).waitFor();
    const edited = editBefore.drafts.find(row=>row.name==="渲染");
    const edits = await seq.evaluate(()=>fixture.edits);
    assert.deepEqual(edits.at(-1),[edited.id,editRevision,"渲染新版",{
      Paths:[],FileNames:["new-render.exe"],TargetPlan:IDs.b,Restore:"previous",
      RestorePlan:null,CooldownSeconds:8,IntervalSeconds:4,
    }]);
    assert.deepEqual(await testState(),{...editBefore,drafts:editBefore.drafts.map(row=>row.id===edited.id ?
      {...row,name:"渲染新版",matches:[{kind:"name",value:"new-render.exe"}]} : row)});
    assert.equal(await seq.evaluate(()=>fixture.mark),false);
    report.checks.push("edit replaces only the selected stopped draft, keeps its identity and priority, and fences unknown receipts");
    await seq.close();

    // The shipped bridge can truthfully be present without an admitted runtime.
    // Exercise that route separately from an intentionally admitted mock bridge.
    {
      async function bindLocalSession(page, firstPhase) {
        await page.evaluate(initial=>{
          const x=fixture.localSession={phase:initial, calls:[], serial:0, review:null,
            reason:initial==="unavailable"?"runtime_not_admitted":"explicit_local_choice_required",
            status:initial==="unavailable"?"blocked":initial==="enabled_session"?"applied":"ready"};
          const result=(status,reason)=>({status,reason,phase:x.phase});
          const statusView=()=>({...result(x.status,x.reason),
            activation_available:x.phase==="selected_disabled"&&x.status!=="paused",
            keep_current_available:["selected_disabled","enabled_session","paused","frozen"].includes(x.phase)});
          api.local_rule_session_status=async()=>{
            x.calls.push(["status"]);
            return x.confirmPending ? result("busy","local_rule_session_busy") : statusView();
          };
          api.review_local_rule_session=async action=>{
            x.calls.push(["review",action]);
            if(x.phase==="unavailable")return statusView();
            if(action==="stop_restore"&&x.noRound)return result("blocked","no_enabled_round_to_restore");
            const token=(++x.serial).toString(16).padStart(32,"0");
            x.review={token,action};
            const title={select:"旧单规则监测将停止。待用配置保持停用。",enable:"仅本次运行启用。",
              stop_keep:"停止并保留当前计划。",stop_restore:"当前计划：工作室。本轮恢复目标：日常办公。"}[action];
            const view={...result("review_ready","read_only_review"),action,review_id:token,summary:title};
            if(x.delayReview) await new Promise(resolve=>{x.releaseReview=resolve;});
            return view;
          };
          api.cancel_local_rule_session=async token=>{
            x.calls.push(["cancel",token]);
            if(x.review?.token!==token)return result("blocked","review_stale");
            x.review=null;
            return result("cancelled","no_power_change");
          };
          api.confirm_local_rule_session=async token=>{
            x.calls.push(["confirm",token,x.review?.action]);
            if(x.review?.token!==token)return result("blocked","review_stale");
            const {action}=x.review;
            x.review=null;
            if(x.delayConfirm) {
              x.confirmPending=true;
              await new Promise(resolve=>{x.releaseConfirm=resolve;});
              x.confirmPending=false;
            }
            if(x.denyConfirm){x.denyConfirm=false;return result("cancelled","no_power_change");}
            if(x.expireConfirm){x.expireConfirm=false;return result("blocked","review_expired");}
            if(x.staleOn===action){
              x.staleOn=null;
              x.status="blocked";
              x.reason=action==="select"?"selection_review_stale":"enable_review_stale";
              return statusView();
            }
            if(x.unknownConfirm)return {status:"stopped",reason:"restored_and_stopped",phase:"stopped"};
            if(action==="select"){x.phase=x.status="selected_disabled";x.reason="separate_enable_required";}
            if(action==="enable"){x.phase=x.status="enabled_session";x.reason="no_write_until_tick";}
            if(action==="stop_keep"){x.phase=x.status="stopped_recovery_required";x.reason="write_outcome_unknown";}
            if(action==="stop_restore"){x.phase=x.status="stopped";x.reason="restored_and_stopped";}
            return result(x.status,x.reason);
          };
        },firstPhase);
      }
      const sessionPage = await testPage();
      await sessionPage.setViewportSize({width:364,height:361});
      const settings = sessionPage.getByRole("dialog");
      const library = settings.getByText("独立规则草稿（不会运行）",{exact:true});
      const openRules = async () => {
        await sessionPage.locator("#configure-rule").click();
        await library.click();
      };
      await openRules();
      assert.equal(await settings.getByText("本机多规则会话",{exact:true}).count(),0);
      assert.equal(await settings.getByRole("button",{name:"假设启用全部草稿并预演",exact:true}).isVisible(),true);
      await sessionPage.locator("#settings-close").click();
      await bindLocalSession(sessionPage,"unavailable");
      const readSession = () => sessionPage.evaluate(() => structuredClone(fixture.localSession.calls));
      const pane = settings.locator("#local-rule-session");
      const reveal = settings.getByText("本机多规则会话",{exact:true});
      const openPane = async () => { await openRules(); await reveal.click(); };
      const btn = name => pane.getByRole("button",{name,exact:true});
      const select = btn("核对并选择待用配置"), enable = btn("启用本次会话");
      const restore = btn("恢复本轮计划并停止"), keep = btn("停止并保留当前计划");
      const confirm = btn("继续到本机确认"), cancel = btn("取消本次核对"), refresh = btn("核对会话状态");
      const assertEmptyActions = async () => {
        for(const action of [select,enable,restore,keep,confirm]) assert.equal(await action.count(),0);
      };
      await openPane();
      await pane.getByText(/当前版本暂不可启用本机多规则/).waitFor();
      await assertEmptyActions();
      assert.deepEqual(await readSession(),[["status"]]);
      await pane.getByText(/当前版本暂不可启用本机多规则/).scrollIntoViewIfNeeded();
      await sessionPage.screenshot({path:path.join(out,"local-rule-session-production-gate-MOCK.png")});
      await sessionPage.evaluate(()=>{
        const x=fixture.localSession;
        x.phase="legacy";x.status="ready";x.reason="explicit_local_choice_required";
      });
      await refresh.click();
      await select.waitFor();
      await select.dispatchEvent("click");
      assert.equal((await readSession()).some(([action])=>action==="review"),false);
      await select.focus();
      await sessionPage.keyboard.press("Enter");
      await pane.getByText("旧单规则监测将停止。待用配置保持停用。",{exact:true}).waitFor();
      await confirm.dispatchEvent("click");
      assert.equal((await readSession()).some(([action])=>action==="confirm"),false);
      await cancel.click();
      await pane.getByText("已取消本次核对，未请求执行。",{exact:true}).waitFor();
      assert.equal((await readSession()).filter(([action])=>action==="cancel").length,1);
      await sessionPage.evaluate(()=>{fixture.localSession.delayReview=true;});
      await select.click();
      await sessionPage.waitForFunction(()=>typeof fixture.localSession.releaseReview==="function");
      await sessionPage.locator("#settings-close").click();
      await openPane();
      await select.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.delayReview=false;fixture.localSession.releaseReview();});
      await sessionPage.waitForFunction(()=>fixture.localSession.calls.filter(call=>call[0]==="cancel").length===2);
      assert.equal(await confirm.count(),0);
      await select.click();
      await confirm.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.expireConfirm=true;});
      await confirm.click();
      await pane.getByText("这次核对已过期，请重新选择操作。",{exact:true}).waitFor();
      assert.equal(await enable.count(),0);
      await select.click();
      await confirm.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.staleOn="select";});
      await confirm.click();
      await pane.getByText("待用配置或本机状态已变化，请重新选择。",{exact:true}).first().waitFor();
      await select.waitFor();
      await refresh.click();
      await pane.getByText("待用配置或本机状态已变化，请重新选择。",{exact:true}).waitFor();
      await select.waitFor();  // The retained native status must allow a new review.
      assert.equal(await confirm.count(),0);
      assert.equal(await enable.count(),0);
      await select.click();
      await confirm.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.denyConfirm=true;});
      await confirm.click();
      await pane.getByText("本次本机操作已取消，未执行此次切换。",{exact:true}).waitFor();
      await select.click();
      await confirm.waitFor();
      await confirm.focus();
      await sessionPage.keyboard.press("Enter");
      await pane.getByText("已选择待用配置，未启用、未切换电源计划。",{exact:true}).waitFor();
      assert.equal((await readSession()).filter(call=>call[2]==="enable").length,0);
      await enable.click();
      await confirm.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.staleOn="enable";});
      await confirm.click();
      await pane.getByText("确认期间本机状态已变化，未确认启用。",{exact:true}).first().waitFor();
      await enable.waitFor();
      await sessionPage.locator("#settings-close").click();
      await openPane();
      await pane.getByText("确认期间本机状态已变化，未确认启用。",{exact:true}).waitFor();
      await enable.waitFor();  // New pane, same retained stale response.
      assert.equal(await confirm.count(),0);
      await enable.click();
      await confirm.waitFor();
      await sessionPage.evaluate(()=>{fixture.localSession.delayConfirm=true;});
      await confirm.click();
      await sessionPage.waitForFunction(()=>fixture.localSession.confirmPending);
      await sessionPage.locator("#settings-close").click();
      await openPane();
      await pane.getByText(/会话正在处理，请稍后核对状态/).waitFor();
      await assertEmptyActions();
      await sessionPage.evaluate(()=>{fixture.localSession.delayConfirm=false;fixture.localSession.releaseConfirm();});
      await pane.getByText(/本次运行内多规则已启用/).waitFor();
      assert.equal(await pane.getByText(/本次确认没有切换计划/).count(),0); // Old panel's receipt was not reused.
      await sessionPage.evaluate(()=>{fixture.localSession.noRound=true;});
      await restore.click();
      await pane.getByText(/没有可以恢复的运行轮次/).waitFor();
      assert.equal(await confirm.count(),0);
      await sessionPage.evaluate(()=>{
        const x=fixture.localSession;
        x.reason="runtime_admission_lost";x.status="paused";
      });
      await refresh.click();
      await pane.getByText(/已失去写入条件/).waitFor();
      assert.equal(await restore.count(),0);
      await sessionPage.evaluate(()=>{
        const x=fixture.localSession;
        x.status="enabled_session";x.reason="no_write_until_tick"; // A later permissive packet cannot re-arm writes.
      });
      await refresh.click();
      await pane.getByText(/写入待核对/).waitFor();
      assert.equal(await restore.count(),0);
      assert.equal(await enable.count(),0);
      await keep.click();
      await confirm.waitFor();
      await confirm.click();
      await pane.getByText(/已停止监测，原有写入或恢复记录仍需核对/).waitFor();
      await assertEmptyActions();
      assert.deepEqual(await sessionPage.evaluate(inspectFrame),[]);
      assert.deepEqual(await sessionPage.evaluate(()=>({writes:fixture.writes,rules:fixture.rules,scans:fixture.scans})),
        {writes:[],rules:[],scans:[]});
      const attempts = (await readSession()).filter(([action])=>action==="confirm");
      assert.deepEqual(attempts.map(call=>call[2]),["select","select","select","select","enable","enable","stop_keep"]);
      assert.equal(new Set(attempts.map(call=>call[1])).size, attempts.length);
      await sessionPage.close();

      const restorePage = await testPage();
      await bindLocalSession(restorePage,"enabled_session");
      await restorePage.locator("#configure-rule").click();
      await restorePage.getByText("独立规则草稿（不会运行）",{exact:true}).click();
      await restorePage.getByText("本机多规则会话",{exact:true}).click();
      const stopPane=restorePage.locator("#local-rule-session");
      await stopPane.getByRole("button",{name:"恢复本轮计划并停止",exact:true}).click();
      await stopPane.getByText("当前计划：工作室。本轮恢复目标：日常办公。",{exact:true}).waitFor();
      assert.equal(await restorePage.evaluate(()=>fixture.localSession.calls.some(call=>call[0]==="confirm")),false);
      await stopPane.getByRole("button",{name:"继续到本机确认",exact:true}).click();
      await stopPane.getByText("已核对、恢复本轮计划并停止会话。",{exact:true}).waitFor();
      assert.deepEqual(await restorePage.evaluate(()=>fixture.localSession.calls.filter(call=>call[0]==="confirm").map(call=>call[2])),
        ["stop_restore"]);
      await restorePage.close();

      const uncertain = await testPage();
      await bindLocalSession(uncertain,"enabled_session");
      await uncertain.evaluate(()=>{fixture.localSession.unknownConfirm=true;});
      await uncertain.locator("#configure-rule").click();
      await uncertain.getByText("独立规则草稿（不会运行）",{exact:true}).click();
      await uncertain.getByText("本机多规则会话",{exact:true}).click();
      const uncertainPane=uncertain.locator("#local-rule-session");
      const findAction=name=>uncertainPane.getByRole("button",{name,exact:true});
      await findAction("停止并保留当前计划").click();
      await findAction("继续到本机确认").click();
      await uncertainPane.getByText(/没有收到可核对的本机回执/).waitFor();
      await uncertainPane.getByText(/本机会话写入待核对/).waitFor();
      assert.equal(await uncertainPane.getByText(/已核对、恢复本轮计划并停止会话/).count(),0);
      assert.equal(await findAction("恢复本轮计划并停止").count(),0);
      assert.equal(await findAction("停止并保留当前计划").isVisible(),true);
      assert.equal(await uncertain.evaluate(()=>fixture.localSession.calls.filter(call=>call[0]==="confirm").length),1);
      await uncertain.close();
      report.checks.push("local rule session status remains useful without admission; trusted select, separate enable, stop choices, fresh review after stale/expiry, unknown results, lost admission and late native receipts");
    }

    {
      const backupPage = await testPage();
      await backupPage.setViewportSize({width:364,height:460});
      const settings = backupPage.getByRole("dialog");
      const library = settings.getByText("独立规则草稿（不会运行）",{exact:true});
      const begin = async () => { await backupPage.locator("#configure-rule").click(); await library.click(); };
      await begin();
      assert.equal(await settings.locator("#rule-draft-backup").count(),0,"an old bridge has no backup action");
      await backupPage.locator("#settings-close").click();
      await backupPage.evaluate(() => {
        fixture.backupCalls=[];
        fixture.backupFiles=[];
        fixture.backupOutcome="cancelled";
        fixture.backupImports=[];
        fixture.backupImportOutcome="cancelled";
        fixture.backupLoads=[];
        fixture.backupDraftSaves=[];
        fixture.settings.AutoSwitch.Processes=["local-only.exe"];
        fixture.settings.AutoSwitch.TargetPlan=fixture.plans[0].id;
        const api=pywebview.api;
        api.preview_rule_draft_backup=async scope=>{
          fixture.backupCalls.push(scope);
          return {status:"review_ready",review_id:"mock-"+scope,scope,format_version:1,
            rule_count:scope==="redacted"?1:2,excluded_path_rules:scope==="redacted"?1:0,
            full_path_count:scope==="complete"?1:0};
        };
        api.export_rule_draft_backup=async (...args)=>{
          fixture.backupFiles.push(args);
          const outcome=fixture.backupOutcome;
          if(outcome==="lost") throw Error("private fixture path should not leak");
          if(outcome==="cleanup") return {status:"blocked",reason:"backup_cleanup_unconfirmed",scratch_prefix:".ppm-rule-backup-"};
          return outcome==="cancelled"?{status:"cancelled"}:{status:"exported",rule_count:2};
        };
        api.preview_rule_draft_backup_import=async (...args)=>{
          fixture.backupImports.push(args);
          const result=fixture.backupImportOutcome;
          if(result==="cancelled") return {status:"cancelled"};
          if(result==="invalid") return {status:"blocked",reason:"unsupported_backup_version"};
          const response={status:"preview_ready",read_only:true,persisted:false,scope:"redacted",can_review_count:1,needs_review_count:1,
            rows:[{order:1,state:"can_review_as_new",target_state:"verified",restore_state:"previous",target_id:fixture.plans[0].id,
                   path_count:0,local_label:{name:"规则 1",filenames:["game.exe"]}},
                  {order:2,state:"needs_review",target_state:"missing",restore_state:"unverified",path_count:1,
                   target_id:fixture.plans[2].id,issues:["paths_unverified","local_name_conflict"],
                   local_label:{name:"不显示的路径草稿",filenames:["ignored.exe"]},privatePath:"C:\\private\\ignored.exe"}]};
          if(result==="fresh") {
            response.can_review_count=2;
            response.rows.push({order:3,state:"can_review_as_new",target_state:"verified",restore_state:"previous"});
          }
          if(fixture.offerBackupLoad){
            response.load_review_id="mock-backup-editor";
            response.rows[0].editor_load_available=true;
          }
          if(fixture.delayBackupImport) {
            await new Promise(resolve=>{fixture.releaseBackupImport=resolve;});
          }
          return response;
        };
        api.load_rule_draft_from_backup=async (...args)=>{
          fixture.backupLoads.push(args);
          if(fixture.delayBackupLoad) await new Promise(resolve=>{fixture.releaseBackupLoad=resolve;});
          return {status:"draft_ready",read_only:true,persisted:false,activation_available:false,
            draft_name:"备份中的规则",save_id:"0123456789abcdef0123456789abcdef",
            draft:{Enabled:false,Processes:["game.exe"],TargetPlan:fixture.plans[1].id,Restore:"plan",
              RestorePlan:fixture.plans[0].id,CooldownSeconds:11,IntervalSeconds:4}};
        };
        api.save_auto_rule_draft_with_condition=async()=>{throw Error("backup drafts must not use the conditional editor");};
        api.save_loaded_rule_draft_from_backup=async (saveId,name,draft)=>{
          fixture.backupDraftSaves.push([saveId,name,structuredClone(draft)]);
          if (fixture.rejectBackupSave) return {status:"blocked",reason:"no_tail_rule_order",persisted:false};
          if (name==="这里已同名") {
            if(fixture.delayBackupSave) await new Promise(resolve=>{fixture.releaseBackupSave=resolve;});
            return {status:"blocked",reason:"draft_name_conflict",read_only:true,persisted:false,activation_available:false,
              retry_save_id:"abcdef0123456789abcdef0123456789"};
          }
          fixture.ruleDrafts.push({id:"00000000-0000-4000-8000-000000000203",order:1,name,enabled:false,
            target:draft.TargetPlan,restore:draft.Restore,restore_plan:draft.RestorePlan,cooldown:draft.CooldownSeconds,
            matches:draft.Processes.map(value=>({kind:"name",value}))});
          return {status:"saved",persisted:true,activation_available:false,
            book:{interval_seconds:4,rules:structuredClone(fixture.ruleDrafts),revision:"mock-import-save"}};
        };
      });
      await begin();
      const pane=settings.locator("#rule-draft-backup");
      await pane.getByText("备份已保存的独立规则草稿",{exact:true}).click();
      const scope=pane.getByLabel("备份范围");
      const preview=pane.getByRole("button",{name:"预览草稿备份",exact:true});
      const save=pane.getByRole("button",{name:"选择新位置并导出",exact:true});
      assert.equal(await scope.inputValue(),"redacted");
      await preview.click();
      await pane.getByText(/排除 1 条规则/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupFiles),[]);
      await save.click();
      await pane.getByText("已取消，没有导出文件。",{exact:true}).waitFor();
      await preview.click();
      await save.waitFor();
      await scope.selectOption("complete");
      assert.equal(await save.count(),0,"changing the privacy scope clears the reviewed action");
      await preview.click();
      await pane.getByText(/保留原名称，含 1 个完整应用路径/).waitFor();
      await backupPage.evaluate(()=>{fixture.backupOutcome="exported";});
      await save.click();
      await pane.getByText(/已导出 2 条停用草稿/).waitFor();
      await preview.click();
      await backupPage.evaluate(()=>{fixture.backupOutcome="lost";});
      await save.click();
      await pane.getByText(/没有自动重试/).waitFor();
      assert.equal(await pane.getByText(/private fixture path/).count(),0);
      await preview.click();
      await backupPage.evaluate(()=>{fixture.backupOutcome="cleanup";});
      await save.click();
      await pane.getByText(/\.ppm-rule-backup- 开头的 .tmp 文件/).waitFor();
      await pane.getByText(/可能包含原名称或完整路径/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupFiles),[
        ["mock-redacted"],["mock-complete"],["mock-complete"],["mock-complete"],
      ]);
      const migration=pane.locator("#rule-draft-migration-preview");
      const pick=migration.getByRole("button",{name:"从备份预览迁移",exact:true});
      await pick.click();
      await migration.getByText("已取消，没有导入。",{exact:true}).waitFor();
      await backupPage.evaluate(()=>{fixture.backupImportOutcome="valid";});
      await pick.click();
      await migration.getByText(/可作为新草稿核对 1 条，待核 1 条/).waitFor();
      await migration.getByText(/排除的完整路径规则无法恢复/).waitFor();
      await migration.getByText(/GUID 在本机不存在/).waitFor();
      await migration.getByText(/完整路径未核对/).waitFor();
      await migration.getByText("备份中的匿名名称：规则 1",{exact:true}).waitFor();
      await migration.getByText("匹配文件名：game.exe",{exact:true}).waitFor();
      assert.equal(await migration.getByText(/ignored.exe|不显示的路径草稿/).count(),0);
      assert.deepEqual(await migration.getByRole("button").allTextContents(),["从备份预览迁移"]);
      const anyMigration = migration.getByText(/可作为新草稿核对/);
      const changeVisibility = kind => backupPage.evaluate(async trigger=>{
        if (trigger==="document") {
          Object.defineProperty(document,"hidden",{configurable:true,value:true});
          document.dispatchEvent(new Event("visibilitychange"));
          Object.defineProperty(document,"hidden",{configurable:true,value:false});
          document.dispatchEvent(new Event("visibilitychange"));
          delete document.hidden;
        } else {
          await desktopEvent({type:"visibility",visible:false});
          await desktopEvent({type:"visibility",visible:true});
        }
      },kind);
      for (const kind of ["document","desktop"]) {
        await anyMigration.waitFor();
        const previous=await backupPage.evaluate(()=>fixture.backupImports.length);
        await changeVisibility(kind);
        assert.equal(await anyMigration.count(),0,`${kind} hide/show clears the already-rendered preview`);
        assert.equal(await backupPage.evaluate(()=>fixture.backupImports.length),previous,"show must not read again");
        await backupPage.evaluate(()=>{
          fixture.backupImportOutcome="valid";
          fixture.delayBackupImport=true;
          delete fixture.releaseBackupImport;
        });
        await pick.click();
        await backupPage.waitForFunction(()=>typeof fixture.releaseBackupImport==="function");
        await changeVisibility(kind);
        await backupPage.evaluate(()=>{
          fixture.delayBackupImport=false;
          fixture.releaseBackupImport();
        });
        await backupPage.waitForFunction(()=>el("settings").getAttribute("aria-busy")!=="true");
        assert.equal(await anyMigration.count(),0,`${kind} hide/show rejects a delayed successful reply`);
        assert.equal(await backupPage.evaluate(()=>fixture.backupImports.length),previous+1,"no hidden or reopened retry");
        await backupPage.evaluate(()=>{fixture.backupImportOutcome="fresh";});
        await pick.click();
        await migration.getByText(/可作为新草稿核对 2 条，待核 1 条/).waitFor();
        assert.equal(await migration.getByText(/可作为新草稿核对 1 条/).count(),0);
      }
      await backupPage.evaluate(()=>{fixture.backupImportOutcome="invalid";});
      await pick.click();
      await migration.getByText(/备份的版本不受支持/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupImports),Array.from({length:7},()=>[]));
      await backupPage.evaluate(()=>{ fixture.backupImportOutcome="valid";fixture.offerBackupLoad=true; });
      const load = migration.getByRole("button",{name:"载入第 1 条为停用草稿",exact:true});
      const draftName = settings.getByLabel("独立草稿名称",{exact:true});
      const enabled = settings.locator("#rule-enabled");
      const liveSave = settings.locator("#rule-save");
      const oldState=await backupPage.evaluate(()=>structuredClone(fixture.settings.AutoSwitch));
      await pick.click();
      await load.waitFor();
      await draftName.fill("我临时填写的名称");
      await load.click();
      await settings.locator("#settings-note").getByText(/原内容未改变/).waitFor();
      assert.equal(await draftName.inputValue(),"我临时填写的名称");
      await draftName.fill("");
      await enabled.check();
      await load.click();
      await settings.locator("#settings-note").getByText(/原内容未改变/).waitFor();
      assert.equal(await enabled.isChecked(),true);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupLoads),[]);
      await enabled.uncheck();
      const localOnly=settings.getByRole("checkbox",{name:"local-only.exe",exact:true});
      await localOnly.check();
      await load.click();
      await settings.locator("#settings-note").getByText(/原内容未改变/).waitFor();
      assert.equal(await localOnly.isChecked(),true,"a selected existing app is an untouched edit context");
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupLoads),[]);
      await localOnly.uncheck();
      await backupPage.evaluate(()=>{fixture.delayBackupLoad=true;});
      await load.click();
      await backupPage.waitForFunction(()=>typeof fixture.releaseBackupLoad==="function");
      await changeVisibility("desktop");
      await backupPage.evaluate(()=>{fixture.delayBackupLoad=false;fixture.releaseBackupLoad();});
      await backupPage.waitForFunction(()=>el("settings").getAttribute("aria-busy")!=="true");
      assert.equal(await draftName.inputValue(),"");
      assert.equal(await settings.getByRole("button",{name:"放弃已载入草稿",exact:true}).count(),0);

      const draftTrigger = settings.getByRole("combobox",{name:"独立草稿的应用条件",exact:true});
      const draftSupply = settings.getByRole("combobox",{name:"独立草稿的供电条件",exact:true});
      await draftTrigger.selectOption("foreground");
      await draftSupply.selectOption("battery");
      await pick.click();
      await load.click();
      await settings.getByText(/只能另存为新草稿/).waitFor();
      assert.equal(await draftName.inputValue(),"备份中的规则");
      assert.equal(await enabled.isDisabled(),true);
      assert.equal(await enabled.isChecked(),false);
      assert.equal(await liveSave.isDisabled(),true);
      assert.equal(await draftTrigger.isDisabled(),true);
      assert.equal(await draftSupply.isDisabled(),true);
      assert.equal(await draftTrigger.inputValue(),"running");
      assert.equal(await draftSupply.inputValue(),"any");
      assert.deepEqual(await backupPage.evaluate(()=>fixture.ruleDrafts),[]);
      await settings.getByRole("button",{name:"放弃已载入草稿",exact:true}).click();
      assert.equal(await draftName.inputValue(),"");
      assert.equal(await enabled.isEnabled(),true);
      assert.equal(await draftTrigger.isEnabled(),true);
      assert.equal(await draftSupply.isEnabled(),true);
      assert.equal(await draftTrigger.inputValue(),"foreground");
      assert.equal(await draftSupply.inputValue(),"battery");
      assert.equal(await settings.locator("#rule-target-plan").inputValue(),oldState.TargetPlan || "");

      await pick.click();
      await load.click();
      await settings.getByText(/只能另存为新草稿/).waitFor();
      await backupPage.evaluate(()=>{fixture.rejectBackupSave=true;});
      await settings.getByRole("button",{name:"另存为独立草稿",exact:true}).click();
      await settings.locator("#settings-note").getByText(/不能追加/).waitFor();
      assert.equal(await draftName.inputValue(),"备份中的规则");
      assert.equal(await liveSave.isDisabled(),true);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.ruleDrafts),[]);
      await settings.getByRole("button",{name:"放弃已载入草稿",exact:true}).click();
      await pick.click();
      await load.click();
      await settings.getByText(/只能另存为新草稿/).waitFor();
      const saveImport=settings.getByRole("button",{name:"另存为独立草稿",exact:true});
      await backupPage.evaluate(()=>{fixture.rejectBackupSave=false;fixture.delayBackupSave=true;});
      await draftName.fill("这里已同名");
      await saveImport.click();
      await backupPage.waitForFunction(()=>typeof fixture.releaseBackupSave==="function");
      await changeVisibility("desktop");
      await backupPage.evaluate(()=>{fixture.delayBackupSave=false;fixture.releaseBackupSave();});
      await settings.locator("#settings-note").getByText(/窗口状态已变化，请先核对已存草稿/).waitFor();
      assert.equal(await draftName.inputValue(),"这里已同名");
      await draftName.fill("旧回执不应恢复权限");
      await saveImport.click();
      await settings.locator("#settings-note").getByText(/此次另存核对已结束/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.ruleDrafts),[]);
      await settings.getByRole("button",{name:"放弃已载入草稿",exact:true}).click();
      await pick.click();
      await load.click();
      await settings.getByText(/只能另存为新草稿/).waitFor();
      await draftName.fill("这里已同名");
      await saveImport.click();
      await settings.locator("#settings-note").getByText(/可再试一次/).waitFor();
      assert.equal(await draftName.inputValue(),"这里已同名");
      assert.equal(await liveSave.isDisabled(),true);
      assert.deepEqual(await backupPage.evaluate(()=>[fixture.ruleDrafts.length,fixture.backupDraftSaves.length]),[0,3]);
      await draftName.fill("改名后的备份草稿");
      await saveImport.click();
      await settings.getByRole("list",{name:"已保存的独立规则草稿"}).getByText(/改名后的备份草稿/).waitFor();
      const stored=await backupPage.evaluate(()=>structuredClone(fixture.ruleDrafts));
      assert.equal(stored.length,1);
      assert.equal(stored[0].enabled,false);
      assert.deepEqual(stored[0].matches,[{kind:"name",value:"game.exe"}]);
      assert.equal(stored[0].cooldown,11);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.settings.AutoSwitch),oldState);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupLoads),Array.from({length:5},()=>["mock-backup-editor",1]));
      assert.deepEqual(await backupPage.evaluate(()=>fixture.backupDraftSaves.map(([token,,draft])=>[token,draft.Enabled])),
        [...Array.from({length:3},()=>["0123456789abcdef0123456789abcdef",false]),["abcdef0123456789abcdef0123456789",false]]);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.writes),[]);
      await backupPage.evaluate(() => {
        const api=pywebview.api;
        fixture.mappedLoads=[];
        const target="00000000-0000-4000-8000-000000000901";
        const restore="00000000-0000-4000-8000-000000000902";
        api.preview_rule_draft_backup_import=async ()=>({
          status:"preview_ready",read_only:true,persisted:false,scope:"redacted",can_review_count:0,needs_review_count:1,
          inventory_verified:true,local_drafts_verified:true,load_review_id:"mock-mapping",
          local_mapping_plans:fixture.plans.map(({id,name})=>({id,name})),
          rows:[{order:1,state:"needs_review",target_state:"missing",restore_state:"missing",path_count:0,
            target_id:target,restore_id:restore,editor_mapping_available:true,issues:["target_missing","restore_missing"],
            local_label:{name:"规则 1",filenames:["game.exe"]}}],
        });
        api.load_mapped_rule_draft_from_backup=async (...args)=>{
          fixture.mappedLoads.push(args);
          return {status:"draft_ready",read_only:true,persisted:false,activation_available:false,
            draft_name:"映射后的停用草稿",save_id:"0123456789abcdef0123456789abcdef",
            draft:{Enabled:false,Processes:["game.exe"],TargetPlan:args[2].target,Restore:"plan",
              RestorePlan:args[2].restore_plan,CooldownSeconds:11,IntervalSeconds:4}};
        };
      });
      await pick.click();
      await migration.getByText("匹配文件名：game.exe",{exact:true}).waitFor();
      const mapTarget=migration.getByLabel("选择替代目标计划");
      const mapRestore=migration.getByLabel("选择替代恢复计划");
      const mapLoad=migration.getByRole("button",{name:"按映射载入第 1 条为停用草稿"});
      const [localRestore, localTarget]=await backupPage.evaluate(()=>fixture.plans.map(p=>p.id));
      assert.equal(await mapTarget.inputValue(),"");
      assert.equal(await mapRestore.inputValue(),"");
      assert.equal(await mapLoad.isDisabled(),true);
      await mapTarget.selectOption(localTarget);
      assert.equal(await mapLoad.isDisabled(),true);
      await mapRestore.selectOption(localRestore);
      await migration.getByText(/000000000901 → 工作室/).waitFor();
      await migration.getByText(/000000000902 → 日常办公/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.mappedLoads),[]);
      await mapLoad.click();
      await settings.getByText(/仅按所核对的映射另存/).waitFor();
      assert.equal(await draftName.isDisabled(),true);
      assert.equal(await liveSave.isDisabled(),true);
      assert.equal(await settings.locator("#rule-target-plan").inputValue(),localTarget);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.mappedLoads),[["mock-mapping",1,{target:localTarget,restore_plan:localRestore}]]);
      assert.equal(await backupPage.evaluate(()=>fixture.ruleDrafts.length),1);
      await saveImport.click();
      await settings.getByRole("list",{name:"已保存的独立规则草稿"}).getByText(/映射后的停用草稿/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.ruleDrafts.at(-1).restore_plan),localRestore);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.settings.AutoSwitch),oldState);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.writes),[]);
      await backupPage.evaluate(() => {
        const api=pywebview.api;
        fixture.batchSaves=[];
        const compatible=order=>({order,state:"can_review_as_new",enabled:false,path_count:0,issues:[],
          target_state:"verified",target_id:fixture.plans[0].id,restore_state:"previous",
          local_label:order===1?{name:"游戏草稿",filenames:["game.exe"]}:{name:"渲染草稿",filenames:["render.exe"]}});
        api.preview_rule_draft_backup_import=async ()=>({status:"preview_ready",read_only:true,persisted:false,
          scope:"complete",can_review_count:2,needs_review_count:1,load_review_id:"mock-selected-batch",
          inventory_verified:true,local_drafts_verified:true,
          batch:{orders:[1,5],limit:2,interval_seconds:4},
          rows:[compatible(1),{...compatible(2),path_count:1,state:"needs_review",issues:["paths_unverified"]},compatible(5)]});
        api.save_rule_draft_backup_batch=async (token,orders)=>{
          fixture.batchSaves.push([token,orders]);
          if(fixture.batchSaves.length===1) return {status:"cancelled",persisted:false};
          if(fixture.batchSaves.length===2) throw Error("lost private path");
          return {status:"saved",persisted:true,activation_available:false,count:2};
        };
      });
      const batchSave = migration.getByRole("button",{name:"确认批量另存停用草稿",exact:true});
      const firstBatch = migration.getByRole("checkbox",{name:"批量选择第 1 条",exact:true});
      const lastBatch = migration.getByRole("checkbox",{name:"批量选择第 5 条",exact:true});
      await draftName.fill("保留尚未另存的规则名称");
      for (const status of [/已取消，没有批量另存/, /无法核对批量另存结果.*不要直接重试/, /已另存 2 条停用草稿/]) {
        await pick.click();
        await migration.getByText("备份规则：渲染草稿",{exact:true}).waitFor();
        assert.equal(await firstBatch.isChecked(),false);
        assert.equal(await lastBatch.isChecked(),false);
        assert.equal(await migration.getByRole("checkbox",{name:"批量选择第 2 条",exact:true}).count(),0);
        assert.equal(await batchSave.isDisabled(),true);
        await lastBatch.check();
        assert.equal(await batchSave.isDisabled(),true);
        await firstBatch.check();
        await migration.getByText(/已选 2 条（备份顺序 1、5）；检查间隔 4 秒/).waitFor();
        await batchSave.click();
        await settings.locator("#settings-note").getByText(status).waitFor();
        assert.equal(await batchSave.count(),0);
        assert.equal(await draftName.inputValue(),"保留尚未另存的规则名称");
      }
      assert.deepEqual(await backupPage.evaluate(()=>fixture.batchSaves),
        Array.from({length:3},()=>["mock-selected-batch",[1,5]]));
      assert.deepEqual(await backupPage.evaluate(()=>fixture.settings.AutoSwitch),oldState);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.writes),[]);
      await backupPage.evaluate(() => {
        const api=pywebview.api;
        fixture.conditionBackupSaves=[];
        const original="00000000-0000-4000-8000-000000000901";
        const row={order:1,state:"can_review_as_new",enabled:false,path_count:0,issues:[],
          target_state:"verified",target_id:fixture.plans[0].id,restore_state:"previous",
          condition:{app_match:"foreground",power:"battery"},conditional_save_available:true,
          local_label:{name:"条件草稿",filenames:["game.exe"]}};
        api.preview_rule_draft_backup_import=async ()=>({status:"preview_ready",read_only:true,persisted:false,
          scope:"complete",can_review_count:1,needs_review_count:2,load_review_id:"mock-condition",
          inventory_verified:true,local_drafts_verified:true,
          local_mapping_plans:fixture.plans.map(({id,name})=>({id,name})),
          rows:[row,{...row,order:2,path_count:1,state:"needs_review",issues:["paths_unverified"],conditional_save_available:false},
            {...row,order:3,state:"needs_review",target_state:"missing",target_id:original,issues:["target_missing"],
              condition:{app_match:"running",power:"ac"},conditional_save_available:false,conditional_mapping_available:true}]});
        api.save_conditional_rule_draft_backup=async (...args)=>{
          fixture.conditionBackupSaves.push(args);
          return {status:"saved",persisted:true,activation_available:false,count:1};
        };
      });
      await pick.click();
      await migration.getByText("触发条件：应用在前台 · 仅电池",{exact:true}).first().waitFor();
      assert.equal(await migration.getByRole("button",{name:"另存第 2 条带条件的停用草稿",exact:true}).count(),0);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.conditionBackupSaves),[]);
      await migration.getByRole("button",{name:"另存第 1 条带条件的停用草稿",exact:true}).click();
      await settings.locator("#settings-note").getByText(/已原样另存一条带条件的停用草稿/).waitFor();
      await pick.click();
      await migration.getByText("触发条件：应用在运行 · 仅插电",{exact:true}).waitFor();
      const conditionMap=migration.getByRole("button",{name:"按映射另存第 3 条带条件的停用草稿",exact:true});
      assert.equal(await conditionMap.isDisabled(),true);
      await migration.getByLabel("选择替代目标计划").selectOption(localTarget);
      await conditionMap.click();
      await settings.locator("#settings-note").getByText(/已按所选映射另存一条停用草稿；触发条件未变/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.conditionBackupSaves),
        [["mock-condition",1,null],["mock-condition",3,{target:localTarget}]]);
      assert.equal(await draftName.inputValue(),"保留尚未另存的规则名称");
      assert.deepEqual(await backupPage.evaluate(()=>fixture.settings.AutoSwitch),oldState);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.writes),[]);
      await backupPage.evaluate(() => {
        const api=pywebview.api;
        fixture.pathBackupSaves=[];
        const row={order:2,state:"needs_review",enabled:false,path_count:1,filename_count:1,
          issues:["paths_unverified"],target_state:"verified",target_id:fixture.plans[0].id,
          restore_state:"previous",condition:{app_match:"foreground",power:"battery"},path_save_available:true};
        api.preview_rule_draft_backup_import=async ()=>({status:"preview_ready",read_only:true,persisted:false,
          scope:"complete",can_review_count:0,needs_review_count:3,load_review_id:"mock-path",
          inventory_verified:true,local_drafts_verified:true,
          local_mapping_plans:fixture.plans.map(({id,name})=>({id,name})),
          rows:[row,{...row,order:3,target_state:"missing",target_id:"00000000-0000-4000-8000-000000000901",
            issues:["paths_unverified","target_missing"],path_save_available:false,path_mapping_available:true},
            {...row,order:4,issues:["paths_unverified","path_spelling_changed"],
              path_save_available:false,path_mapping_available:false}]});
        api.save_path_rule_draft_backup=async (...args)=>{
          fixture.pathBackupSaves.push(args);
          return {status:"saved",persisted:true,activation_available:false,count:1};
        };
      });
      await pick.click();
      const pathSave=migration.getByRole("button",{name:"另存第 2 条未绑定路径草稿",exact:true});
      await pathSave.waitFor();
      await migration.getByText(/无法原样保留备份路径的拼写/).waitFor();
      assert.equal(await migration.getByRole("button",{name:/第 4 条未绑定路径草稿/}).count(),0);
      assert.equal(await migration.getByRole("button",{name:"另存第 2 条带条件的停用草稿",exact:true}).count(),0);
      await pathSave.click();
      await settings.locator("#settings-note").getByText(/已原样另存一条未绑定的完整路径停用草稿/).waitFor();
      await pick.click();
      const pathMap=migration.getByRole("button",{name:"按映射另存第 3 条未绑定路径草稿",exact:true});
      await pathMap.waitFor();
      assert.equal(await pathMap.isDisabled(),true);
      await migration.getByLabel("选择替代目标计划").selectOption(localTarget);
      await pathMap.click();
      await settings.locator("#settings-note").getByText(/已按所选映射另存一条未绑定的完整路径停用草稿/).waitFor();
      assert.deepEqual(await backupPage.evaluate(()=>fixture.pathBackupSaves),
        [["mock-path",2,null],["mock-path",3,{target:localTarget}]]);
      assert.equal(await draftName.inputValue(),"保留尚未另存的规则名称");
      assert.deepEqual(await backupPage.evaluate(()=>fixture.settings.AutoSwitch),oldState);
      assert.deepEqual(await backupPage.evaluate(()=>fixture.writes),[]);
      await backupPage.close();
      report.checks.push("independent rule backup, explicit local mapping, stopped copy and explicitly selected batch without touching live rules");
    }

    {
      const conditionsPage = await testPage();
      await conditionsPage.setViewportSize({width:364,height:490});
      await conditionsPage.evaluate(() => {
        const bridge = pywebview.api, store = bridge.save_auto_rule_draft;
        fixture.settings.AutoSwitch.Processes = ["game.exe"];
        fixture.settings.AutoSwitch.TargetPlan = fixture.plans[1].id;
        fixture.conditionCapability = true;
        bridge.save_auto_rule_draft_with_condition = async (name, draft, condition) => {
          const stored = await store(name, draft);
          fixture.ruleDrafts.at(-1).condition = structuredClone(condition);
          stored.rules.at(-1).condition = structuredClone(condition);
          return stored;
        };
        // Enables the existing independent editor, not the runtime.
        bridge.save_auto_rule_path_draft = async (name,draft) => {
          fixture.ruleDrafts.push({id:"00000000-0000-4000-8000-000000000299",order:fixture.ruleDrafts.length+1,
            name, enabled:false, target:draft.TargetPlan, restore:draft.Restore, restore_plan:draft.RestorePlan,
            cooldown:draft.CooldownSeconds,matches:draft.Paths.map(value=>({kind:"path",value:value.toLowerCase()}))});
          fixture.draftRevision++;
          return {status:"saved",activation_available:false,...await bridge.list_auto_rule_drafts()};
        };
        bridge.bind_auto_rule_path_locally = async (id,revision,index) => {
          fixture.boundPathRequest = [id,revision,index];
          fixture.ruleDrafts.find(row=>row.id===id).matches[index].bound=true;
          fixture.draftRevision++;
          return {status:"bound",book:await bridge.list_auto_rule_drafts()};
        };
        bridge.update_auto_rule_draft_locally = async (id, revision, name, input) => {
          const draft = fixture.ruleDrafts.find(row => row.id === id);
          fixture.conditionEdited = structuredClone(input.Condition);
          draft.condition = structuredClone(input.Condition);
          fixture.draftRevision++;
          return {status:"updated",updated_id:id,draft:structuredClone(draft),
                  revision:fixture.draftRevision.toString(16).padStart(64,"0")};
        };
      });
      const settings = conditionsPage.getByRole("dialog");
      await conditionsPage.locator("#configure-rule").click();
      await settings.getByText("独立规则草稿（不会运行）",{exact:true}).click();
      const trigger = settings.getByRole("combobox",{name:"独立草稿的应用条件",exact:true});
      const supply = settings.getByRole("combobox",{name:"独立草稿的供电条件",exact:true});
      await settings.getByLabel("独立草稿名称",{exact:true}).fill("前台游戏");
      await trigger.selectOption("foreground");
      await supply.selectOption("battery");
      await settings.getByRole("button",{name:"另存为独立草稿",exact:true}).click();
      const rows = settings.getByRole("list",{name:"已保存的独立规则草稿"});
      await rows.getByText(/前台游戏.*应用在前台.*仅电池/).waitFor();
      assert.deepEqual(await conditionsPage.evaluate(()=>fixture.ruleDrafts[0].condition),
        {app_match:"foreground",power:"battery"});
      await rows.getByRole("button",{name:"编辑此草稿 前台游戏",exact:true}).click();
      const editor = settings.locator("#rule-path-draft");
      const editTrigger = editor.getByRole("combobox",{name:"独立草稿的应用条件",exact:true});
      const editSupply = editor.getByRole("combobox",{name:"独立草稿的供电条件",exact:true});
      assert.equal(await editTrigger.inputValue(),"foreground");
      assert.equal(await editSupply.inputValue(),"battery");
      await editSupply.selectOption("ac");
      await editor.getByRole("button",{name:"保存此草稿的修改",exact:true}).click();
      await rows.getByText(/前台游戏.*应用在前台.*仅插电/).waitFor();
      assert.deepEqual(await conditionsPage.evaluate(()=>fixture.conditionEdited),{app_match:"foreground",power:"ac"});
      await rows.getByRole("button",{name:"载入为副本 前台游戏",exact:true}).click();
      assert.equal(await editTrigger.inputValue(),"foreground");
      assert.equal(await editSupply.inputValue(),"ac");
      await editor.getByRole("button",{name:"另存为独立草稿副本",exact:true}).click();
      await rows.getByText(/前台游戏 副本.*应用在前台.*仅插电/).waitFor();
      await editor.getByText("按完整 EXE 路径建立草稿",{exact:true}).click();
      await editor.getByRole("textbox",{name:"草稿名称",exact:true}).fill("完整路径");
      await editor.getByRole("textbox",{name:"完整 EXE 路径（每行一个）",exact:true}).fill("C:\\Game\\game.exe");
      await editor.getByRole("combobox",{name:"草稿目标计划",exact:true}).selectOption(
        await conditionsPage.evaluate(()=>fixture.plans[1].id));
      await editor.getByRole("button",{name:"另存为完整路径草稿",exact:true}).click();
      await rows.getByText(/未绑定 game.exe/).waitFor();
      await rows.getByRole("button",{name:"绑定 c:\\game\\game.exe",exact:true}).click();
      await rows.getByText(/已绑定 game.exe/).waitFor();
      assert.equal((await conditionsPage.evaluate(()=>fixture.boundPathRequest)).at(-1),0);
      assert.deepEqual(await conditionsPage.evaluate(()=>[fixture.rules,fixture.writes,fixture.settings.AutoSwitch.Enabled]),
        [[],[],false]);
      await conditionsPage.close();
      report.checks.push("saved multi-rule foreground and supply conditions round-trip in the editable local draft without enabling or writing a power plan");
    }

    for (const scale of [1,1.25,1.5,2]) {
      const page = await testPage(scale);
      const sizes = geometry(scale);
      report.layout.push(...sizes);
      const screenSizes = new Map(sizes.filter(s=>s.supported).map(s=>[s.width+"x"+s.height,s]));
      if (scale===1) for (const [width,height] of [[1200,800],[940,620],[800,560],[720,500],[364,361],[604,301],[624,307],[420,460],[704,481],[720,486],[750,490],[837,1353],[1264,657],[1707,1353]]) {
        screenSizes.set(width+"x"+height,{width,height});
      }
      await page.evaluate(async () => {
        fixture.plans[0].name="日常 · 非常长的设备配置名称".repeat(8);
        fixture.plans[1].name="新计划".repeat(40);
        fixture.plans[0].timeouts.sleep={ac:93600,dc:12345};
        fixture.plans.push(...Array.from({length:60},(_,i)=>({...fixture.plans[1],id:"n"+i,name:"备用计划 "+i})));
        fixture.previous={from:fixture.plans[0].id,to:fixture.plans[1].id};
        fixture.settings.AutoSwitch.Enabled=true;
        fixture.settings.AutoSwitch.TargetPlan=fixture.plans[2].id;
        await update();
      });
      const inspect = async (name, size) => {
        const issues = await page.evaluate(inspectFrame);
        if (issues.length) {
          const id = name+"-"+size.width+"x"+size.height+"-"+scale;
          if (report.failures.length < 12) await page.screenshot({path:path.join(out,"problem-"+id+".png")});
          report.failures.push({id,issues});
        }
      };
      for (const size of screenSizes.values()) {
        await page.setViewportSize({width:size.width,height:size.height});
        await page.evaluate(()=>{ workspace.mode("normal"); el("message").textContent=""; });
        await inspect("normal",size);
        await page.evaluate(()=>{
          document.querySelector("[data-preset=quiet]").click();
        });
        await page.waitForFunction(()=>!document.querySelector("#apply-preview").disabled);
        await inspect("preview",size);
        await page.evaluate(()=>workspace.mode("pro"));
        await page.locator('#workspace-nav [data-workspace="overview"]').click();
        await inspect("pro-overview",size);
        await page.locator('#workspace-nav [data-workspace="plans"]').click();
        await inspect("pro",size);
        await page.evaluate(()=>{el("message").textContent="核对失败，请刷新后重试。".repeat(12);});
        await inspect("pro-warning",size);
        await page.evaluate(()=>{el("message").textContent="";});
        if (await page.locator("#back-to-plan").isVisible()) await page.locator("#back-to-plan").click();
        await page.locator("[data-tool=advanced]").click();
        await page.waitForFunction(()=>!working);
        await inspect("editor",size);
        const choice = page.locator("#setting-list .parameter-row [data-side=ac]").first();
        await choice.waitFor({state:"visible"});
        await choice.focus();
        await inspect("editor-field",size);
        await page.locator("#back-editor").click();
      }
      await page.close();
    }
    assert.deepEqual(report.failures,[]);
    assert.deepEqual(report.errors,[]);
    report.checks.push("resizable window layouts at four scale factors; long names, warnings and edit steps");
    report.passed = true;
  } catch (error) { report.failure=error.stack; process.exitCode=1; }
  finally {
    fs.writeFileSync(path.join(out,"workspace.json"),JSON.stringify(report,null,2));
    console.log(JSON.stringify({...report, layout:report.layout.length, failures:report.failures.slice(0,6),
      failure:report.failure?.slice(0,600)},null,2));
    await browser.close();
  }
})();
