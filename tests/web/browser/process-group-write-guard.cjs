// Use the normal desktop HTML entry point with a mocked bridge; no OS writes.
const assert = require("node:assert/strict");
const path = require("node:path");
const {pathToFileURL} = require("node:url");
const {chromium} = require("playwright");
const url = pathToFileURL(path.resolve(__dirname, "../../../src/web/index.html")).href;

function makeTopology(kind, sectionSizes, {multiGroup=false, smt=true, snapshot=kind, confirmed=true} = {}) {
  const total = sectionSizes.reduce((a,b)=>a+b,0);
  let index = 0;
  const sections = sectionSizes.map((size, i) => {
    const cores = Array.from({length:size}, () => {
      const n = index++;
      const group_id = multiGroup ? i : 0;
      const processor_number = multiGroup ? n-sectionSizes.slice(0,i).reduce((a,b)=>a+b,0) : n;
      const logical_processors = [{group_id,processor_number}];
      if (smt) logical_processors.push({group_id,processor_number:processor_number+total});
      return {core_index:n,smt,logical_processors,processors:multiGroup?[]:logical_processors.map(p=>p.processor_number)};
    });
    const label = {ccx:"CCX",ccd:"CCD",l3_cache:"L3 缓存组",physical_core:"全部核心",efficiency_class:"效率类别"}[kind];
    return {id:`${kind}:${i}`, label:label+" "+i, short_label:label+" "+i,
      partition_kind:kind,status:"confirmed",evidence:["windows","builtin_model_specification"],cores,
      logical_processors:cores.flatMap(c=>c.logical_processors)};
  });
  return {schema_version:2,status:"available", snapshot_id:snapshot,
    vendor:kind==="efficiency_class"?"intel":"amd",
    brand:kind==="ccx"?"AMD Ryzen 7 4800H":"测试处理器",
    layout_kind:{ccx:"amd_ccx",ccd:"amd_multi_ccd",l3_cache:"l3_domains",
      physical_core:"uniform",efficiency_class:"efficiency_classes"}[kind],
    classification_status:confirmed?"confirmed":"partial",
    selection_scope:multiGroup?"read_only":"group0",processor_groups:multiGroup?[0,1]:[0],
    sections, logical_count:total*(smt?2:1),physical_count:total, smt_active:smt,
    relationships:{[kind]:{status:confirmed?"confirmed":"unknown",sections}}};
}

function installBridge(topology) {
  const state=window.processDraftTest={writes:[],saves:[],moves:[],edits:[],previews:[],closedViews:[],viewCounter:0,iconRequests:[],actualApplies:[],actualRestores:[],candidateReads:[],rechecks:[],
    writeRelease:topology.mockRelease===true,nativeRecords:{},nativeValues:{},topology,revision:"rev-1",session:"session-1",
    members:{"123:1":"test","124:2":"test"},legacy:{"same.exe":"test"},groups:[
      {id:"test",name:"测试分组",mode:"affinity",prio:"unchanged",cores:[0],needs_review:true,topology_snapshot_id:topology.snapshot_id}
    ]};
  const snapshot=()=>({status:state.revision==="missing"?"missing":"ready",revision:state.revision,
    schema_version:2,groups:structuredClone(state.groups),legacy_assignments:structuredClone(state.legacy),
    session_revision:state.session,members:structuredClone(state.members)});
  const process=(pid,created,app,cpu,memory_mb,threads,name="same.exe")=>({
    pid,name,cpu,memory_mb,threads,identity_status:"verified",instance_key:pid+":"+created,application_key:app,
    operation_token:"t:"+pid+":"+created,snapshot_version:"v1",creation_time:String(created),system:false});
  window.pywebview={api:{
    operation:async action=>{if(action!=="appearance")throw Error("unexpected native operation");
      return {value:{Mode:"Light",Accent:"Ocean",Workspace:"pro"}};},
    plan_overview:async()=>({status:"ready",plans:[{id:"00000000-0000-4000-8000-000000000001",name:"测试计划",active:true}]}),
    get_cpu_architecture:async()=>state.topology,
    list_process_metrics:async()=>state.metricsUnavailable?{status:"unavailable"}:({status:"available",snapshot_version:"v1",processes:[
      process(123,state.reused?9:1,"app-a",5,100,4),process(124,2,"app-a",1,12,2),
      ...(state.extra?[process(125,5,"app-a",2,10,1)]:[]),
      process(234,3,state.changedApp||"app-b",4,120,5),
      ...Array.from({length:state.stormCount||0},(_,i)=>process(600+i,10+i,"storm-"+i,0,1,1,
        "iconbatch"+String(Math.floor(i/8)).padStart(2,"0")+"-"+i+".exe")),
      {name:"unread.exe",pid:345,cpu:state.unreadCPU??null,memory_mb:state.unreadMem??null,threads:null,identity_status:"unverified"},
      process(456,4,"app-c",0,0,0,"zero.exe"),
    ],per_core:state.perCore??[],group_session_revision:state.session,group_members:structuredClone(state.members)}),
    get_process_group_write_capabilities:async()=>({affinity:state.writeRelease?"available":"read_only",
      cpuset:state.writeRelease?"available":"read_only",reason:"instance_confirmation_required"}),
    load_process_groups:async()=>state.loadError?{status:"unavailable",revision:null}:snapshot(),
    apply_process_group_rules:async targets=>{state.writes.push(targets);throw Error("must not write");},
    save_process_groups:async()=>{throw Error("legacy path must not be used");},
    edit_process_groups:async (revision,action,payload)=>{
      state.edits.push([revision,action,structuredClone(payload)]);
      if(revision!==state.revision)return {status:"conflict",reason:"configuration_changed"};
      if(state.editResult)return state.editResult;
      let id=payload.id;
      if(action==="create"){
        id="new"+state.edits.length;
        state.groups.push({id,name:payload.name,mode:"cpuset",prio:"unchanged",cores:[],needs_review:true,topology_snapshot_id:null});
      }else if(action==="rename")state.groups.find(g=>g.id===id).name=payload.name;
      else if(action==="delete"){
        if(payload.expected_session_revision!==state.session)return {status:"conflict",reason:"configuration_or_members_changed"};
        state.groups=state.groups.filter(g=>g.id!==id);
        for(const [key,value] of Object.entries(state.members))if(value===id)delete state.members[key];
        for(const [key,value] of Object.entries(state.legacy))if(value===id)delete state.legacy[key];
        state.session+="x";
      }else if(action==="save_scheme"){
        state.saves.push(structuredClone(payload));
        Object.assign(state.groups.find(g=>g.id===id),payload);
      }else throw Error("unexpected edit");
      state.revision="rev-"+state.edits.length+"x";
      return {...snapshot(),saved:true,affected_id:id};
    },
    move_process_group_instances:async (revision,session,group,targets)=>{
      state.moves.push([revision,session,group,structuredClone(targets)]);
      if(revision!==state.revision||session!==state.session)return {status:"conflict",reason:"configuration_or_members_changed"};
      if(state.moveResult)return state.moveResult;
      for(const target of targets){
        if(group===null)delete state.members[target.instance_key];
        else state.members[target.instance_key]=group;
      }
      state.session+="x";return {...snapshot(),moved:true};
    },
    get_process_application_icons:async targets=>{
      state.iconRequests.push(structuredClone(targets));
      if(state.iconFailure)throw Error("fixture extraction failed");
      if(targets.some(t=>t.application_key===state.holdIconKey))await new Promise(resolve=>{state.releaseIcon=resolve;});
      return {status:"ready",icons:targets.map(t=>({application_key:t.application_key,status:"available",
        data_uri:["app-a","app-d"].includes(t.application_key)?"data:image/png;base64,iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAQAAAC1HAwCAAAAC0lEQVR42mP8/x8AAwMCAO+jR1sAAAAASUVORK5CYII=":
          "https://example.invalid/icon.png"}))};
    },
    open_process_preview_view:async()=>({status:"ready",view:"view-"+(++state.viewCounter)}),
    close_process_preview_view:async token=>{state.closedViews.push(token);return {status:"closed"};},
    preview_process_group_assignment:async(view,request)=>{
      const token=String(state.previews.length+1).padStart(32,"0");
      state.previews.push({view,request:structuredClone(request),token});
      if(state.holdPreview)await new Promise(resolve=>{state.releasePreview=resolve;});
      if(state.previewResult)return state.previewResult;
      const ready=request.targets.length===1;
      return {status:ready?"ready":"partial",mode:request.mode==="cpuset"?"cpu_sets":"affinity",
        purpose:request.purpose,group_id:request.group_id,target_count:request.targets.length,
        hidden_count:state.wrongHidden?99:request.targets.filter(t=>!request.visible_instance_keys.includes(t.instance_key)).length,
        write_available:state.writeRelease&&ready,preview_token:token,targets:request.targets.map((t,index)=>{
          const [pid,creation_time]=t.instance_key.split(":");
          const original=state.nativeValues[t.instance_key]??(state.writeRelease&&request.mode==="affinity"?[0,1]:[]);
          const same=original.length===request.cores.length&&original.every(n=>request.cores.includes(n));
          return {index,pid:Number(pid),creation_time,status:index===0?(same?"unchanged":"previewed"):"skipped",
            original:index===0?original:null,requested:request.cores,reason:index===0?null:"instance_unavailable"};
        })};
    },
    apply_process_group_preview_locally:async(view,token)=>{
      const reviewed=state.previews.find(p=>p.view===view&&p.token===token);
      if(!state.writeRelease||!reviewed||state.closedViews.includes(view))throw Error("not admitted");
      state.actualApplies.push([view,token]);
      if(state.holdApply)await new Promise(resolve=>{state.releaseApply=resolve;});
      if(state.applyBlocked){
        return {status:"blocked",reason:"read_only",counts:{verified:state.applyBlocked==="contradictory"?1:0,
          unchanged:0,skipped:0,failed:0,unknown:0},targets:[]};
      }
      const request=reviewed.request,key=request.targets[0].instance_key,[pid,creation_time]=key.split(":");
      const mode=request.mode==="cpuset"?"cpu_sets":"affinity", original=state.nativeValues[key]??[];
      const status=state.applyUnknown?"unknown":"verified";
      state.nativeRecords[key]={mode,first_original:state.nativeRecords[key]?.first_original??original,
        last_verified:state.applyUnknown?null:request.cores,requested:request.cores};
      state.nativeValues[key]=request.cores;
      return {status,reason:null,counts:{verified:status==="verified"?1:0,unchanged:0,skipped:0,failed:0,unknown:status==="unknown"?1:0},
        targets:[{index:0,instance_key:key,pid:Number(pid),creation_time,mode,status,reason:status==="unknown"?"write_unconfirmed":null,
          original:state.mismatchedOriginal?[1]:original,requested:request.cores,readback:request.cores}]};
    },
    read_process_group_restore_candidate_locally:async(view,target)=>{
      state.candidateReads.push([view,target]);
      if(!state.writeRelease)return {status:"blocked",reason:"read_only",write_available:false};
      const key=target.operation_token.slice(2),record=state.nativeRecords[key];
      const [pid,creation_time]=key.split(":");
      if(!record)return {status:"blocked",reason:"restore_unavailable",write_available:false};
      return {...record,status:record.last_verified?"ready":"unknown",reason:record.last_verified?null:"write_unconfirmed",
        instance_key:key,pid:Number(pid),creation_time,current:state.nativeValues[key],write_available:!!record.last_verified};
    },
    restore_process_group_instance_locally:async(view,target)=>{
      state.actualRestores.push([view,target]);
      const key=target.operation_token.slice(2),record=state.nativeRecords[key],[pid,creation_time]=key.split(":");
      if(!state.writeRelease||!record?.last_verified||state.closedViews.includes(view))throw Error("not admitted");
      state.nativeValues[key]=record.first_original;delete state.nativeRecords[key];
      return {status:"verified",counts:{verified:1,unchanged:0,skipped:0,failed:0,unknown:0},targets:[{
        index:0,instance_key:key,pid:Number(pid),creation_time,mode:record.mode,status:"verified",reason:null,
        original:record.last_verified,requested:record.first_original,readback:record.first_original}]};
    },
    recheck_process_group_instance_locally:async(view,target)=>{
      state.rechecks.push([view,target]);
      const key=target.operation_token.slice(2),record=state.nativeRecords[key],[pid,creation_time]=key.split(":");
      return {status:"unknown",reason:"write_unconfirmed",mode:record.mode,instance_key:key,pid:Number(pid),creation_time,
        first_original:record.first_original,requested:record.requested,current:state.nativeValues[key],
        current_status:"available",write_available:false,restore_available:false};
    },
    export_process_groups:async()=>({status:"ready",config:{schema_version:2,groups:state.groups,legacy_assignments:state.legacy}}),
    import_process_groups:async (revision,data)=>{
      if(revision!==state.revision)return {status:"conflict",reason:"configuration_changed"};
      if(data.bad)return {status:"invalid",reason:"invalid_config"};
      state.groups=data.groups.map(g=>({...g,needs_review:true,topology_snapshot_id:null}));
      state.legacy=data.assignments||data.legacy_assignments||{};state.members={};
      state.revision+="i";state.session+="i";return {...snapshot(),saved:true};
    },
  }};
}
(async () => {
  const launch = process.env.PPM_CHROMIUM_BINARY
    ? {executablePath: process.env.PPM_CHROMIUM_BINARY}
    : {channel: "chrome"};
  const browser = await chromium.launch({...launch, headless: true});
  try {
    const errors=[];
    const startPage=async(topology)=>{
      const p=await browser.newPage({viewport:{width:1040,height:760}});
      p.setDefaultTimeout(6000);
      p.on("pageerror",error=>errors.push(error.message));
      p.on("dialog",dialog=>dialog.accept());
      await p.addInitScript(installBridge,topology);
      await p.goto(url);
      await p.getByRole("navigation",{name:"专业模式导航"}).getByRole("button",{name:"进程工具",exact:true}).click();
      await p.locator("#pa-tbody tr[data-pid='234']").waitFor();
      return p;
    };
    const page=await startPage(makeTopology("physical_core",[1],{snapshot:"initial"}));
    const nav=page.getByRole("navigation",{name:"专业模式导航"});
    const detail=page.locator("#pa-detail"), status=detail.getByRole("status");
    const row=pid=>page.locator(`#pa-tbody tr[data-pid="${pid}"]`);
    // Same app collapses independent from another same-name app; unverified rows are visible but not selectable.
    await page.locator('[data-app-icon="app-a"] img').first().waitFor();
    assert.equal(await page.locator('[data-app-icon="app-b"] img').count(),0);
    assert.equal(await row(345).locator("[data-app-icon]").count(),0);
    const iconRequests=await page.evaluate(()=>processDraftTest.iconRequests.flat());
    assert.equal(iconRequests.filter(t=>t.application_key==="app-a").length,1);
    assert.ok(iconRequests.every(t=>Object.keys(t).sort().join(",")==="application_key,operation_token,snapshot_version"));
    await page.evaluate(()=>{processDraftTest.changedApp="app-d";processDraftTest.holdIconKey="app-d";});
    await page.waitForFunction(()=>typeof processDraftTest.releaseIcon==="function");
    await page.evaluate(()=>{processDraftTest.changedApp="app-e";});
    await row(234).locator('[data-app-icon="app-e"]').waitFor();
    await page.evaluate(()=>{processDraftTest.holdIconKey=null;processDraftTest.releaseIcon();});
    await page.waitForFunction(()=>processDraftTest.iconRequests.flat().some(t=>t.application_key==="app-e"));
    assert.equal(await row(234).locator("img").count(),0);
    assert.equal(await row(234).locator('[data-app-icon="app-d"]').count(),0);
    assert.equal(await page.locator(".pa-app-parent").count(),1);
    assert.equal(await row(345).locator("input").isDisabled(),true);
    assert.equal(await page.locator(".pa-app-expand").getAttribute("aria-expanded"),"false");
    assert.equal(await row(123).count(),0);assert.equal(await row(234).count(),1);
    await page.evaluate(()=>{processDraftTest.extra=true;});
    await page.locator(".pa-app-expand").getByText(/3 个实例/).waitFor();
    await page.evaluate(()=>{processDraftTest.extra=false;});
    await page.locator(".pa-app-expand").getByText(/2 个实例/).waitFor();
    await page.locator("#pa-q").fill("123");
    await row(123).waitFor();
    await page.locator("#pa-q").fill("");
    assert.equal(await row(123).count(),0);
    await page.locator(".pa-app-expand").click();
    await row(234).locator("input").check();
    assert.match(await page.locator("#pa-bulk-n").textContent(),/^1$/);
    await page.locator("#pa-bulk-move").selectOption("test");
    await status.getByText("已加入分组，尚未应用核心设置。").waitFor();
    assert.deepEqual(await page.evaluate(()=>processDraftTest.moves[0][3]),[
      {instance_key:"234:3",operation_token:"t:234:3",snapshot_version:"v1"}]);
    await row(234).locator("input").check();
    await page.locator("#pa-bulk-remove").click();
    await status.getByText("已移出分组，系统绑定未改变。").waitFor();
    assert.equal(await page.evaluate(()=>processDraftTest.members["234:3"]),undefined);
    await page.locator(".pa-grp[data-id=test]").click();
    assert.equal(await row(234).count(),0);
    const apply=detail.getByRole("button",{name:"应用到整组"});
    const save=detail.getByRole("button",{name:"保存分组方案"});
    const hint=detail.locator("#pa-write-hint");
    assert.equal(await apply.isDisabled(),true);
    assert.match(await hint.innerText(),/^硬绑定：当前版本仅支持预览和保存此方案/);
    await detail.getByRole("button",{name:"软偏好（推荐）"}).click();
    await page.evaluate(()=>{processDraftTest.editResult={status:"invalid",reason:"invalid_cores"};});
    await save.click();
    await status.getByText(/核心方案格式无效/).waitFor();
    assert.equal(await detail.locator("#pa-dirty").isVisible(),true);
    await page.evaluate(()=>{processDraftTest.editResult=null;});
    await save.click();
    await status.getByText("已保存分组方案，未修改系统设置。").waitFor();
    assert.equal(await detail.locator("#pa-dirty").isHidden(),true);
    assert.equal(await save.isDisabled(),true);
    assert.deepEqual(await page.evaluate(()=>processDraftTest.saves[0]),{id:"test",mode:"cpuset",prio:"unchanged",cores:[0],topology_snapshot_id:"initial"});

    const firstChip=detail.locator("[data-lp='0']"),secondChip=detail.locator("[data-lp='1']");
    assert.equal(await firstChip.locator(".pa-chip-unknown").isVisible(),true);
    await page.evaluate(()=>{processDraftTest.perCore=[null,0];});
    await page.waitForFunction(()=>document.querySelector('#pa-detail [data-lp="1"]').dataset.utilization==="available");
    assert.equal(await firstChip.locator(".pa-chip-unknown").isVisible(),true);
    assert.match(await secondChip.getAttribute("title"),/占用 0%/);

    await row(123).locator("input").check();
    await row(124).locator("input").check();
    await page.locator("#pa-q").fill("123");
    assert.equal(await page.locator("#pa-bulk-n").textContent(),"1");
    await page.locator("#pa-selected-preview").click();
    const dialog=page.locator("#pa-group-dialog");
    assert.match(await dialog.innerText(),/已选 1 个运行实例/);assert.doesNotMatch(await dialog.innerText(),/PID 124/);
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/已核对计划中的变化/).waitFor();
    assert.equal(await dialog.getByRole("button",{name:"应用到已选（本机确认）"}).isDisabled(),true);
    assert.match(await dialog.locator("#pa-preview-results").innerText(),/未设置默认 CPU 集合/);
    assert.deepEqual(await page.evaluate(()=>processDraftTest.previews[0].request.targets.map(t=>t.instance_key)),["123:1"]);
    assert.equal(await page.evaluate(()=>processDraftTest.previews[0].request.purpose),"selected");
    await dialog.getByRole("button",{name:"取消"}).click();
    await detail.getByRole("button",{name:"查看整组目标"}).click();
    assert.match(await dialog.innerText(),/整组（2 个运行实例）/);assert.match(await dialog.innerText(),/PID 124/);
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/部分目标已核对/).waitFor();
    assert.match(await dialog.locator("#pa-preview-results").innerText(),/实例已退出、身份或凭据不可用/);
    const whole=await page.evaluate(()=>processDraftTest.previews[1].request);
    assert.equal(whole.purpose,"whole_group");assert.equal(whole.group_id,"test");
    assert.deepEqual(whole.targets.map(t=>t.instance_key).sort(),["123:1","124:2"]);
    assert.deepEqual(whole.visible_instance_keys,["123:1"]);
    await page.waitForFunction(()=>processDraftTest.closedViews.includes("view-2"));
    // Wake while the native request is pending invalidates the view and drops its late result.
    await page.evaluate(()=>{processDraftTest.holdPreview=true;});
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await page.waitForFunction(()=>typeof processDraftTest.releasePreview==="function");
    await page.evaluate(()=>window.desktopEvent({type:"wake"}));
    await dialog.waitFor({state:"hidden"});
    await page.evaluate(()=>{processDraftTest.releasePreview();processDraftTest.holdPreview=false;});
    await page.waitForFunction(()=>processDraftTest.closedViews.includes("view-3"));
    await page.waitForFunction(()=>!el("pa-new-group").disabled);
    await detail.getByRole("button",{name:"查看整组目标"}).click();
    await page.evaluate(()=>{processDraftTest.previewResult={status:"blocked",reason:"topology_changed_or_unavailable",write_available:false,targets:[]};});
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/CPU 拓扑已变化或不可用/).waitFor();
    assert.equal(await dialog.getByRole("button",{name:"读取设置并预览"}).isDisabled(),true);
    await dialog.getByRole("button",{name:"取消"}).click();
    await page.evaluate(()=>{processDraftTest.previewResult=null;});
    await detail.getByRole("button",{name:"刷新分组"}).click();
    await page.waitForFunction(()=>!el("pa-new-group").disabled);
    await page.locator("#pa-q").fill("");
    const appAfterFilter=page.locator(".pa-app-expand").filter({hasText:"same.exe · 2 个实例"});
    await appAfterFilter.waitFor();
    if(await appAfterFilter.getAttribute("aria-expanded")==="false"){
      assert.equal(await row(124).count(),0);
      await appAfterFilter.click();
    }
    await row(124).waitFor();
    assert.equal(await row(124).locator("input").isChecked(),false);
    if(await page.locator("#pa-bulk").isVisible())await page.locator("#pa-bulk-clear").click();
    await page.evaluate(()=>{processDraftTest.metricsUnavailable=true;});
    await page.waitForFunction(()=>document.getElementById("pa-empty").textContent.includes("暂时无法读取"));
    assert.equal(await detail.getByRole("button",{name:"删除分组"}).isDisabled(),true);
    await page.evaluate(()=>{processDraftTest.metricsUnavailable=false;});
    await page.waitForFunction(()=>!document.querySelector("[data-delete-group]").disabled);

    await page.locator("#pa-new-group").click();
    assert.equal(await dialog.getByRole("button",{name:"创建分组"}).isDisabled(),true);
    await dialog.getByRole("textbox").fill("所有进程");
    assert.match(await dialog.innerText(),/保留名称/);
    await dialog.getByRole("textbox").fill("测试分组");
    assert.match(await dialog.innerText(),/同名分组/);
    await dialog.getByRole("textbox").fill("  视频剪辑  ");
    await dialog.getByRole("button",{name:"创建分组"}).click();
    await detail.getByRole("heading",{name:"视频剪辑"}).waitFor();
    assert.equal(await detail.locator(".pa-chip.on").count(),0);
    await detail.getByRole("button",{name:"重命名"}).click();
    await dialog.getByRole("textbox").fill("音视频");
    await dialog.getByRole("button",{name:"保存名称"}).click();
    await detail.getByRole("heading",{name:"音视频"}).waitFor();
    await detail.getByRole("button",{name:"删除分组"}).click();
    assert.equal(await dialog.getByRole("button",{name:"取消"}).evaluate(b=>b===document.activeElement),true);
    await dialog.getByRole("button",{name:"删除分组"}).click();
    await detail.getByRole("heading",{name:"CPU 总览"}).waitFor();
    assert.equal(await page.evaluate(()=>processDraftTest.groups.length),1);

    // A failed or stale membership result cannot fabricate confirmation.
    await row(234).locator("input").check();
    await page.evaluate(()=>{processDraftTest.moveResult={status:"invalid",reason:"instance_changed"};});
    await page.locator("#pa-bulk-move").selectOption("test");
    await status.getByText(/进程实例已变化/).waitFor();
    assert.equal(await page.locator("#pa-bulk-move").isDisabled(),true);
    assert.equal(await row(234).locator("input").isChecked(),true);
    await page.evaluate(()=>{processDraftTest.moveResult=null;});
    await detail.getByRole("button",{name:"刷新分组"}).click();
    await page.waitForFunction(()=>!document.getElementById("pa-bulk-move").disabled);
    assert.equal(await page.evaluate(()=>processDraftTest.members["234:3"]),undefined);

    await page.locator("#pa-selected-preview").click();
    assert.equal(await dialog.getByRole("button",{name:"读取设置并预览"}).isDisabled(),true);
    await dialog.getByRole("checkbox",{name:"选择逻辑处理器 0"}).check();
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/已核对计划中的变化/).waitFor();
    const independent=await page.evaluate(()=>processDraftTest.previews.at(-1).request);
    assert.equal(independent.group_id,null);assert.deepEqual(independent.cores,[0]);
    assert.match(await dialog.locator("#pa-preview-results").innerText(),/本次读取完成时间.*仅本次读取/);
    await page.evaluate(()=>{processDraftTest.wrongHidden=true;});
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/回执范围或读数不一致/).waitFor();
    await page.evaluate(()=>{processDraftTest.wrongHidden=false;});
    await dialog.locator("#pa-preview-config select").selectOption("affinity");
    await dialog.getByRole("button",{name:"读取设置并预览"}).click();
    await dialog.getByText(/目标未能核对/).waitFor();
    assert.doesNotMatch(await dialog.locator("#pa-preview-results").innerText(),/已核对计划中的变化/);
    await dialog.getByRole("button",{name:"取消"}).click();
    const unread=row(345),zero=row(456);
    assert.deepEqual(await unread.locator("td").allTextContents().then(v=>v.slice(3,6)),["—","—","—"]);
    assert.deepEqual(await zero.locator("td").allTextContents().then(v=>v.slice(3,6)),["0","0.0%","0 MB"]);
    await page.evaluate(()=>{processDraftTest.unreadCPU=0;processDraftTest.unreadMem=0;});
    await page.waitForFunction(()=>document.querySelector("#pa-tbody tr[data-pid='345']").children[4].textContent==="0.0%");
    await page.evaluate(()=>{processDraftTest.unreadCPU=null;processDraftTest.unreadMem=null;});
    await page.waitForFunction(()=>document.querySelector("#pa-tbody tr[data-pid='345']").children[4].textContent==="—");
    await page.locator("#pa-bulk-clear").click();
    await row(123).locator("input").check();
    await page.evaluate(()=>{processDraftTest.reused=true;delete processDraftTest.members["123:1"];processDraftTest.session+="r";});
    await page.waitForFunction(()=>document.querySelector("#pa-tbody tr[data-pid='123']").dataset.instanceKey==="123:9");
    assert.equal(await row(123).locator("input").isChecked(),false);
    assert.equal(await page.locator("#pa-bulk").isHidden(),true);
    await page.locator("#pa-new-group").click();
    await dialog.getByRole("textbox").fill("保留输入");
    await page.evaluate(()=>{processDraftTest.editResult={status:"unavailable",reason:"read_or_save_failed"};});
    await dialog.getByRole("button",{name:"创建分组"}).click();
    await dialog.getByText(/未能确认分组操作结果/).waitFor();
    assert.equal(await dialog.getByRole("textbox").inputValue(),"保留输入");
    await dialog.getByRole("button",{name:"取消"}).click();
    await page.evaluate(()=>{processDraftTest.editResult=null;processDraftTest.loadError=true;});
    await detail.getByRole("button",{name:"刷新分组"}).click();
    await status.getByText(/原文件未被覆盖/).waitFor();
    assert.equal(await page.locator(".pa-grp[data-id=test]").count(),1);
    assert.equal(await page.locator("#pa-new-group").isDisabled(),true);
    await page.evaluate(()=>{processDraftTest.loadError=false;});
    await detail.getByRole("button",{name:"刷新分组"}).click();
    await page.waitForFunction(()=>!el("pa-new-group").disabled);
    const file=page.waitForEvent("filechooser");
    await page.locator("#pa-import").click();
    await (await file).setFiles({name:"legacy.json",mimeType:"application/json",buffer:Buffer.from(JSON.stringify({
      optimizing:true,groups:[{id:"legacy",name:"旧方案",cores:[0,99],mode:"cpuset",prio:"normal"}],
      assignments:{"same.exe":"legacy"}
    }))});
    await page.locator(".pa-grp[data-id=legacy]").waitFor();
    assert.deepEqual(await page.evaluate(()=>processDraftTest.members),{});
    assert.deepEqual(await page.evaluate(()=>processDraftTest.groups[0].cores),[0,99]);
    await page.locator(".pa-grp[data-id=legacy]").click();
    assert.match(await detail.innerText(),/旧关联 1 项待重新确认/);
    assert.equal(await detail.locator(".pa-chip.on").count(),0);
    await page.locator(".pa-grp[data-id=all]").click();
    await page.evaluate(()=>{processDraftTest.iconFailure=true;processDraftTest.stormCount=136;});
    await row(735).waitFor();
    for(let batch=0;batch<17;batch++){
      await page.locator("#pa-q").fill("iconbatch"+String(batch).padStart(2,"0"));
      await page.waitForFunction(key=>processDraftTest.iconRequests.flat().some(t=>t.application_key===key),"storm-"+batch*8);
    }
    const beforeEviction=await page.evaluate(()=>processDraftTest.iconRequests.flat().filter(t=>t.application_key==="storm-0").length);
    await page.locator("#pa-q").fill("iconbatch00");
    await page.waitForFunction(n=>processDraftTest.iconRequests.flat().filter(t=>t.application_key==="storm-0").length>n,beforeEviction);
    assert.ok(await page.evaluate(()=>processDraftTest.iconRequests.every(t=>t.length<=8)));
    assert.deepEqual(await page.evaluate(()=>processDraftTest.writes),[]);
    // Mock admitted capability only. The real provider remains release-denied.
    const admitted=await startPage({...makeTopology("physical_core",[1]),mockRelease:true});
    const nativeDialog=admitted.locator("#pa-group-dialog"), nativeResult=nativeDialog.locator("#pa-preview-results");
    const applyButton=nativeDialog.getByRole("button",{name:"应用到已选（本机确认）"});
    await admitted.locator("#pa-tbody tr[data-pid='234'] input").check();
    await admitted.locator("#pa-selected-preview").click();
    const core=n=>nativeDialog.getByRole("checkbox",{name:"选择逻辑处理器 "+n});
    await core(0).check();
    await nativeDialog.getByRole("button",{name:"读取设置并预览"}).click();
    await applyButton.waitFor();await admitted.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
    // Same PID/creation with changed verified application identity must
    // invalidate the previous receipt before a native call can begin.
    await admitted.evaluate(()=>{processDraftTest.changedApp="app-new";});
    await nativeResult.getByText(/实例、配置或拓扑已变化/).waitFor();
    assert.equal(await applyButton.isDisabled(),true);
    assert.equal(await admitted.evaluate(()=>processDraftTest.actualApplies.length),0);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    await admitted.locator("#pa-selected-preview").click();await core(0).check();
    await nativeDialog.getByRole("button",{name:"读取设置并预览"}).click();
    await admitted.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
    // Editing after preview consumes the renderer's view, not the system.
    await core(1).check();assert.equal(await applyButton.isDisabled(),true);
    await core(1).uncheck();
    await nativeDialog.getByRole("button",{name:"读取设置并预览"}).click();
    await admitted.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
    await admitted.evaluate(()=>{
      processDraftTest.holdApply=true;const b=document.getElementById("pa-apply-result");b.click();b.click();
    });
    await admitted.waitForFunction(()=>typeof processDraftTest.releaseApply==="function");
    const dispatched=await admitted.evaluate(()=>processDraftTest.actualApplies);
    assert.equal(dispatched.length,1);
    await admitted.evaluate(()=>window.dispatchEvent(new Event("blur")));
    assert.equal(await nativeDialog.isVisible(),true);
    assert.equal(await admitted.evaluate(view=>processDraftTest.closedViews.includes(view),dispatched[0][0]),false);
    await admitted.evaluate(()=>{processDraftTest.releaseApply();processDraftTest.holdApply=false;});
    await nativeResult.getByText(/已读回核对/).first().waitFor();
    assert.match(await nativeResult.innerText(),/系统读回：0/);
    assert.equal(await applyButton.isDisabled(),true);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    // Restoration is a new read against the private native first/last record.
    await admitted.locator("#pa-restore-selected").click();
    const restoreButton=nativeDialog.getByRole("button",{name:"恢复此进程（本机确认）"});
    await admitted.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
    assert.match(await nativeResult.innerText(),/首次原设置：未设置默认 CPU 集合/);
    assert.match(await nativeResult.innerText(),/系统当前：0/);
    await restoreButton.click();
    await nativeResult.getByText(/已核对恢复/).waitFor();
    assert.match(await nativeResult.innerText(),/系统读回：未设置默认 CPU 集合/);
    assert.equal(await admitted.evaluate(()=>processDraftTest.actualRestores.length),1);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    // An ambiguous mutation may read back the requested value yet remain unknown.
    await admitted.locator("#pa-selected-preview").click();
    await core(1).check();await nativeDialog.getByRole("button",{name:"读取设置并预览"}).click();
    await admitted.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
    await admitted.evaluate(()=>{processDraftTest.applyUnknown=true;});
    await applyButton.click();
    await nativeResult.getByText(/不能重复提交/).waitFor();
    assert.equal(await applyButton.isDisabled(),true);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    await admitted.locator("#pa-selected-preview").click();
    await core(0).check();await nativeDialog.getByRole("button",{name:"读取设置并预览"}).click();
    await nativeResult.getByText(/此前操作结果未确认/).waitFor();
    assert.equal(await applyButton.isDisabled(),true);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    await admitted.locator("#pa-recheck-selected").click();
    await nativeResult.getByText(/原操作仍未核对/).waitFor();
    assert.match(await nativeResult.innerText(),/本次读取：1/);
    assert.equal(await nativeDialog.locator("#pa-apply-result").isHidden(),true);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    await admitted.locator("#pa-restore-selected").click();
    await nativeResult.getByText(/写入结果尚未确认/).waitFor();
    assert.equal(await restoreButton.isDisabled(),true);
    await nativeDialog.getByRole("button",{name:"取消"}).click();
    assert.equal(await admitted.evaluate(()=>processDraftTest.actualApplies.length),2);
    assert.equal(await admitted.evaluate(()=>processDraftTest.actualRestores.length),1);
    assert.equal(await admitted.evaluate(()=>processDraftTest.rechecks.length),1);
    assert.deepEqual(await admitted.evaluate(()=>processDraftTest.writes),[]);
    await admitted.close();

    // Late native outcome settlement must survive navigation without painting
    // another dialog. Only a qualified, exact result lifts the local fence.
    for(const scenario of ["late-verified","late-unknown","mismatched-original","contradictory-blocked","canonical-blocked"]){
      const p=await startPage({...makeTopology("physical_core",[1]),mockRelease:true});
      const dialog=p.locator("#pa-group-dialog"),results=dialog.locator("#pa-preview-results");
      const nav=p.getByRole("navigation",{name:"专业模式导航"});
      const recheck=p.locator("#pa-recheck-selected");
      const select=async pid=>{const input=p.locator(`#pa-tbody tr[data-pid="${pid}"] input`);await input.waitFor();await input.check();};
      async function preview(){
        await p.locator("#pa-selected-preview").click();
        await dialog.getByRole("checkbox",{name:"选择逻辑处理器 0"}).check();
        await dialog.getByRole("button",{name:"读取设置并预览"}).click();
        await p.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
      }
      await select(234);await preview();
      await p.evaluate(scenario=>{
        processDraftTest.holdApply=scenario.startsWith("late-");
        processDraftTest.applyUnknown=scenario==="late-unknown";
        processDraftTest.mismatchedOriginal=scenario==="mismatched-original";
        processDraftTest.applyBlocked=scenario==="contradictory-blocked"?"contradictory":
          scenario==="canonical-blocked"?"canonical":null;
      },scenario);
      await dialog.getByRole("button",{name:"应用到已选（本机确认）"}).click();
      if(scenario.startsWith("late-")){
        await p.waitForFunction(()=>typeof processDraftTest.releaseApply==="function");
        const oldView=await p.evaluate(()=>processDraftTest.actualApplies[0][0]);
        await p.evaluate(()=>window.desktopEvent({type:"wake"}));
        await dialog.waitFor({state:"hidden"});
        await p.waitForFunction(view=>processDraftTest.closedViews.includes(view),oldView);
        await nav.getByRole("button",{name:"概览",exact:true}).click();
        await nav.getByRole("button",{name:"进程工具",exact:true}).click();
        await select(234);
        await recheck.waitFor();
        // Open an unrelated group-create dialog before the old call returns.
        await p.locator("#pa-new-group").click();
        const title=await dialog.locator("#pa-dialog-title").innerText();
        await p.evaluate(()=>{processDraftTest.holdApply=false;processDraftTest.releaseApply();});
        const expectedStatus=scenario==="late-verified"?"之前的操作已返回可核对结果":"之前的操作结果仍待核对";
        await p.waitForFunction(text=>document.getElementById("pa-status").textContent.includes(text),expectedStatus);
        assert.equal(await dialog.locator("#pa-dialog-title").innerText(),title);
        assert.equal(await dialog.isVisible(),true);
        await dialog.getByRole("button",{name:"取消"}).click();
        assert.equal(await recheck.isVisible(),scenario==="late-unknown");
        await p.locator("#pa-restore-selected").click();
        if(scenario==="late-verified"){
          await p.waitForFunction(()=>!document.getElementById("pa-apply-result").disabled);
          assert.match(await results.innerText(),/系统当前：0/);
        }else{
          await results.getByText(/写入结果尚未确认/).waitFor();
          assert.equal(await dialog.locator("#pa-apply-result").isDisabled(),true);
        }
      }else{
        await results.getByText(scenario==="canonical-blocked"?/没有发起系统写入/:/状态不确定/).waitFor();
        assert.doesNotMatch(await results.innerText(),/已读回核对/);
        await dialog.getByRole("button",{name:"取消"}).click();
        assert.equal(await recheck.isVisible(),scenario!=="canonical-blocked");
      }
      assert.equal(await p.evaluate(()=>processDraftTest.actualApplies.length),1);
      assert.deepEqual(await p.evaluate(()=>processDraftTest.writes),[]);
      await p.close();
    }

    for (const [kind,size] of [["ccx",4],["ccd",8]]) {
      const cpu = makeTopology(kind,[size,size]);
      const p = await startPage(cpu);
      const n = p.getByRole("navigation", {name:"专业模式导航"});
      const d = p.locator("#pa-detail");
      await d.locator(".pa-chip").first().waitFor();
      await p.locator(".pa-grp[data-id=test]").click();
      const label = kind.toUpperCase();
      const selected = ()=>d.locator(".pa-chip.on").evaluateAll(nodes=>nodes.map(n=>Number(n.dataset.lp)).sort((a,b)=>a-b));
      assert.equal(await d.locator(".pa-chip").count(),size*4);
      await d.getByRole("button",{name:label+" 0 · 每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size},(_,i)=>i));
      await d.getByRole("button",{name:label+" 1 · 每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size},(_,i)=>i+size));
      await d.getByRole("button",{name:"每核 1 线程",exact:true}).click();
      assert.deepEqual(await selected(),Array.from({length:size*2},(_,i)=>i));
      assert.equal(await d.getByRole("button",{name:"应用到整组"}).isDisabled(),true);
      if (kind === "ccx") assert.doesNotMatch(await d.innerText(),/CCD/);
      await d.getByRole("button",{name:"保存分组方案"}).click();
      await d.getByText("已保存分组方案，未修改系统设置。").waitFor();
      const saved = await p.evaluate(()=>processDraftTest.saves.at(-1));
      assert.equal(saved.topology_snapshot_id,cpu.snapshot_id);
      // A new native snapshot cannot silently reuse a numeric selection.
      await p.evaluate(({cpu,label})=>{
        processDraftTest.oldQuick=[...document.querySelectorAll(".pa-quick button")]
          .find(b=>b.textContent===label+" 0 · 每核 1 线程");
        processDraftTest.topology=cpu;
        window.desktopEvent({type:"wake"});
      },{cpu:makeTopology("l3_cache",[size,size],{snapshot:"changed",confirmed:false}),label});
      await d.getByText("旧分组或拓扑已变化，请重新选择核心。旧配置暂时保留。").waitFor();
      await p.evaluate(()=>processDraftTest.oldQuick.click());
      assert.equal(await d.locator(".pa-chip.on").count(),0);
      assert.equal(await d.getByRole("button",{name:/L3.*每核/}).count(),0);
      assert.equal(await d.getByRole("button",{name:"保存分组方案"}).isDisabled(),true);
      assert.deepEqual(await p.evaluate(()=>processDraftTest.saves.at(-1)),saved);
      await p.locator("#pa-new-group").click();
      const nameDialog=p.locator("#pa-group-dialog");
      await nameDialog.getByRole("textbox").fill("新分组测试");
      await nameDialog.getByRole("button",{name:"创建分组"}).click();
      await d.getByText(/尚未选择核心，至少选择/).waitFor();
      assert.equal(await d.locator(".pa-chip.on").count(),0);
      assert.deepEqual(await p.evaluate(()=>processDraftTest.groups[1].cores),[]);
      assert.deepEqual(await p.evaluate(()=>processDraftTest.writes),[]);
      await p.close();
    }
    for (const cpu of [makeTopology("physical_core",[2,2],{multiGroup:true}),
                       makeTopology("efficiency_class",[2,2],{smt:false}),
                       {...makeTopology("physical_core",[2]),selection_scope:"read_only",
                         selection_reason:"cpu_set_topology_mismatch"}]) {
      const p = await startPage(cpu);

      const d=p.locator("#pa-detail");
      await d.locator(".pa-chip").first().waitFor();
      await p.locator(".pa-grp[data-id=test]").click();
      assert.equal(await d.locator(".pa-chip").count(),cpu.logical_count);
      if (cpu.selection_scope === "read_only") {
        assert.equal(await d.locator("button.pa-chip").count(),0);
        assert.equal(await d.locator(".pa-quick button").count(),0);
        assert.equal(await d.locator("[data-processor-group='0'][data-lp='0']").count(),1);
        if (cpu.processor_groups.includes(1)) {
          assert.equal(await d.locator("[data-processor-group='1'][data-lp='0']").count(),1);
          assert.match(await d.innerText(),/不会截断或映射到组 0/);
        } else {
          assert.match(await d.innerText(),/CPU 集合映射与拓扑无法核对/);
          assert.doesNotMatch(await d.innerText(),/其他处理器组/);
        }
      } else {
        assert.equal(await d.getByRole("button",{name:/每核 1 线程/}).count(),0);
        assert.match(await d.innerText(),/效率类别/);
        assert.doesNotMatch(await d.innerText(),/混合 P\+E/);
      }
      assert.deepEqual(await p.evaluate(()=>processDraftTest.writes),[]);
      await p.close();
    }
    assert.deepEqual(errors, []);
    console.log("Process-group guard, null/zero metrics, CCX/CCD presets, stale draft retention, multi-group read-only display, and no-SMT checks passed.");
  } finally {
    await browser.close();
  }
})().catch(error => { console.error(error); process.exitCode = 1; });
