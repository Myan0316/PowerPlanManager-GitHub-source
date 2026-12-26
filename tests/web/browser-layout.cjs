// Real Chromium regression; run with NODE_PATH pointing to an installed playwright package.
const {chromium}=require('playwright');
const fs=require('node:fs');
const path=require('node:path');
const {pathToFileURL}=require('node:url');
const assert=require('node:assert/strict');
const root=path.resolve(__dirname,'../..');
const out=process.env.PPM_BROWSER_OUTPUT || path.join(root,'tasks/T001-ui-flow/evidence/browser-final');
fs.mkdirSync(out,{recursive:true});
(async()=>{
  const launch=process.env.PPM_CHROMIUM_BINARY?{executablePath:process.env.PPM_CHROMIUM_BINARY}:{channel:'chrome'};
  const browser=await chromium.launch({...launch,headless:true});
  const page=await browser.newPage({viewport:{width:1000,height:700}});
  const report={browserVersion:browser.version(),playwrightVersion:require('playwright/package.json').version,
    checks:[],scenarios:[],errors:[],limitations:['Chromium mock bridge; not native WebView2 or Windows system DPI']};
  page.on('pageerror',e=>report.errors.push(String(e)));
  try {
    await page.addInitScript(()=>{
      const guid=i=>'00000000-0000-0000-0000-'+String(i).padStart(12,'0');
      const settings=Array.from({length:18},(_,i)=>({GroupId:guid(i+1),GroupName:i>1?'':['显示','睡眠'][i],
        SettingId:guid(i+100),Name:'多行设置名称与很长的说明文字用于验证列表不重叠 '+i,
        AcValue:10,DcValue:20,Min:0,Max:100,Increment:1,Choices:[],ReadOnlyReason:i===17?'无法可靠读取范围':''}));
      const plans=[{id:guid(999),name:'测试计划',active:true,timeouts:{display:{ac:600,dc:300},sleep:{ac:1800,dc:900}}}];
      const nvml='nvidia.nvml', pdh='windows.pdh_gpu_engine';
      const telemetry={cpu:0,mean:4.1,peak:5.2,base:3.9,power:'接通电源',gpu:[
        {name:'NVIDIA GeForce 测试显卡 '+ 'LongAdapterName'.repeat(8),usage:0,clock:2100,temperature:50,watts:100,
          sources:{usage:nvml,clock:nvml,temperature:nvml,watts:nvml}},
        {name:'测试混合来源',usage:42,temperature:45,sources:{usage:pdh,temperature:nvml},possibleDuplicate:true,
          note:'身份未关联，可能与 Windows 读数重复'},
        {name:'GPU 1 · Windows 读数',usage:25,sources:{usage:pdh},possibleDuplicate:true}
      ]};
      const gpuMetricNames={
        usage:['%',{[nvml]:'kernel_utilization',[pdh]:'busiest_engine_utilization'}],
        clock:['MHz',{[nvml]:'graphics_clock'}],
        temperature:['°C',{[nvml]:'temperature'}],
        watts:['W',{[nvml]:'power'}],
      };
      const visibilityRecords={};
      const visibilityWrites=[];
      const hidden=new Set(settings.map(s=>s.GroupId+'/'+s.SettingId));
      const firstKey=settings[0].GroupId+'/'+settings[0].SettingId;
      const preferences={CloseAction:'exit',StartInTray:false,ExternalReadOnly:false};
      window.testState={fail:true,saves:[],preferenceWrites:[],previewReads:[],draftReads:[],copyPreflightReads:[],copyRequests:[],copyActivations:[],reportSaves:[],visibilityWrites,
        explanation:{state:'cooling',basis:'all_matches_exited',restore:'recheck_after_cooldown',remaining_seconds:3}};
      window.testState.latestOutcomeReads=[];
      window.testState.lostCopyReceiptReads=0;
      window.pywebview={api:{list_plans:async()=>plans,system_accent:async()=>'#16805d',mark_draft:()=>{},
        home_status:async()=>({status:{enabled:false,matchedProcesses:window.testState.matchedProcesses || []},unknown:false,
          explanation:structuredClone(window.testState.explanation),
          planConflict:window.testState.conflict,previous:window.testState.previous}),
        preview_switch_timeline:async()=>({app_version:'fixture',preview_id:'test-only-token',events:[
          {event:'本轮让位',evidence:'来源未确认',observed_plan:'计划 1'}]}),
        save_switch_timeline:async id=>{window.testState.reportSaves.push(id);return true;},
        list_draft_parameters_locally:async id=>({status:'partial',plan_id:id,settings:[
          {group_id:'54533251-82be-4824-96c1-47b60b740d00',setting_id:'bc5038f7-23e0-4960-96da-33abaf5935ec',
            value_status:'available',name:'最大处理器状态',unit:'%',ac_value:90,dc_value:80,
            allowed_values:{kind:'range',minimum:0,maximum:100,step:5}},
          {group_id:'2a737441-1930-4402-8d77-b2bebba308a3',setting_id:'48e6b7a6-50f5-4782-a5d4-53bb8f07e226',
            value_status:'available',name:'USB 选择性暂停',unit:null,ac_value:0,dc_value:1,
            allowed_values:{kind:'enum',choices:[{value:0,label:'禁用'},{value:1,label:'启用'}]}},
          {value_status:'unverified',name:'不可核对的参数'}
        ]}),
        review_draft_copy_locally:async (raw,name)=>{
          const input=JSON.parse(raw);
          window.testState.copyPreflightReads.push([input,name]);
          if (name==='目标已存在') throw Error('目标副本名称已被使用');
          return {status:'review_only',review_id:'review-id-fixture',base_name:'当前基底',copy_name:name,
            changes:[{name:'最大处理器状态',before:80,after:input.changes[0].value,unit:'%'}]};
        },
        create_local_draft_copy:async id=>{
          window.testState.copyRequests.push(id);
          if (window.testState.samePanelCopyMode === 'cancel') {
            window.testState.latestOutcome={status:'not_executed'};
            return {status:'not_executed',message:'已取消，没有创建计划。'};
          }
          if (window.testState.samePanelCopyMode === 'verified') {
            plans.push({name:'本次核对的副本',id:guid(996),active:false});
            window.testState.latestOutcome={status:'verified'};
            return {status:'verified',copy_name:'本次核对的副本',plan_id:guid(996)};
          }
          if (window.testState.loseBothCopyReplies) {
            plans.push({name:'已创建但响应丢失的副本',id:guid(997),active:false});
            window.testState.latestOutcome={status:'verified'};
            throw Error('模拟：已创建但响应丢失');
          }
          if (window.testState.verifiedCopy) {
            plans.push({id:guid(998),name:'可启用的副本',active:false});
            return {status:'verified',copy_name:'可启用的副本',plan_id:guid(998)};
          }
          throw Error('模拟：本机响应丢失');
        },
        activate_local_draft_copy:async id=>{
          window.testState.copyActivations.push(id);
          if (!window.testState.confirmActivate) return {status:'cancelled'};
          plans.forEach(plan=>{plan.active=plan.id===guid(998);});
          window.testState.previous={from:guid(998),to:guid(999)};
          return {status:'verified',plan_id:guid(998),previous_id:guid(999)};
        },
        restore_previous:async (from,to)=>{
          if (window.testState.previous?.from!==from || window.testState.previous?.to!==to)
            throw Error('恢复目标不同');
          plans.forEach(plan=>{plan.active=plan.id===to;});
          window.testState.restoredCopyPresent=plans.some(plan=>plan.id===from && !plan.active);
          window.testState.previous=null;
        },
        local_draft_copy_result:async id=>{
          if (window.testState.loseBothCopyReplies) {
            window.testState.lostCopyReceiptReads++;
            throw Error('模拟：原回执通道未连接');
          }
          return id==='review-id-fixture' ? {status:'not_executed',message:'已取消，没有创建计划。'} : null;
        },
        latest_local_draft_copy_outcome:async (...args)=>{
          window.testState.latestOutcomeReads.push(args);
          const outcome = structuredClone(window.testState.latestOutcome || {status:'no_session_receipt'});
          if (window.testState.delayLatestOutcome) return new Promise(resolve=>{
            window.testState.resolveLatestOutcome=()=>resolve(outcome);
          });
          return outcome;
        },
        preview_pasted_draft:async raw=>{
          const input=JSON.parse(raw);
          window.testState.draftReads.push(input);
          const changes=input.changes.map((row,input_index)=>({
            input_index, name:row.unit==='%'?'最大处理器状态':(row.unit==='s'?'关闭显示器':'USB 选择性暂停'),
            before:row.unit==='%'?(input.supply==='ac'?90:80):(row.unit==='s'?120:0),after:row.value,unit:row.unit
          }));
          return {status:'preview_only',plan_id:input.plan_id,supply:input.supply,changes,issues:[]};
        },
        list_setting_explanations_locally:async()=>[{name:'最大处理器状态',meaning:'性能上限，不是固定频率。',
          tradeoff:'可能拖慢编译。',guidance:'先保留原值。'}],
        review_plan_locally:async id=>({status:'available',plan_id:id,
          conflicts:[{message:'接通电源：处理器最低值高于最高值。',values:{minimum:90,maximum:85,unit:'%'}}],
          tradeoffs:[],limitations:['没有实测温度、噪声或性能。']}),
        begin_hardware:async()=>1,
        hardware_status:async()=>{
          if (window.testState.monitorWaitForever) return new Promise(()=>{});
          const time=Date.now()-(window.testState.expireMonitor ? 6000 : 0);
          const metrics=[
            {metric:'utilization',target:'cpu.total',status:'available',value:0},
            {metric:'temperature',target:'system.thermal_zone',status:'available',value:55},
            {metric:'temperature',target:'cpu.package',status:'unavailable',value:null},
          ];
          const data=structuredClone(telemetry);
          const mode=window.testState.gpuBridgeMode;
          if (mode === 'legacy') {
            for (const gpu of data.gpu) delete gpu.sources;
          } else {
            data.gpu.forEach((gpu, i)=> {
              for (const [key, source] of Object.entries(gpu.sources)) {
                const [unit, names]=gpuMetricNames[key];
                metrics.push({metric:names[source],target:'gpu.observation.'+(i+1),unit,source,
                  status:'available',value:gpu[key],observed_at_ms:time,possible_duplicate:gpu.possibleDuplicate===true});
              }
            });
            if (mode === 'inconsistent') {
              data.gpu[0].temperature=77; // Conflicts with the same-batch metric.
              data.gpu[0].clock=99999;
              const clock=metrics.find(row=>row.metric==='graphics_clock');
              clock.value=99999;
              clock.observed_at_ms=time-5000; // Stale member in an otherwise fresh sample.
              data.gpu[0].watts=1e300;
              metrics.find(row=>row.metric==='power').value=1e300;
              data.gpu[0].sources.usage=pdh; // Cannot relabel an NVML use reading as PDH.
              data.gpu[2].usage=100;
              const pdhGauge=metrics.find(row=>row.target==='gpu.observation.3');
              pdhGauge.value=100;
              pdhGauge.source='unknown.provider';
            }
          }
          return {...data,expiresAt:time+5000,sensorSnapshot:{status:'available',observed_at_ms:time,metrics}};
        },
        pause_hardware:async()=>{},
        preferences:async()=>({settings:structuredClone(preferences),login:{state:'off'},tray:true}),
        authorization_status:async()=>({available:false}),
        read_agent_preview:async(name)=>{
          if (!preferences.ExternalReadOnly) return {status:'denied'};
          window.testState.previewReads.push(name);
          return {query:name,result:{status:'fixture'}};
        },
        save_preference:async(field,value)=>{
          if(field!=='ExternalReadOnly' || typeof value!=='boolean') throw Error('Unexpected preference');
          window.testState.preferenceWrites.push([field,value]);
          preferences[field]=value;
          return structuredClone(preferences);
        },
        operation:async(action,values)=>{
        if(action==='appearance')return {value:{Mode:'Light',Accent:'Forest'}};
        if(action==='snapshot')return {value:{PlanId:values.id,Settings:structuredClone(settings)}};
        if(action==='visibility')return {value:{entries:settings.map(s=>{
          const key=s.GroupId+'/'+s.SettingId;
          const flag=hidden.has(key);
          return {...s,Key:key,Kind:'单个设置',Snapshot:{
            GroupId:s.GroupId,SettingId:s.SettingId,Kind:'DWord',Hidden:flag,Value:flag?1:0
          }};
        }),records:structuredClone(visibilityRecords)}};
        if(action==='reveal'||action==='restoreVisibility'){
          const key=values.snapshot.GroupId+'/'+values.snapshot.SettingId;
          if(key!==firstKey) throw Error('Unexpected visibility target');
          visibilityWrites.push({action,key,body:structuredClone(values)});
          if(action==='reveal'){
            hidden.delete(key);
            visibilityRecords[key]='fixture-backup';
            return {value:'fixture-backup'};
          }
          if(values.path!=='fixture-backup') throw Error('Restore needs previewed backup');
          hidden.add(key);
          delete visibilityRecords[key];
          return {value:null};
        }
        if(action==='saveBatch'){
          window.testState.saves.push(values);
          const cancelled=window.testState.fail;
          const items=values.items.map(({groupId,settingId,expected,target})=>{
            const row=settings.find(s=>s.SettingId===settingId && s.GroupId===groupId);
            const reply={groupId,settingId};
            for(const [side,field] of [['ac','AcValue'],['dc','DcValue']]){
              const before=expected[side], next=target[side] ?? before;
              if (!cancelled) row[field]=next;
              reply[side]={before,target:next,observed:row[field],
                state:before===next?'unchanged':cancelled?'notAttempted':'verified'};
            }
            return reply;
          });
          return {value:{planId:values.id,requestId:values.requestId,status:cancelled?'cancelled':'verified',items}};
        }
        throw Error('Unexpected operation '+action);
      }}};
    });
    await page.goto(pathToFileURL(path.join(root,'src/web/index.html')).href);
    await page.waitForFunction(()=>typeof showHardware==='function'&&!busy);
    await page.locator('#mode-pro').click();
    await page.locator('#workspace-nav [data-workspace="plans"]').click();
    await page.locator('#show-monitor').click();
    await page.locator('#monitor-view').waitFor({state:'visible'});
    await page.locator('#monitor .hardware-gpu').first().waitFor({state:'visible'});
    const gpuRows=page.locator('#monitor .hardware-gpu');
    assert.equal(await gpuRows.count(),3);
    assert.equal(await page.locator('#monitor .hardware-note').count(),2);
    assert.deepEqual(await gpuRows.nth(0).locator('.hardware-source').allTextContents(),[
      ' · NVIDIA NVML（内核执行时段）',' · NVIDIA NVML',' · NVIDIA NVML',' · NVIDIA NVML']);
    assert.match(await gpuRows.nth(0).textContent(),/占用 0%.*频率 2100 MHz.*温度 50 ℃.*功耗 100\.0 W/);
    assert.deepEqual(await gpuRows.nth(1).locator('.hardware-source').allTextContents(),[
      ' · Windows PDH（最忙引擎）',' · NVIDIA NVML']);
    assert.match(await gpuRows.nth(1).textContent(),/占用 42%.*温度 45 ℃.*可能.*重复/);
    assert.match(await gpuRows.nth(2).textContent(),/占用 25%.*最忙引擎.*温度 —.*可能重复/);
    assert.equal(await gpuRows.locator('button, [tabindex]').count(),0);
    const thermal=page.locator('#monitor > div').filter({hasText:'系统热区'});
    const packageTemp=page.locator('#monitor > div').filter({hasText:'CPU 封装温度'});
    assert.match(await thermal.textContent(),/55\.0/);
    assert.match(await packageTemp.textContent(),/暂无可信封装温度/);
    for(const dark of [false,true]){
      await page.evaluate(value=>document.documentElement.dataset.dark=String(value),dark);
      for(const [width,height] of [[1000,700],[667,467],[420,460],[364,361]]){
        await page.setViewportSize({width,height});
        const errors=await page.evaluate(()=>{
          const errors=[];
          const rows=document.querySelectorAll('#monitor .hardware-gpu');
          if(rows.length!==3) errors.push('Expected three GPU rows, found '+rows.length);
          for(const row of rows){
            const box=row.getBoundingClientRect();
            if (!box.width || !box.height) errors.push('GPU row is not visible: '+row.textContent);
            const children=[...row.children].map(node=>({text:node.textContent,box:node.getBoundingClientRect()}));
            for(const {text,box:child} of children){
              if(child.left<box.left-1||child.right>box.right+1||child.top<box.top-1||child.bottom>box.bottom+1)
                errors.push('GPU row overflow: '+text);
            }
            for(let i=0;i<children.length;i++)for(let j=i+1;j<children.length;j++){
              const a=children[i].box,b=children[j].box;
              if(Math.min(a.right,b.right)-Math.max(a.left,b.left)>1&&
                 Math.min(a.bottom,b.bottom)-Math.max(a.top,b.top)>1)
                errors.push('GPU readings overlap');
            }
          }
          return errors;
        });
        const name='gpu-'+(dark?'dark':'light')+'-'+width;
        assert.deepEqual(errors,[],name);
        await page.screenshot({path:path.join(out,name+'.png'),fullPage:true});
        report.scenarios.push({width,height,name,passed:true});
      }
    }
    report.checks.push('GPU metrics label NVIDIA kernel time and Windows busiest engine separately alongside temperature, frequency and power; fit narrow and dark layouts');
    await page.evaluate(()=>{window.testState.gpuBridgeMode='legacy';});
    await gpuRows.first().getByText('· 来源未标明',{exact:true}).first().waitFor();
    assert.match(await gpuRows.first().textContent(),/占用 0%.*温度 50 ℃/);
    assert.doesNotMatch(await gpuRows.first().textContent(),/NVML|PDH/);
    await page.evaluate(()=>{window.testState.gpuBridgeMode='inconsistent';});
    await gpuRows.first().getByText('占用 — · 无法核对读数',{exact:true}).waitFor();
    assert.equal(await gpuRows.first().locator('.hardware-source').count(),0);
    assert.doesNotMatch(await gpuRows.first().textContent(),/温度 77|99999|1e\+300|功耗 100/);
    assert.doesNotMatch(await gpuRows.nth(2).textContent(),/100%|unknown\.provider/);
    assert.match(await gpuRows.nth(1).textContent(),/占用 42%.*最忙引擎.*温度 45 ℃/);
    report.checks.push('old bridge readings are labelled without claiming a source; mismatched or stale individual readings are not presented as valid');
    await page.evaluate(()=>{window.testState.gpuBridgeMode=null;window.testState.expireMonitor=true;});
    await page.getByText('上一批读数已隐藏，正在等待读取。',{exact:true}).waitFor();
    assert.equal(await thermal.count(),0);
    assert.equal(await packageTemp.count(),0);
    assert.equal(await gpuRows.count(),0);
    await page.evaluate(()=>{window.testState.expireMonitor=false;});
    await packageTemp.waitFor();
    const monitor=page.locator('#monitor');
    await monitor.focus();
    await page.keyboard.press('End');
    await page.waitForFunction(()=>document.querySelector('#monitor').scrollTop>0);
    await page.evaluate(()=>{window.testState.monitorWaitForever=true;});
    await page.getByText('上一批读数已隐藏，正在等待读取。',{exact:true}).waitFor({timeout:7000});
    assert.equal(await thermal.count(),0);
    assert.equal(await gpuRows.count(),0);
    await page.evaluate(()=>{window.testState.monitorWaitForever=false;});
    await page.keyboard.press('Escape');
    await page.locator('#monitor-view').waitFor({state:'hidden'});
    await page.waitForFunction(()=>document.activeElement.id==='show-monitor');
    report.checks.push('GUI separates CPU package from system thermal zone, drops expired GPU rows and retains keyboard scrolling and return focus');
    assert.equal(await page.locator('#monitor-comparison-toggle').isHidden(),true); // Old bridge.
    await page.evaluate(()=>{
      const base=api.hardware_status, pause=api.pause_hardware;
      const stats={observations:4,missing_observations:1};
      const w=testState.comparisonMock={calls:[],polls:0,session:20,ticket:0,frame:null,view:null};
      w.viewOf=(status, fields={})=>{
        return {ticket:w.ticket,status,target:'cpu.total',metric:'utilization',source:'windows.system_times',unit:'%',
          comparison_scope:'observations_only',workload_basis:'user_confirmed',duration_ms:w.duration,
          before:null,after:null,result:null,...fields};
      };
      w.unexpectedCompleted=()=>w.viewOf('completed',{before:stats,after:stats,
        result:{mean_basis:'accepted_samples_not_time_weighted',before_sample_mean:20,after_sample_mean:40,delta:20,
          delta_unit:'percentage_points',same_plan:true,power_source:'ac'}});
      api.begin_hardware=async()=>++w.session;
      api.hardware_status=async(g,s)=>{
        ++w.polls;
        w.frame=[g,s];
        const view=structuredClone(w.view);
        if(w.holdSample){
          w.holdSample=false;
          await new Promise(resolve=>{w.releaseSample=resolve;});
        }
        const data=await base(g,s);
        if(view) data.comparison=view;
        w.delivered=view?.status ?? null;
        return data;
      };
      api.pause_hardware=async(g,s)=>{
        w.calls.push(['pause',g,s]);
        w.view=null;
        return pause(g,s);
      };
      api.begin_monitor_comparison=async(g,s,metric,duration,confirmed)=>{
        w.calls.push(['before',g,s,metric,duration,confirmed]);
        if(w.frame?.[0]!==g||w.frame?.[1]!==s||metric!=='utilization'||confirmed!==true) return null;
        w.duration=duration;
        ++w.ticket;
        const result=w.view=w.viewOf('armed_before');
        if(w.holdStart) await new Promise(resolve=>{w.releaseStart=resolve;});
        return result;
      };
      api.continue_monitor_comparison=async(g,s,ticket,confirmed)=>{
        w.calls.push(['after',g,s,ticket,confirmed]);
        if(w.frame?.[0]!==g||w.frame?.[1]!==s||ticket!==w.ticket||confirmed!==true) return null;
        if(w.directAfter==='completed')return w.view=w.unexpectedCompleted();
        if(w.directAfter==='capturing_after')return w.view=w.viewOf('capturing_after',{before:stats,after:stats});
        return w.view=w.viewOf('armed_after',{before:stats});
      };
      api.cancel_monitor_comparison=async(g,s,ticket)=>{
        w.calls.push(['cancel',g,s,ticket]);
        if(w.frame?.[0]!==g||w.frame?.[1]!==s||ticket!==w.ticket) return null;
        return w.view=w.cancelCompletes ? w.unexpectedCompleted() : w.viewOf('cancelled');
      };
    });
    await page.locator('#show-monitor').click();
    const toggle=page.getByRole('button',{name:'前后对照',exact:true});
    await toggle.focus();
    await page.keyboard.press('Enter');
    const comparison=page.getByRole('region',{name:'CPU 利用率前后对照'});
    const begin=comparison.getByRole('button',{name:'开始记录前段'});
    const after=comparison.getByRole('button',{name:'开始记录后段'});
    const stats=comparison.locator('#monitor-comparison-statistics');
    const watch=()=>page.evaluate(()=>structuredClone({
      calls:testState.comparisonMock.calls,polls:testState.comparisonMock.polls,frame:testState.comparisonMock.frame
    }));
    assert.equal(await begin.isDisabled(),true);
    await comparison.getByLabel('每段时长（6–120 秒）').fill('5');
    await comparison.getByLabel('确认将用相同负载记录前后两段').check();
    assert.equal(await begin.isDisabled(),true);
    await comparison.getByLabel('每段时长（6–120 秒）').fill('12');
    await begin.dispatchEvent('click');
    assert.deepEqual((await watch()).calls,[]); // Untrusted dispatch is not consent.
    await begin.focus();
    await page.keyboard.press('Enter');
    await comparison.getByText('前段已准备，等待下一份有效监控读数。',{exact:true}).waitFor();
    const [generation,session]=(await watch()).frame;
    assert.deepEqual((await watch()).calls,[['before',generation,session,'utilization',12000,true]]);
    // A syntactically valid result on the exact original lifetime and ticket
    // is still not evidence of the current user's second local consent.
    await page.evaluate(()=>{
      const w=testState.comparisonMock;
      w.view=w.unexpectedCompleted();
    });
    await page.waitForFunction(()=>testState.comparisonMock.delivered==='completed');
    await comparison.getByText('前段已准备，等待下一份有效监控读数。',{exact:true}).waitFor();
    assert.doesNotMatch(await stats.textContent(),/20\.0|→|百分点/);
    assert.equal((await watch()).calls.filter(call=>call[0]==='after').length,0);
    await page.evaluate(()=>{
      const w=testState.comparisonMock;
      w.view=w.viewOf('ready_after',{ticket:w.ticket+1,before:{observations:99,missing_observations:0}});
    });
    const pollCount=(await watch()).polls;
    await page.waitForFunction(count=>testState.comparisonMock.polls>count,pollCount);
    assert.equal(await after.isVisible(),false); // A different ticket cannot open the after window.
    await page.evaluate(()=>{
      const w=testState.comparisonMock;
      w.view=w.viewOf('ready_after',{before:{observations:4,missing_observations:1}});
    });
    await after.waitFor();
    assert.equal(await after.isDisabled(),true);
    await comparison.getByLabel('确认目前与前段负载相同').check();
    // A reply that skips arming is not a verified after acknowledgement,
    // even when obtained directly from a real confirmation click.
    for(const state of ['capturing_after','completed']) {
      await page.evaluate(state=>{testState.comparisonMock.directAfter=state;},state);
      await after.click();
      await comparison.getByText('未能核对本次操作；未显示新的对照结果。',{exact:true}).waitFor();
      assert.doesNotMatch(await stats.textContent(),/20\.0|→|百分点|后段：/);
    }
    await page.evaluate(()=>{testState.comparisonMock.directAfter=null;});
    await after.click();
    await comparison.getByText('后段已准备，等待下一份有效监控读数。',{exact:true}).waitFor();
    assert.deepEqual((await watch()).calls.at(-1),['after',generation,session,1,true]);
    await page.evaluate(()=>{
      const w=testState.comparisonMock;
      w.view=w.viewOf('completed',{before:{observations:4,missing_observations:1},after:{observations:5,missing_observations:0},
        result:{mean_basis:'accepted_samples_not_time_weighted',before_sample_mean:27,after_sample_mean:32,delta:5,
          delta_unit:'percentage_points',same_plan:false,power_source:'ac'}});
    });
    await comparison.getByText('已完成两段对照。',{exact:true}).waitFor();
    assert.match(await stats.textContent(),/27\.0 % → 32\.0 %.*\+5\.0 个百分点.*两段计划不同.*前段：4 个有效样本 · 未纳入 1 个.*后段：5.*每段首批只用于准备.*其他无法核对的读数也不计入均值.*未按时间加权.*不能证明/);
    assert.doesNotMatch(await comparison.textContent(),/温度|峰值频率/);
    assert.equal(await page.evaluate(()=>{const p=document.querySelector('#monitor-comparison-panel');return p.scrollWidth<=p.clientWidth+1;}),true);
    await comparison.focus();
    await page.keyboard.press('End');
    await page.waitForFunction(()=>document.querySelector('#monitor-comparison-panel').scrollTop>0);
    await stats.locator('p').first().scrollIntoViewIfNeeded();
    await page.screenshot({path:path.join(out,'cpu-comparison-narrow-MOCK.png')});

    await comparison.getByLabel('确认将用相同负载记录前后两段').check();
    await begin.click();
    await comparison.getByText('前段已准备，等待下一份有效监控读数。',{exact:true}).waitFor();
    await page.evaluate(()=>{
      const w=testState.comparisonMock;
      w.holdSample=true;
      w.view=w.viewOf('capturing_before',{before:{observations:2,missing_observations:0}});
    });
    await page.waitForFunction(()=>typeof testState.comparisonMock.releaseSample==='function');
    await comparison.getByRole('button',{name:'取消对照'}).click();
    await comparison.getByText('已取消这次对照。',{exact:true}).waitFor();
    assert.deepEqual((await watch()).calls.at(-1),['cancel',generation,session,2]);
    await page.evaluate(()=>{const w=testState.comparisonMock; w.releaseSample(); delete w.releaseSample;});
    assert.doesNotMatch(await stats.textContent(),/有效样本/);
    await comparison.getByLabel('确认将用相同负载记录前后两段').check();
    await begin.click();
    await comparison.getByText('前段已准备，等待下一份有效监控读数。',{exact:true}).waitFor();
    await page.evaluate(()=>{testState.comparisonMock.cancelCompletes=true;});
    await comparison.getByRole('button',{name:'取消对照'}).click();
    await comparison.getByText('本次对照已结束，未展示结果。',{exact:true}).waitFor();
    assert.doesNotMatch(await stats.textContent(),/有效样本|20\.0/);
    await comparison.getByLabel('确认将用相同负载记录前后两段').check();
    await page.evaluate(()=>{testState.comparisonMock.holdStart=true;});
    await begin.click();
    await page.waitForFunction(()=>typeof testState.comparisonMock.releaseStart==='function');
    await page.evaluate(async()=>{await desktopEvent({type:'visibility',visible:false});});
    await comparison.waitFor({state:'hidden'});
    await page.evaluate(async()=>{
      const w=testState.comparisonMock;
      w.releaseStart();
      await desktopEvent({type:'visibility',visible:true});
    });
    await toggle.click();
    await comparison.waitFor();
    assert.equal(await comparison.getByLabel('确认将用相同负载记录前后两段').isChecked(),false);
    assert.doesNotMatch(await comparison.textContent(),/已准备|有效样本|已完成两段/);
    assert.equal((await watch()).calls.filter(call=>call[0]==='before').length,4);
    assert.equal((await watch()).calls.filter(call=>call[0]==='after').length,3);
    await page.locator('#back-monitor').click();
    await page.locator('#monitor-view').waitFor({state:'hidden'});
    report.checks.push('CPU utilization comparison uses explicit trusted controls and the monitor epoch; rejects an unconfirmed second window, misleading cancellation replies, wrong tickets and late receipts');

    await page.evaluate(()=>document.documentElement.dataset.dark='false');
    await page.setViewportSize({width:1000,height:700});
    await page.getByRole('button',{name:'打开高级参数编辑器',exact:true}).click();
    const rows=page.locator('#setting-list .parameter-row');
    const loadEditor=()=>page.waitForFunction(()=>document.querySelector('#setting-count').textContent==='18 项' &&
      !document.querySelector('#setting-list').hasAttribute('aria-busy'));
    const first=()=>rows.nth(0);
    const second=()=>rows.nth(1);
    const review=page.locator('#draft-review');
    await loadEditor();
    assert.equal(await rows.count(),10);
    for(const [width,height,name] of [[1000,700,'1000x700'],[940,620,'940x620'],[800,560,'125pct-css-equivalent'],[667,467,'150pct-css-equivalent'],[420,460,'minimum']]){
      await page.setViewportSize({width,height});
      const errors=await page.evaluate(()=>{
        const errors=[];
        for(const selector of ['#editor-view','#setting-list','#search','#refresh','#save-all']){
          const box=document.querySelector(selector).getBoundingClientRect();
          if(!box.width||!box.height||box.left<0||box.top<0||box.right>innerWidth+1||box.bottom>innerHeight+1)
            errors.push(selector);
        }
        const list=document.querySelector('#setting-list');
        if(list.scrollWidth>list.clientWidth+1) errors.push('#setting-list horizontal overflow');
        return errors;
      });
      assert.deepEqual(errors,[],name);
      await page.screenshot({path:path.join(out,name+'.png')});
      report.scenarios.push({width,height,name,passed:true});
    }
    await page.setViewportSize({width:1000,height:700});
    await page.locator('#setting-pages').getByRole('button',{name:'下一页'}).click();
    assert.equal(await rows.count(),8);
    assert.ok(await rows.last().locator('[data-side=ac]').isDisabled());
    await page.locator('#setting-pages').getByRole('button',{name:'上一页'}).click();
    await first().locator('[data-side=ac]').fill('11');
    await second().locator('[data-side=dc]').fill('22');
    await page.locator('#back-editor').click();
    await page.locator('#more-tools').click();
    await page.locator('#tools-menu [data-tool=visibility]').click();
    await page.locator('#panel').waitFor({state:'visible'});
    await page.locator('#vis-search').fill('验证列表');
    await page.locator('#vis-list button').first().waitFor({state:'visible'});
    await page.locator('#vis-search').fill('no-visibility-result');
    assert.equal(await page.locator('#reveal').isDisabled(),true);
    assert.equal(await page.locator('#restore-visibility').isDisabled(),true);
    await page.locator('#vis-search').fill('验证列表');
    await page.locator('#vis-list button').first().click();
    assert.match(await page.locator('#vis-state').textContent(),/影响本机所有计划/);
    assert.equal(await page.locator('#restore-visibility').isDisabled(),true);
    page.once('dialog',async d=>{
      assert.match(d.message(),/影响本机所有计划/);
      await d.dismiss();
    });
    await page.locator('#reveal').click();
    assert.deepEqual(await page.evaluate(()=>testState.visibilityWrites),[]);
    page.once('dialog',d=>d.accept());
    await page.locator('#reveal').click();
    await page.getByText(/显示属性已写入并读回核对/).waitFor();
    assert.equal(await page.locator('#reveal').isDisabled(),true);
    assert.equal(await page.locator('#restore-visibility').isDisabled(),false);
    page.once('dialog',d=>d.accept());
    await page.locator('#restore-visibility').click();
    await page.getByText(/原隐藏状态已恢复并核对/).waitFor();
    assert.equal(await page.locator('#restore-visibility').isDisabled(),true);
    assert.deepEqual(await page.evaluate(()=>testState.visibilityWrites.map(row=>row.action)),['reveal','restoreVisibility']);
    assert.deepEqual(await page.evaluate(()=>testState.saves),[]);
    await page.locator('#close-panel').click();
    await page.locator('[data-tool=advanced]').click();
    await loadEditor();
    assert.equal(await first().locator('[data-side=ac]').inputValue(),'11');
    assert.equal(await second().locator('[data-side=dc]').inputValue(),'22');
    await page.locator('#search').fill('no-such-setting');
    assert.equal(await rows.count(),0);
    await page.locator('#save-all').click();
    assert.equal(await page.locator('#draft-changes li').count(),2);
    await page.keyboard.press('Escape');
    await review.waitFor({state:'hidden'});
    assert.equal(await page.evaluate(()=>window.testState.saves.length),0);
    await page.locator('#search').fill('');
    await second().locator('.parameter-name').click();
    const saveOne=second().getByRole('button',{name:'仅保存此项'});
    await saveOne.click();
    await page.locator('#confirm-drafts').click();
    await page.waitForFunction(()=>document.querySelector('#draft-title').textContent.includes('已取消授权'));
    await page.locator('#cancel-drafts').click();
    assert.equal(await first().locator('[data-side=ac]').inputValue(),'11');
    assert.equal(await second().locator('[data-side=dc]').inputValue(),'22');
    await page.evaluate(()=>window.testState.fail=false);
    await saveOne.click();
    await page.locator('#confirm-drafts').click();
    await review.waitFor({state:'hidden'});
    assert.equal(await first().locator('[data-side=ac]').inputValue(),'11');
    const requests=await page.evaluate(()=>window.testState.saves);
    assert.deepEqual(requests.map(req=>req.items.map(item=>item.target)),[[{dc:22}],[{dc:22}]]);
    await page.locator('#search').focus();
    await page.keyboard.press('Tab');
    assert.equal(await page.evaluate(()=>document.activeElement.id),'hidden-settings');
    await page.emulateMedia({forcedColors:'active'});
    const selected=page.locator('#category-nav [aria-pressed=true]');
    assert.equal(await selected.evaluate(el=>getComputedStyle(el).borderTopWidth),'2px');
    await page.emulateMedia({forcedColors:'none'});
    await second().locator('[data-side=dc]').fill('23');
    await page.locator('#search').fill('no-such-setting');
    await page.locator('#save-all').click();
    assert.equal(await page.locator('#draft-changes li').count(),2);
    for(const [width,height] of [[1000,700],[420,460]]){
      await page.setViewportSize({width,height});
      assert.equal(await review.evaluate(el=>el.scrollWidth<=el.clientWidth+1),true);
      await page.screenshot({path:path.join(out,'drafts-'+width+'.png')});
    }
    await page.locator('#confirm-drafts').click();
    await review.waitFor({state:'hidden'});
    const batch=await page.evaluate(()=>window.testState.saves.at(-1));
    assert.deepEqual(batch.items.map(item=>item.target),[{ac:11},{dc:23}]);
    assert.ok(await page.locator('#save-all').isDisabled());
    report.checks.push('editor layout, pagination, read-only row, hidden-item reveal/restore preserves drafts, filtered drafts, cancelled batch, single and batch save, forced colors and keyboard navigation');
    await page.setViewportSize({width:1000,height:700});
    await page.locator('#live-plan').click();
    const explanation=page.locator('#panel-body');
    await explanation.getByRole('heading',{name:'本轮依据与恢复'}).waitFor();
    assert.match(await explanation.textContent(),/触发应用已全部退出.*还有约 3 秒/);
    await page.locator('#close-panel').click();
    await page.evaluate(async()=>{
      window.testState.explanation={state:'yielded',basis:'round_released',restore:'keep_current'};
      await workspace.sync();
    });
    await page.locator('#live-plan').click();
    assert.match(await explanation.textContent(),/无法确认是谁或哪个程序.*保留当前计划/);
    const saveReport=explanation.getByRole('button',{name:'保存为本机 JSON'});
    assert.equal(await saveReport.isVisible(),false);
    await explanation.getByRole('button',{name:'预览脱敏记录'}).click();
    const redacted=explanation.locator('.switch-timeline-preview');
    await redacted.waitFor({state:'visible'});
    assert.match(await redacted.textContent(),/来源未确认/);
    assert.doesNotMatch(await redacted.textContent(),/测试计划|00000000|test-only-token/);
    assert.deepEqual(await page.evaluate(()=>testState.reportSaves),[]);
    await saveReport.click();
    await page.getByText('已保存脱敏记录，没有上传。',{exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(()=>testState.reportSaves),['test-only-token']);
    assert.equal(await saveReport.isDisabled(),true);
    await page.locator('#close-panel').click();
    await page.evaluate(async()=>{
      window.testState.explanation={state:'matched',basis:'app_switched_to_target',restore:'after_all_matches_exit'};
      window.testState.matchedProcesses=['studio.exe'];
      window.testState.conflict={status:'possible_conflict',origin_confirmed:false};
      await workspace.sync();
    });
    await page.locator('#live-plan').click();
    assert.match(await explanation.textContent(),/仍在等待：studio\.exe/);
    await explanation.getByRole('heading',{name:'可能存在切换冲突'}).waitFor();
    assert.match(await explanation.textContent(),/无法据此判断是哪个程序操作/);
    await page.locator('#close-panel').click();
    report.checks.push('switch explanation displays cooldown and preserves uncertainty about the actor');
    await page.locator('#settings-button').click();
    await page.locator('#settings-nav [data-tab=permission]').click();
    const external=page.getByRole('switch',{name:'允许本机工具只读查询'});
    await external.waitFor({state:'visible'});
    assert.equal(await external.isChecked(),false);
    const previewShared=page.getByRole('button',{name:'预览可共享数据'});
    assert.equal(await previewShared.isDisabled(),true);
    page.once('dialog',dialog=>dialog.dismiss());
    await external.click();
    assert.equal(await external.isChecked(),false);
    assert.deepEqual(await page.evaluate(()=>window.testState.preferenceWrites),[]);
    page.once('dialog',dialog=>dialog.accept());
    await external.click();
    await page.waitForFunction(()=>window.testState.preferenceWrites.length===1 &&
      !document.querySelector('#settings').hasAttribute('aria-busy'));
    assert.equal(await external.isChecked(),true);
    await previewShared.click();
    await page.locator('.shared-query-preview').waitFor({state:'visible'});
    const shared=JSON.parse(await page.locator('.shared-query-preview').textContent());
    assert.deepEqual(shared.map(row=>row.query),['get_capabilities','get_power_state','get_sensor_snapshot','list_power_settings','review_plan']);
    await external.click();
    await page.waitForFunction(()=>window.testState.preferenceWrites.length===2 &&
      !document.querySelector('#settings').hasAttribute('aria-busy'));
    assert.equal(await external.isChecked(),false);
    assert.deepEqual(await page.evaluate(()=>window.testState.preferenceWrites),
      [['ExternalReadOnly',true],['ExternalReadOnly',false]]);
    assert.equal(await previewShared.isDisabled(),true);
    assert.equal(await page.locator('.shared-query-preview').textContent(),'');
    report.checks.push('read-only access defaults off, cancellation does not save, explicit preview, enable and revoke');
    await page.locator('#settings-close').click();
    await page.setViewportSize({width:420,height:460});
    await page.locator('#back-editor').click();
    await page.locator('#manage-plan').click();
    await page.getByRole('button',{name:'检查当前配置'}).click();
    const reviewPlan=page.locator('#panel-body');
    await reviewPlan.getByRole('heading',{name:'已确认的配置冲突'}).waitFor();
    assert.match(await reviewPlan.textContent(),/最低值高于最高值.*90% \/ 85%.*没有实测/);
    assert.deepEqual(await page.evaluate(()=>window.testState.preferenceWrites),[['ExternalReadOnly',true],['ExternalReadOnly',false]]);
    await page.locator('#close-panel').click();
    report.checks.push('professional plan review works locally with external access disabled');
    await page.locator('#manage-plan').click();
    await page.getByRole('button',{name:'解释参数'}).click();
    const explanations=page.locator('#panel-body');
    await explanations.getByText(/不代表本机支持的范围/).waitFor();
    await explanations.locator('summary').filter({hasText:'最大处理器状态'}).click();
    await explanations.getByText('取舍：可能拖慢编译。').waitFor({state:'visible'});
    assert.deepEqual(await page.evaluate(()=>window.testState.preferenceWrites),[['ExternalReadOnly',true],['ExternalReadOnly',false]]);
    await page.locator('#close-panel').click();
    report.checks.push('professional setting explanations are local and distinguish guidance from live ranges');

    await page.locator('#browse-plans').click();
    assert.equal(await page.locator('#pro-view article').isVisible(),false);
    await page.locator('#more-tools').click();
    const tools=page.locator('#tools-menu');
    await tools.getByRole('button',{name:'睡眠问题诊断'}).waitFor({state:'visible'});
    await tools.getByRole('button',{name:'管理 Windows 隐藏项'}).waitFor({state:'visible'});
    await tools.getByRole('button',{name:'返回'}).click();
    await tools.waitFor({state:'hidden'});
    assert.equal(await page.locator('#more-tools').isVisible(),true);
    report.checks.push('tools remain reachable from the single-pane plan list');
    await page.locator('#mode-normal').click();
    await page.getByRole('button',{name:'辅助定制'}).click();
    const assistantPanel = page.locator('#panel[open]');
    assert.deepEqual(await assistantPanel.evaluate(dialog => [
      getComputedStyle(dialog).animationName,
      getComputedStyle(dialog, '::backdrop').animationName,
    ]), ['ppm-dialog-enter', 'ppm-backdrop-enter']);
    await assistantPanel.evaluate(dialog => Promise.all(dialog.getAnimations().map(animation => animation.finished)));
    await page.keyboard.press('Escape');
    await page.waitForFunction(() => !document.getElementById('panel').open);
    assert.equal(await page.locator('#panel').evaluate(dialog =>
      !CSS.supports('overlay: auto') || getComputedStyle(dialog).pointerEvents === 'none'
    ), true);
    await page.getByRole('button',{name:'辅助定制'}).click();
    const checkDraft=page.getByRole('button',{name:'核对并预览'});
    const localParameter=page.getByRole('combobox',{name:'要调整的参数'});
    await localParameter.waitFor();
    const beforeSetup=await page.evaluate(()=>[window.testState.previewReads.length,window.testState.preferenceWrites.length]);
    const setup=page.getByText('连接已有助手（可选）',{exact:true});
    await setup.click();
    const executable=page.getByRole('textbox',{name:'独立 Python 环境的 python.exe'});
    const scriptPath=page.getByRole('textbox',{name:'源码中的 query_mcp.py 路径'});
    const configPreview=page.getByRole('textbox',{name:/配置预览/});
    const program='C:\\我的目录\\.venv\\Scripts\\python.exe';
    const entry='D:\\Power Plan Manager\\src\\query_mcp.py';
    await executable.fill(program);
    await scriptPath.fill('\\\\server\\shared\\query_mcp.py');
    assert.equal(await configPreview.inputValue(),'');
    await scriptPath.fill('D:\\Power Plan Manager\\..\\query_mcp.py');
    assert.equal(await configPreview.inputValue(),'');
    await scriptPath.fill(entry);
    const clientType=page.getByRole('combobox',{name:'已有客户端'});
    assert.equal(await clientType.inputValue(),'codex');
    assert.equal(await configPreview.inputValue(),
      '[mcp_servers.powerplanmanager]\ncommand = '+JSON.stringify(program)+'\nargs = ['+JSON.stringify(entry)+']');
    await clientType.selectOption('stdio');
    assert.deepEqual(JSON.parse(await configPreview.inputValue()),{powerplanmanager:{command:program,args:[entry]}});
    assert.equal(await configPreview.isEditable(),false);
    await page.getByText(/未检查文件是否存在、未修改文件，也未连接助手/).waitFor();
    assert.deepEqual(await page.evaluate(()=>[window.testState.previewReads.length,window.testState.preferenceWrites.length]), beforeSetup);
    await setup.click();
    report.checks.push('assistant setup previews safe local path arguments without applying settings or asserting connection');
    assert.deepEqual(await localParameter.locator('option').allTextContents(),['请选择','最大处理器状态','USB 选择性暂停']);
    await localParameter.selectOption('0');
    assert.equal(await checkDraft.isDisabled(),true);
    await page.getByRole('combobox',{name:'供电方式'}).selectOption('dc');
    const localValue=page.getByRole('spinbutton',{name:/目标值/});
    await page.getByText(/当前值：80%/).waitFor();
    await localValue.fill('73');
    assert.equal(await checkDraft.isDisabled(),true);
    await localValue.fill('75');
    await checkDraft.click();
    await page.getByText(/最大处理器状态：80 → 75%/).waitFor();
    assert.equal(await page.getByRole('textbox',{name:'草案 JSON'}).count(),0);
    const localRequest=await page.evaluate(()=>window.testState.draftReads.at(-1));
    assert.equal(localRequest.supply,'dc');
    assert.deepEqual(localRequest.changes.map(row=>[row.value,row.unit]),[[75,'%']]);
    const copyReview=page.locator('.draft-assistant-result').getByText('核对副本条件',{exact:true});
    await copyReview.click();
    const copyName=page.getByRole('textbox',{name:'拟用的副本名称'});
    const reviewOnly=page.getByRole('button',{name:'只核对，不创建'});
    assert.equal(await reviewOnly.isDisabled(),true);
    await copyName.fill('目标已存在');
    await reviewOnly.click();
    await page.getByText('目标副本名称已被使用',{exact:true}).waitFor();
    await copyName.fill('安静编译');
    await reviewOnly.click();
    await page.getByText(/拟用名称「安静编译」。尚未创建副本/).waitFor();
    assert.deepEqual(await page.evaluate(()=>window.testState.copyPreflightReads.at(-1)), [localRequest,'安静编译']);
    const createCopy=page.getByRole('button',{name:'请求创建副本（不启用）',exact:true});
    assert.deepEqual(await page.evaluate(()=>window.testState.copyRequests), []);
    await createCopy.click();
    await page.getByText('已取消，没有创建计划。',{exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(()=>window.testState.copyRequests), ['review-id-fixture']);
    assert.equal(await createCopy.isDisabled(),true);
    await page.getByRole('button',{name:'查询上次创建结果',exact:true}).click();
    await page.getByText('已取消，没有创建计划。',{exact:true}).waitFor();
    assert.deepEqual(await page.evaluate(()=>window.testState.copyRequests), ['review-id-fixture']);
    assert.equal(await page.getByRole('button',{name:'单独确认启用此副本'}).count(),0);
    await page.evaluate(()=>{window.testState.verifiedCopy=true;});
    await copyName.fill('可启用的副本');
    await reviewOnly.click();
    await createCopy.click();
    const enableCopy=page.getByRole('button',{name:'单独确认启用此副本'});
    await enableCopy.waitFor();
    assert.deepEqual(await page.evaluate(()=>window.testState.copyActivations),[]);
    await enableCopy.click();
    await page.getByText('已取消，本程序没有切换计划。',{exact:true}).waitFor();
    await page.evaluate(()=>{window.testState.confirmActivate=true;});
    await enableCopy.click();
    await page.getByText(/已单独确认并启用过此副本/).waitFor();
    assert.equal(await enableCopy.count(),0);
    await page.getByRole('button',{name:'关闭',exact:true}).click();
    assert.match(await page.locator('#active-plan').textContent(),/可启用的副本/);
    page.once('dialog',dialog=>dialog.accept());
    await page.getByRole('button',{name:/恢复到.*测试计划/}).click();
    await page.getByText('已恢复“测试计划”。',{exact:true}).waitFor();
    assert.match(await page.locator('#active-plan').textContent(),/测试计划/);
    assert.equal(await page.evaluate(()=>window.testState.restoredCopyPresent),true);
    await page.getByRole('button',{name:'辅助定制',exact:true}).click();
    await localParameter.selectOption('0');
    await page.getByRole('combobox',{name:'供电方式'}).selectOption('dc');
    await localValue.fill('75');
    await checkDraft.click();
    await page.getByText(/最大处理器状态：80 → 75%/).waitFor();
    report.checks.push('verified copy starts inactive, activation can cancel, and restoration is separately confirmed');

    await page.getByRole('combobox',{name:'供电方式'}).selectOption('ac');
    assert.equal(await localValue.inputValue(),'');
    assert.equal(await checkDraft.isDisabled(),true);
    assert.equal(await page.locator('.draft-assistant-result').textContent(),'');
    await localParameter.selectOption('1');
    const enumValue=page.getByRole('combobox',{name:'目标值'});
    assert.deepEqual(await enumValue.locator('option').allTextContents(),['请选择','禁用','启用']);
    assert.equal(await checkDraft.isDisabled(),true);
    await enumValue.selectOption('1');
    await checkDraft.click();
    await page.getByText('USB 选择性暂停：禁用 → 启用').waitFor();

    await page.getByRole('button',{name:'粘贴助手草案'}).click();
    const paste=page.getByRole('textbox',{name:'草案 JSON'});
    report.checks.push('no-assistant draft flow uses verified local domain, requires explicit AC/DC, and clears old preview on supply change');
    assert.equal(await checkDraft.isDisabled(),true);
    const sample=await page.locator('#panel-body details pre').textContent();
    await paste.fill(" ".repeat(8193) + sample);
    assert.equal(await checkDraft.isDisabled(),true);
    await page.getByText(/草案超过 8192 字符/).waitFor();
    await paste.fill(sample);
    await checkDraft.click();
    await page.getByRole('heading',{name:'草案可预览，未应用'}).waitFor();
    const diff=page.locator('.draft-assistant-result');
    assert.match(await diff.textContent(),/仅接通电源.*90 → 99%/);
    assert.deepEqual(await diff.getByRole('button').allTextContents(), ['移除：最大处理器状态']);
    await paste.fill(sample.replace('99','95'));
    assert.equal(await diff.textContent(),'');
    const twoChanges=JSON.parse(sample);
    twoChanges.changes.push({group_id:'7516b95f-f776-4464-8c53-06167f40cc99',
      setting_id:'3c0bc021-c8a8-4e07-a973-6b14cbcb2b7e',value:180,unit:'s'});
    await paste.fill(JSON.stringify(twoChanges));
    await checkDraft.click();
    await diff.getByRole('button',{name:'移除：最大处理器状态'}).click();
    await diff.getByText(/关闭显示器：120 → 180s/).waitFor();
    assert.deepEqual(await diff.getByRole('button').allTextContents(), ['移除：关闭显示器']);
    const draftReads=await page.evaluate(()=>window.testState.draftReads);
    assert.deepEqual(draftReads[draftReads.length-1],{...twoChanges,changes:twoChanges.changes.slice(1)});
    await diff.getByRole('button',{name:'移除：关闭显示器'}).click();
    await diff.getByText(/已移除最后一项/).waitFor();
    assert.equal(await paste.inputValue(),'');
    assert.equal(await checkDraft.isDisabled(),true);
    assert.equal(await page.evaluate(()=>window.testState.draftReads.length), draftReads.length);
    await page.locator('#close-panel').click();
    report.checks.push('assistant draft gives a local AC-only preview and revalidates single-item removals without applying');

    const reopenDraft = page.getByRole('button',{name:'辅助定制',exact:true});
    const latestOutcome = page.getByRole('button',{name:'查看本次会话的上次副本结果',exact:true});
    const outcomeStatus = page.locator('#panel-body section > [role=status]').first();
    await page.evaluate(()=>{
      const nativeList=window.pywebview.api.list_plans;
      window.testState.parityPlanReads=0;
      window.pywebview.api.list_plans=async()=>{
        window.testState.parityPlanReads++;
        return nativeList();
      };
      window.testState.loseBothCopyReplies=true;
    });
    const beforeLost = await page.evaluate(()=>({copies:testState.copyRequests.length,
      activations:testState.copyActivations.length, planReads:testState.parityPlanReads}));
    await reopenDraft.click();
    await page.getByRole('button',{name:'粘贴助手草案'}).click();
    await paste.fill(sample);
    await checkDraft.click();
    await copyReview.click();
    await copyName.fill('已创建但响应丢失的副本');
    await reviewOnly.click();
    await createCopy.click();
    await page.getByText(/结果尚未确认.*不要重复创建/).waitFor();
    await page.locator('#close-panel').click();
    await reopenDraft.click();
    assert.equal(await createCopy.count(),0);
    await latestOutcome.focus();
    await page.keyboard.press('Enter');
    await outcomeStatus.getByText(/上次已核对副本创建成功.*创建步骤没有启用/).waitFor();
    assert.deepEqual(await page.evaluate(()=>testState.latestOutcomeReads),[[]]);
    assert.equal(await page.evaluate(()=>testState.lostCopyReceiptReads),1);
    assert.equal(await enableCopy.count(),0);

    // Closing/reopening while a readonly response is pending must not
    // repaint or re-enable controls on the next panel.
    await page.evaluate(()=>{testState.delayLatestOutcome=true;});
    await latestOutcome.click();
    await page.waitForFunction(()=>typeof testState.resolveLatestOutcome==='function');
    await page.locator('#close-panel').click();
    await page.evaluate(()=>{
      testState.delayLatestOutcome=false;
      testState.latestOutcome={status:'no_session_receipt'};
    });
    await reopenDraft.click();
    await latestOutcome.click();
    await outcomeStatus.getByText(/没有可查询的记录，不代表未创建/).waitFor();
    await page.evaluate(()=>testState.resolveLatestOutcome());
    await outcomeStatus.getByText(/没有可查询的记录，不代表未创建/).waitFor();
    assert.doesNotMatch(await outcomeStatus.innerText(), /上次已核对副本创建成功|review-id-fixture/);
    assert.deepEqual(await page.evaluate(()=>({
      copies:testState.copyRequests.length,activations:testState.copyActivations.length,
      planReads:testState.parityPlanReads,readonlyCalls:testState.latestOutcomeReads
    })),{copies:beforeLost.copies+1,activations:beforeLost.activations,planReads:beforeLost.planReads,
          readonlyCalls:[[],[],[]]});
    await page.locator('#close-panel').click();
    report.checks.push('after both copy replies are lost, keyboard can query a status-only receipt from a reopened panel without readback or retry');

    await page.evaluate(()=>{
      testState.loseBothCopyReplies=false;
      testState.samePanelCopyMode='cancel';
      testState.latestOutcome={status:'verified',activation:'verified'};
      testState.resolveLatestOutcome=null;
      testState.delayLatestOutcome=true;
    });
    await reopenDraft.click();
    await page.getByRole('button',{name:'粘贴助手草案'}).click();
    await paste.fill(sample);
    await checkDraft.click();
    await copyReview.click();
    await copyName.fill('取消的下一份副本');
    await reviewOnly.click();
    await latestOutcome.click();
    await page.waitForFunction(()=>typeof testState.resolveLatestOutcome==='function');
    // Leave the dialog open; B has a distinct create request even though
    // the lookup of prior A is still waiting on the bridge.
    await createCopy.click();
    await page.getByText('已取消，没有创建计划。',{exact:true}).waitFor();
    assert.equal(await latestOutcome.isEnabled(),true);
    await page.evaluate(()=>{testState.delayLatestOutcome=false;});
    await latestOutcome.click();
    await outcomeStatus.getByText('上次请求没有执行创建。',{exact:true}).waitFor();
    await page.evaluate(()=>testState.resolveLatestOutcome());
    await outcomeStatus.getByText('上次请求没有执行创建。',{exact:true}).waitFor();
    assert.doesNotMatch(await outcomeStatus.innerText(), /已核对副本创建成功|曾单独确认并启用过/);

    // An already rendered summary must clear as soon as a create is
    // admitted, and clear again for the separate activation admission.
    await page.evaluate(()=>{testState.samePanelCopyMode='verified';testState.confirmActivate=false;});
    await copyName.fill('本次核对的副本');
    await reviewOnly.click();
    await createCopy.click();
    await enableCopy.waitFor();
    assert.equal(await outcomeStatus.textContent(),'');
    await latestOutcome.click();
    await outcomeStatus.getByText(/上次已核对副本创建成功/).waitFor();
    await enableCopy.click();
    await page.getByText('已取消，本程序没有切换计划。',{exact:true}).waitFor();
    assert.equal(await outcomeStatus.textContent(),'');
    assert.equal(await latestOutcome.isEnabled(),true);
    await page.locator('#close-panel').click();
    report.checks.push('a newer create or activation clears old copy history; same-panel delayed activation summary cannot overwrite a later cancellation');

    assert.deepEqual(report.errors,[]);report.passed=true;
  } catch(e){report.passed=false;report.failure=e.stack;process.exitCode=1;}
  finally{fs.writeFileSync(path.join(out,'results.json'),JSON.stringify(report,null,2));console.log(JSON.stringify(report));await browser.close();}
})();
