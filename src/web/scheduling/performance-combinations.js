/* A named plan + CPU preset reference; both native confirmations remain separate. */
window.attachPerformanceCombinations = function ({dialog, anchor, api, visible, selection, runCombination}) {
  const el = (tag, text) => { const n=document.createElement(tag); if (text) n.textContent=text; return n; };
  const button = (text, action) => { const n=el("button",text); n.type="button"; n.addEventListener("click",action); return n; };
  const panel=el("details");
  panel.id="performance-combinations";
  panel.append(el("summary","组合性能预设"),
    el("p","选择已保存的 CPU 调度预设和现有 Windows 电源计划。两个设置分别保存、分别确认。组合应用按先电源、后 CPU 顺序，不会自动回滚。"));
  const name=el("input"), plan=el("select"), preset=el("select"), rows=el("ol");
  name.maxLength=60;
  for (const [label,field,id] of [["组合名称",name,"performance-combination-name"],["电源计划",plan,"performance-combination-plan"],["CPU 调度预设",preset,"performance-combination-cpu"]]) {
    field.id=id;
    const l=el("label",label); l.htmlFor=id; panel.append(l,field);
  }
  rows.setAttribute("aria-label","已保存组合");
  const status=el("p"); status.setAttribute("role","status");
  const review=el("p"), outcome=el("p"); outcome.setAttribute("role","status");
  const supported=()=>["list_performance_combinations_locally","save_performance_combination_locally",
    "remove_performance_combination_locally","preview_performance_combination_locally",
    "apply_performance_combination_locally","latest_performance_combination_locally"].every(k=>typeof api()?.[k]==="function");
  let data, staged, busy=false, generation=0;
  const same=(a,b)=>!!a&&!!b&&a.view===b.view&&a.index===b.index&&a.generation===b.generation;
  const refresh=button("读取组合与现有计划",()=>run(load));
  const save=button("保存组合",()=>run(async valid=>{
    const reply=await api().save_performance_combination_locally(data.revision,name.value,plan.value,preset.value,data.cpu_revision);
    if(!valid())return;
    if(reply?.status==="saved"){name.value="";await load(valid);if(valid())status.textContent="组合已保存，未更改系统。";}
    else{data=undefined;status.textContent="未能确认保存，请重新读取组合。";}
  }));
  const apply=button("依序应用组合（两次本机确认）",()=>run(async valid=>{
    const shown=staged;
    staged=undefined;
    if(!shown||!same(shown.context,selection()))return;
    const reply=await runCombination(shown.context,()=>api().apply_performance_combination_locally(shown.token));
    if(valid())showOutcome(reply);
  },true));
  const latest=button("查看最近组合结果",()=>run(async valid=>{
    const reply=await api().latest_performance_combination_locally();if(valid())showOutcome(reply);
  }));
  panel.append(refresh,save,rows,review,apply,latest,status,outcome);
  anchor.before(panel);
  const powerLabels={pending:"等待电源步骤",not_executed:"未执行",cancelled:"已取消",failed:"切换失败，未继续",
    verified:"已读回确认切换",already_active:"已经启用，无重复切换",unconfirmed:"切换结果未确认",
    verified_recovery_unconfirmed:"切换已读回，但恢复记录未确认",changed_after_confirmation:"原切换已确认，随后活动计划变化",
    unconfirmed_after_confirmation:"原切换已确认，稍后活动计划无法核对"};
  const cpuLabels={pending:"等待 CPU 步骤",not_executed:"未执行",cancelled:"已取消",applied:"已读回确认调整",
    applied_session_closed:"调整已确认，会话已结束，不自动恢复",changed_or_unavailable:"目标或证据已变化，未继续",
    unavailable:"无法执行",read_only:"当前版本尚未开放",confirmation_unavailable:"确认窗口不可用",expired:"会话过期",
    write_unconfirmed:"写入结果未确认",write_cleanup_unconfirmed:"写入或清理未确认",
    cleanup_unconfirmed:"清理未确认",restart_required:"需要退出后重新核对"};
  function showOutcome(result) {
    if(!result||!result.power||!result.cpu){outcome.textContent="未获得组合回执；请查看最近结果，不要直接重试。";return;}
    outcome.textContent="电源："+(powerLabels[result.power]||"未确认")+"。CPU："+(cpuLabels[result.cpu]||"未确认")+"。"
      +(result.status==="completed"?"两步各自已确认。":"未确认两步全部完成，不自动回滚。")
      +(result.power==="verified"?" 电源计划页刷新后，若原恢复入口仍可用，可单独确认恢复。":"")
      +(result.cpu==="applied"?" 若原 CPU 会话仍有效且对应恢复按钮可用，可单独确认恢复；离开或过期不自动恢复。":"");
  }
  function flags(){
    const ready=supported()&&visible()&&panel.open;
    refresh.disabled=latest.disabled=busy||!ready;
    save.disabled=busy||!ready||!data||!plan.value||!preset.value||!name.value.trim();
    apply.disabled=busy||!ready||!staged||!same(staged.context,selection());
    for(const b of rows.querySelectorAll("button"))b.disabled=busy||!ready||!data||(b.dataset.needsTarget==="true"&&!selection());
  }
  function invalidate(){
    generation++;staged=undefined;review.textContent="";flags();
  }
  async function run(action,applying=false){
    if(busy||!visible()||!panel.open||!supported())return;
    if(!applying)staged=undefined;
    const epoch=generation, valid=()=>visible()&&panel.open&&generation===epoch;
    busy=true;flags();
    try{await action(valid);}catch{data=undefined;if(valid())status.textContent="结果未确认，请重新读取或查看最近组合结果。";}
    finally{busy=false;flags();}
  }
  async function load(valid){
    const r=await api().list_performance_combinations_locally();
    if(!valid())return;
    if(r?.status!=="ready"||typeof r.revision!=="string"||typeof r.cpu_revision!=="string"||
        !Array.isArray(r.items)||r.items.length>24||!Array.isArray(r.plans)||!Array.isArray(r.presets)){
      data=undefined;rows.replaceChildren();status.textContent="无法读取组合。";return;
    }
    data=r;
    plan.replaceChildren(new Option("选择电源计划",""),...r.plans.map(p=>new Option(p.name,p.id)));
    preset.replaceChildren(new Option("选择 CPU 调度预设",""),...r.presets.map(p=>new Option(p.name+" · "+p.app,p.id)));
    rows.replaceChildren(...r.items.map(row=>{
      const item=el("li");
      const p=r.plans.find(p=>p.id===row.plan_id), c=r.presets.find(p=>p.id===row.preset_id);
      item.append(el("p",row.name+" · "+(p?.name??"电源计划已不存在")+" · "+(c?.name??"CPU预设已不存在")));
      const check=button("核对组合 "+row.name,()=>run(async current=>{
        const context=selection();if(!context)return;
        const result=await api().preview_performance_combination_locally(context.view,context.index,row.id,r.revision);
        if(!current()||!same(context,selection()))return;
        if(result?.status!=="reviewed"&&result?.status!=="blocked"){review.textContent="组合未能核对，未调整系统。";return;}
        review.textContent="电源："+result.power_from+" → "+result.power_to+"；CPU："+result.preset.name+" · "+result.preset.app+"。"
          +(result.available?"可分别本机确认后依序应用。":"当前 CPU 或电源步骤不可用，整个组合未开放，不会先切换电源。");
        if(result.available&&typeof result.review_id==="string")staged={token:result.review_id,context};
      }));
      check.dataset.needsTarget="true";
      item.append(check,button("删除组合 "+row.name,()=>run(async current=>{
        const result=await api().remove_performance_combination_locally(r.revision,row.id);
        if(!current())return;
        if(result?.status==="saved")await load(current);else status.textContent="未删除或未确认，请重新读取。";
      })));
      return item;
    }));
    status.textContent="已读取组合，未调整系统。";
  }
  for(const input of [name,plan,preset])input.addEventListener("input",flags);
  panel.addEventListener("toggle",()=>{if(!panel.open)invalidate();flags();});
  dialog.addEventListener("close",()=>{panel.open=false;data=undefined;outcome.textContent="";invalidate();});
  return {invalidate,refreshCapability(){panel.hidden=!supported();flags();}};
};
