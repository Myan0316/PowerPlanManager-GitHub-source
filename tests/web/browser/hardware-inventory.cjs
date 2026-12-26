// Actual browser with read-only mock bridge. No native hardware/clipboard write.
const assert=require("node:assert/strict");
const path=require("node:path");
const {pathToFileURL}=require("node:url");
const {chromium}=require("playwright");
const app=pathToFileURL(path.resolve(__dirname,"../../../src/web/index.html")).href;
(async()=>{
  const launch=process.env.PPM_CHROMIUM_BINARY?{executablePath:process.env.PPM_CHROMIUM_BINARY}:{channel:"chrome"};
  const browser=await chromium.launch({...launch,headless:true});
  try{
    const page=await browser.newPage({viewport:{width:1100,height:700},reducedMotion:"reduce"});
    const errors=[];
    page.on("pageerror",e=>errors.push(e.message));
    await page.clock.install();
    await page.addInitScript(()=>{
      const t=window.hardwareFixture={calls:[],pending:[],copy:0,scan:0,boardFail:false,
        readingSession:0,ended:[],issued:[]};
      const field=(value,unit=null,source="windows.cim.fixture")=>({value,unit,source,observed_at_ms:Date.now(),
        status:value==null?"unavailable":"available",reason:value==null?"not_reported":null});
      const volume=(value,unit=null)=>({...field(value,unit,"windows.storage.MSFT_Partition+MSFT_Volume.DriveLetter"),scope:"drive_lettered_volumes_only"});
      const diskFields=()=>({model:field("Fixture RAID"),actual_bus:field("RAID"),disk_scope:field("Windows 报告的 RAID 设备"),
        physical_medium:{...field(null),reason:"array_or_virtual_members_unknown"},
        associated_volumes:volume("Q: 128.00 GiB"),associated_volume_count:volume(1,"count"),associated_volume_capacity:volume(128*1024**3,"bytes")});
      t.make=(category)=>({
        category,status:category==="monitors"?"unavailable":["memory","cpu","board","disks"].includes(category)?"partial":"available",
        reason:category==="monitors"?"display_path_identity_not_available":null,
        completed_at_ms:Date.now(),
        summary:category==="cpu"?{physical_cores:field(8,"count"),logical_processors:field(16,"count"),
          cpuid_family:{...field(null,"code"),scope:"single_package_firmware_report",reason:"virtualization_unverified"}}:category==="memory"?
          {reported_installed_capacity:field(32*1024**3,"bytes"),channels:field(null)}:{},
        devices:category==="monitors"?[]:category==="disks"?[{fields:diskFields()},
          {fields:{model:field("Fixture disk"),associated_volumes:{...volume(null),reason:"storage_volume_association_unverified"}}}]:[{fields:category==="board"?{model:field("Test Board"),version:field("2.0")}:
          category==="cpu"?{name:field("Test CPU")}:category==="memory"?{slot_label:field("DIMM-A"),part_number:field("SECRET-PART"),
            capacity:field(32*1024**3,"bytes"),configured_clock_reported:field(5600,"MHz")}: {name:field("Test Device")}}],
      });
      window.pywebview={api:{
        operation:async action=>({value:{Mode:"Light",Accent:"Ocean",Workspace:"normal"}}),
        plan_overview:async()=>({status:"ready",plans:[{name:"测试计划",active:true,id:"00000000-0000-4000-8000-000000000001",
          timeouts:{display:{ac:30,dc:30},sleep:{ac:60,dc:60}}}]}),
        scan_hardware_inventory:async category=>{
          t.calls.push(category);
          let row=t.make(category);
          if(category==="board"&&t.boardFail===true) row={category,status:"unavailable",reason:"timed_out",devices:[],summary:{},
            completed_at_ms:Date.now(),previous:row};
          else if(category==="board"&&t.boardFail==="busy") return {schema_version:1,status:"busy",categories:[]};
          return {schema_version:1,scan_id:++t.scan,status:row.status,categories:[row]};
        },
        get_cpu_catalog_status:async()=>({schema_version:1,builtin_version:"fixture-1",active_version:"fixture-1",active_source:"builtin",
          status:"update_source_not_configured",update_source_status:"update_source_not_configured",last_check_at_ms:null,rollback_available:false,
          operations:{check_update:{enabled:false,reason:"update_source_not_configured"},import_offline:{enabled:false,reason:"update_source_not_configured"},
            rollback:{enabled:false,reason:"no_verified_previous_version"}}}),
        get_cpu_architecture:async()=>({schema_version:2,status:"available",snapshot_id:"fixture-topology",brand:"Test CPU",
          physical_count:8,logical_count:16,source:"windows.get_logical_processor_information_ex",catalog_version:"fixture-1",classification_status:"partial",
          selection_scope:"group0",model_specification:{status:"matched_specification",sku:"Test CPU",architecture:"Fixture",physical_core_count:8,logical_processor_count:16},
          sections:[{id:"fixture-group",status:"confirmed",label:"L3 缓存组 0 · 8 核 16 线程",short_label:"L3 缓存组 0",tone:"pcore",partition_kind:"l3_cache",
            logical_processors:Array.from({length:16},(_,i)=>({group_id:0,processor_number:i})),
            processors:Array.from({length:16},(_,i)=>i),cores:Array.from({length:8},(_,i)=>({core_index:i,processors:[i,i+8],
              logical_processors:[{group_id:0,processor_number:i},{group_id:0,processor_number:i+8}]}))}]}),
        begin_inventory_readings:async()=>{t.issued.push(++t.readingSession);return t.readingSession;},
        end_inventory_readings:async session=>{t.ended.push(session);},
        hardware_inventory_readings:session=>new Promise(resolve=>{
          if(session!==t.readingSession)throw Error("Stale reading lease");
          t.pending.push(resolve);
        }),
        hardware_inventory_summary_preview:async()=>{
          t.copy++;
          return {schema_version:1,status:"partial",categories:[{...t.make("memory"),devices:[{capacity:field(32*1024**3,"bytes")}]},
            {...t.make("disks"),devices:[diskFields()]}]};
        },
        begin_hardware:async()=>1,
        hardware_status:async()=>null,
        pause_hardware:async()=>{},
      }};
      t.packet=(cpu,thermal)=>{
        const memoryAt=Date.now(), at=memoryAt-2000,row=(value,stamp)=>({target:"cpu.total",metric:"utilization",value,unit:"%",source:"windows.system_times",status:"available",observed_at_ms:stamp});
        return {sensorSnapshot:{status:"available",observed_at_ms:at,metrics:[
          row(cpu,at),{target:"cpu.package",metric:"temperature",status:"unavailable",value:null,reason:"enhanced_provider_not_enabled"},
          {target:"system.thermal_zone",metric:"temperature",value:thermal,unit:"°C",source:"windows.thermal_zone",status:"available",observed_at_ms:at},
          {target:"gpu.observation.1",metric:"kernel_utilization",value:35,unit:"%",source:"nvidia.nvml",status:"available",observed_at_ms:at}
        ]},expiresAt:at+5000,cpuHistoryBasis:"single_group_system_times",
          memoryReading:{source:"windows.global_memory_status_ex",status:"available",utilization:43,observed_at_ms:memoryAt},
          cpuHistory:[{at:at-2000,basis:"single_group_system_times",metrics:[row(cpu-2,at-2000)]},
                      {at,basis:"single_group_system_times",metrics:[row(cpu,at)]}]};
      };
    });
    await page.goto(app);
    await page.getByRole("button",{name:"专业模式"}).click();
    const nav=name=>page.getByRole("navigation",{name:"专业模式导航"}).getByRole("button",{name,exact:true});
    await nav("硬件信息").click();
    const pane=page.locator("#pro-hardware"), board=pane.locator('[data-category="board"]');
    await pane.getByText(/本机扫描 ·/).waitFor();
    assert.equal(await nav("硬件信息").getAttribute("aria-current"),"page");
    assert.match(await pane.locator('[data-category="cpu"] summary').first().innerText(),/8 核.*16 线程/);
    assert.equal(await page.evaluate(()=>hardwareFixture.calls.length),8);
    const cpu=pane.locator('[data-category=cpu]');
    await cpu.locator("summary").first().click();
    await cpu.getByText("查看识别依据",{exact:true}).click();
    assert.match(await cpu.innerText(),/离线型号资料：已收录型号资料/);
    assert.match(await cpu.innerText(),/不是同一个原子快照/);
    assert.match(await cpu.innerText(),/非逐核 CPUID 实测.*无法排除虚拟化/);
    assert.match(await cpu.innerText(),/L3 缓存组 0/);
    assert.match(await cpu.innerText(),/0 · 0/);
    await cpu.locator("summary").first().click();
    const disk=pane.locator('[data-category=disks]');
    await disk.locator("summary").first().click();
    const diskText=await disk.innerText();
    assert.match(diskText,/Windows 报告总线.*RAID/s);
    assert.match(diskText,/磁盘报告范围.*Windows 报告的 RAID 设备/s);
    assert.match(diskText,/阵列、虚拟或远程设备的物理成员未知/);
    assert.match(diskText,/关联盘符卷.*Q: 128.00 GiB/s);
    assert.match(diskText,/仅盘符卷，不包含无盘符卷/);
    assert.match(diskText,/盘符卷关联未核实/);
    await disk.locator("summary").first().click();
    await pane.locator(".hi-library summary").click();
    assert.match(await pane.locator("#hi-catalog-short").innerText(),/fixture-1/);
    assert.match(await pane.locator("#hi-catalog-reasons").innerText(),/在线更新源未配置.*暂无可回退/);
    assert.equal(await pane.locator("#hi-catalog-rollback").isDisabled(),true);
    await pane.locator(".hi-library summary").click();
    await board.locator("summary").focus(); await page.keyboard.press("Enter");
    assert.equal(await board.evaluate(n=>n.open),true);
    assert.match(await board.innerText(),/Test Board/);
    await page.evaluate(()=>{hardwareFixture.boardFail=true;});
    await board.getByRole("button",{name:"重新扫描主板"}).click();
    await board.getByText(/上次扫描 .*非当前数据/).waitFor();
    assert.doesNotMatch(await board.locator(".hi-brief").textContent(),/Test Board/);
    const past=board.locator(".hi-previous");
    await past.locator("summary").click();
    await past.locator("summary").focus();
    await page.evaluate(()=>{
      hardwareFixture.boardFail="busy";
      document.querySelector('[data-category=board] .hi-row-toolbar button').click();
    });
    await board.getByText("另一轮扫描进行中，请稍后重试",{exact:true}).first().waitFor();
    assert.equal(await past.evaluate(n=>n.open),true);
    assert.match(await past.innerText(),/Test Board/);
    assert.equal(await board.evaluate(n=>n.firstElementChild===document.activeElement),true);
    assert.equal(await page.evaluate(()=>hardwareFixture.pending.length),1);
    await page.evaluate(()=>hardwareFixture.pending[0](hardwareFixture.packet(25,81)));
    const temperature=pane.locator(".hi-metric").filter({hasText:"CPU 封装温度"});
    await temperature.getByText("—",{exact:true}).waitFor();
    if (process.env.PPM_HARDWARE_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.PPM_HARDWARE_SCREENSHOT_DIR,"wide.png")});
    assert.match(await temperature.innerText(),/尚未接入可信封装温度来源/);
    assert.match(await pane.locator(".hi-metric").filter({hasText:"系统热区"}).innerText(),/81 °C/);
    await pane.getByLabel("查看项目").selectOption("cpu");
    assert.equal(await pane.locator(".hi-metric").filter({hasText:"系统热区"}).isHidden(),true);
    await pane.getByLabel("查看项目").selectOption("all");
    await pane.getByRole("button",{name:"CPU 曲线",exact:true}).click();
    await pane.locator("#hi-history-figure").waitFor();
    assert.match(await pane.locator("#hi-history-status").innerText(),/2 条/);
    await page.clock.runFor(3100);
    // Shared CPU sample has expired, but the separately observed memory
    // reading remains current until its own deadline.
    await pane.getByRole("button",{name:"当前值",exact:true}).click();
    const memory=pane.locator(".hi-metric").filter({hasText:"内存占用"});
    assert.match(await memory.innerText(),/43 %/);
    assert.match(await pane.locator("#hi-reading-time").innerText(),/共享上次 .*已过期.*内存/);
    assert.match(await pane.locator(".hi-metric").filter({hasText:"CPU 利用率"}).innerText(),/已过期/);
    await page.clock.runFor(2100);
    assert.equal(await page.evaluate(()=>hardwareFixture.pending.length),2);
    assert.match(await memory.innerText(),/已过期/);
    assert.equal(await pane.locator("#hi-history-figure").isHidden(),true);
    await pane.getByRole("button",{name:"当前值",exact:true}).click();
    assert.match(await temperature.innerText(),/尚未接入可信封装温度来源/);
    assert.doesNotMatch(await temperature.innerText(),/已过期|上次/);
    assert.match(await pane.locator(".hi-metric").filter({hasText:"CPU 利用率"}).innerText(),/已过期/);
    await page.evaluate(()=>{
      const packet=hardwareFixture.packet(42,40);
      packet.sensorSnapshot.metrics=packet.sensorSnapshot.metrics.filter(r=>!r.target.startsWith("gpu."));
      hardwareFixture.pending[1](packet);
    });
    const gpu=pane.locator(".hi-metric").filter({hasText:"显卡 1"});
    await gpu.getByText("—",{exact:true}).waitFor();
    assert.doesNotMatch(await gpu.innerText(),/已过期|上次/);
    await page.clock.runFor(5100);
    assert.equal(await page.evaluate(()=>hardwareFixture.pending.length),3);
    assert.doesNotMatch(await gpu.innerText(),/已过期|上次/);
    await page.setViewportSize({width:420,height:460});
    await pane.getByRole("tab",{name:"设备清单"}).waitFor();
    assert.equal(await pane.locator("#hi-readings").isHidden(),true);
    assert.deepEqual(await page.evaluate(()=>hardwareFixture.ended),[1]);
    assert.equal(await board.evaluate(n=>n.open),true);
    await pane.getByRole("tab",{name:"设备清单"}).focus();
    await page.keyboard.press("ArrowRight");
    assert.equal(await pane.getByRole("tab",{name:"实时读数"}).getAttribute("aria-selected"),"true");
    assert.equal(await pane.getByRole("tabpanel",{name:"实时读数"}).isVisible(),true);
    assert.deepEqual(await page.evaluate(()=>hardwareFixture.issued),[1,2]);
    assert.equal(await pane.locator("#hi-devices").isHidden(),true);
    assert.equal(await pane.evaluate(n=>n.scrollWidth<=n.clientWidth),true);
    if (process.env.PPM_HARDWARE_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.PPM_HARDWARE_SCREENSHOT_DIR,"narrow-readings.png")});
    await pane.getByRole("tab",{name:"设备清单"}).click();
    assert.equal(await board.evaluate(n=>n.open),true);
    if (process.env.PPM_HARDWARE_SCREENSHOT_DIR) await page.screenshot({path:path.join(process.env.PPM_HARDWARE_SCREENSHOT_DIR,"narrow-devices.png")});
    await pane.getByRole("button",{name:"复制摘要"}).click();
    const dialog=page.getByRole("dialog",{name:"复制摘要前核对"});
    await dialog.waitFor();
    await dialog.getByText("请先核对内容，再手动复制。",{exact:true}).waitFor();
    const body=await dialog.locator("textarea").inputValue();
    assert.match(body,/32 GiB/); assert.doesNotMatch(body,/SECRET-PART|DIMM-A|Q:/);
    assert.match(body,/盘符卷数量：1/); assert.match(body,/盘符卷总容量：128 GiB/);
    await dialog.getByRole("button",{name:"关闭"}).click();
    assert.equal(await page.evaluate(()=>document.activeElement.id),"hi-copy-preview");
    await nav("进程工具").click();
    assert.equal(await pane.isHidden(),true);
    assert.deepEqual(await page.evaluate(()=>hardwareFixture.ended),[1,2]);
    await page.evaluate(()=>hardwareFixture.pending[2](hardwareFixture.packet(99,98)));
    await page.clock.runFor(6000);
    assert.equal(await page.evaluate(()=>hardwareFixture.pending.length),3);
    assert.deepEqual(errors,[]);
    console.log("Hardware inventory: navigation, categories, retry/previous, telemetry expiry, narrow tabs and copy preview passed");
  }finally{await browser.close();}
})().catch(e=>{console.error(e);process.exitCode=1;});
