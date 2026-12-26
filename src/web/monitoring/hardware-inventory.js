// Local device facts and shared cached telemetry. No writes or network calls.
window.hardwareInventoryView = (() => {
  const $ = id => document.getElementById(id);
  const page = $("pro-hardware");
  if (!page) return null;
  const bridge = () => window.pywebview?.api;
  const narrow = matchMedia("(max-width: 900px)");
  const categories = new Map([
    ["system", "系统"], ["cpu", "处理器"], ["adapters", "显卡"],
    ["board", "主板"], ["bios", "BIOS"], ["memory", "内存"],
    ["disks", "存储"], ["monitors", "显示器"],
  ]);
  const labels = {
    caption:"系统名称", version:"版本", build:"内部版本", architecture:"系统位数", name:"名称",
    manufacturer:"厂商", model:"型号", release_date:"发布日期", physical_cores:"当前物理核心",
    logical_processors:"当前逻辑处理器", power_source:"供电", battery_present:"电池",
    slot_label:"槽位", part_number:"料号", capacity:"容量", smbios_type_code:"SMBIOS 类型编号",
    memory_type:"内存类型", configured_clock_reported:"配置时钟（系统报告）",
    speed_raw:"Speed 原始值（单位未核实）", reported_installed_capacity:"系统报告已安装容量",
    reported_module_count:"系统报告内存条数", reported_slots:"系统报告槽位数",
    driver_version:"驱动版本", reported_interface:"Windows 报告接口", channels:"通道数",
    runtime_timings:"运行时序", runtime_voltage:"运行电压", chipset:"芯片组",
    physical_medium:"已核实物理介质", actual_bus:"Windows 报告总线", disk_scope:"磁盘报告范围",
    associated_volumes:"关联盘符卷", associated_volume_count:"盘符卷数量", associated_volume_capacity:"盘符卷总容量",
    temperature:"温度", health:"健康状态", adapter_identity:"显卡稳定身份",
    edid_identity:"EDID 路径关联", current_resolution:"桌面分辨率", signal_resolution:"报告信号分辨率",
    current_refresh_rate:"路径刷新率", signal_refresh_rate:"报告信号刷新率",
    physical_size:"物理尺寸", primary:"主屏", os_visible_capacity:"Windows 可见物理内存",
    os_available_capacity:"扫描时可用内存", memory_load_at_scan:"扫描时内存使用率",
    cpuid_vendor:"CPUID 厂商",cpuid_family:"CPUID 族",cpuid_model:"CPUID 型号",cpuid_stepping:"CPUID 步进",
  };
  const reasons = {
    source_not_established:"尚无可核实来源", not_reported:"系统未报告", unavailable_from_provider:"来源未提供",
    timed_out:"读取超时", permission_denied:"当前权限无法读取", provider_failed:"系统查询失败",
    provider_unavailable:"系统读取接口不可用", unsupported_platform:"当前平台不支持此项",
    invalid_provider_response:"系统返回无法核实", no_instances:"系统未报告设备实例",
    no_valid_fields:"未取得可核实字段", row_limit:"设备列表超过安全上限", output_limit:"读数超过安全上限",
    type_code_not_mapped:"型号类型尚未映射", topology_unavailable:"拓扑无法核对",
    enhanced_provider_not_enabled:"尚未接入可信封装温度来源",
    display_path_identity_not_available:"尚无可核实的显示器路径与身份映射",
    display_provider_failed:"显示配置查询失败", display_path_limit:"显示路径超过安全上限",
    display_mapping_unconfirmed:"显示映射尚未核实", memory_provider_failed:"内存状态读取失败",
    memory_reading_unverified:"内存状态无法核对",
    storage_scan_timed_out:"存储扫描超时", storage_disk_changed:"扫描期间磁盘信息变化",
    storage_disk_ambiguous:"磁盘标识不一致", storage_partition_ambiguous:"分区标识不一致",
    storage_volume_ambiguous:"盘符卷标识不一致", storage_volume_association_changed:"扫描期间卷关联变化",
    storage_volume_association_unverified:"盘符卷关联未核实", physical_media_unverified:"物理介质未核实",
    array_or_virtual_members_unknown:"阵列、虚拟或远程设备的物理成员未知", bus_type_not_reported:"系统未报告总线类型",
    firmware_table_unavailable:"SMBIOS 固件表不可用", invalid_firmware_table:"固件表格式无法核对",
    processor_package_ambiguous:"无法确认单处理器封装", processor_vendor_unverified:"处理器厂商无法核对",
    invalid_processor_signature:"处理器签名无效", processor_architecture_unverified:"处理器架构无法核对",
    processor_signature_not_reported:"系统未报告处理器签名", virtualization_unverified:"存在或无法排除虚拟化（含 Hyper-V/VBS），未核实本机签名",
    processor_signature_mismatch:"固件与系统报告的签名不一致", processor_signature_unavailable:"处理器签名无法核实",
    busy:"另一轮扫描进行中，请稍后重试", bridge_unavailable:"当前版本尚未开放此读取接口",
  };
  const entries = new Map();
  const states = new Map();
  const lastFacts = new Map();
  let scanning = false, started = false, tab = "devices";
  let catalogPending=false, catalogReady=false;
  let readingActive = false, readingInFlight = false, readingTimer, readingExpiry, readingGeneration = 0;
  let readingSession=null, readingHandshake=null;
  let readingPacket = null, lastReadingAt = null, readingMode = "current";
  const views = {devices:$("hi-devices"), readings:$("hi-readings")};
  const nav = key => $("workspace-nav").querySelector('[data-workspace="' + key + '"]');
  const el = (tag, value, cls) => {
    const node = document.createElement(tag);
    if (value != null) node.textContent = String(value);
    if (cls) node.className = cls;
    return node;
  };
  const validTime = value => Number.isSafeInteger(value) && value >= 0 && value <= 253402300799999;
  const time = value => validTime(value) ? new Date(value).toLocaleTimeString("zh-CN",{hour12:false}) : "时间未核实";
  const reasonText = value => reasons[value] || "读数未能核实";
  const available = row => row?.status === "available" && row.value != null;
  const fieldValue = row => {
    if (!available(row)) return "未读取";
    if (row.unit === "bytes" && Number.isFinite(row.value)) {
      const gib = row.value / 1024**3;
      return gib.toLocaleString(undefined, {maximumFractionDigits:2}) + " GiB";
    }
    if (row.value === true) return "是";
    if (row.value === false) return "否";
    if (row.value === "ac") return "接通电源";
    if (row.value === "battery") return "使用电池";
    return String(row.value) + (row.unit && !["count","code"].includes(row.unit) ? " " + row.unit : "");
  };
  const fieldText = (row, key) => available(row?.[key]) ? fieldValue(row[key]) : "";
  const meaningful = row => row && (row.status === "available" || row.status === "partial");

  function brief(record) {
    if (!record) return "等待扫描";
    if (!meaningful(record)) return reasonText(record.reason);
    const first = record.devices?.[0]?.fields || {}, summary = record.summary || {};
    const parts = {
      system:[fieldText(first,"caption"),fieldText(first,"build"),fieldText(first,"architecture")],
      cpu:[fieldText(first,"name"),
        fieldText(summary,"physical_cores") && fieldText(summary,"physical_cores") + " 核",
        fieldText(summary,"logical_processors") && fieldText(summary,"logical_processors") + " 线程"],
      adapters:[record.devices?.length ? record.devices.length + " 个系统报告显卡" : "", fieldText(first,"name")],
      board:[fieldText(first,"manufacturer"),fieldText(first,"model")],
      bios:[fieldText(first,"version"),fieldText(first,"release_date")],
      memory:[fieldText(summary,"reported_installed_capacity"),
        fieldText(summary,"reported_module_count") && fieldText(summary,"reported_module_count")+" 条（系统报告）"],
      disks:[record.devices?.length ? record.devices.length + " 个 Windows 磁盘" : "", fieldText(first,"model")],
      monitors:[record.devices?.length?record.devices.length+" 条活动显示路径":"",fieldText(first,"current_resolution"),fieldText(first,"current_refresh_rate")],
    }[record.category];
    return parts?.filter(Boolean).join(" · ") || "部分信息已读取";
  }

  function detailsFields(fields) {
    const list = el("dl", null, "hi-field-list");
    for (const [key,row] of Object.entries(fields || {})) {
      // Backend's allowlisted field names only.
      if (!labels[key]) continue;
      const name = el("dt", labels[key]), value = el("dd");
      value.append(el("b", fieldValue(row)));
      const scope = row?.scope === "drive_lettered_volumes_only" ? "仅盘符卷，不包含无盘符卷" :
        row?.scope === "single_package_firmware_report" ? "系统/SMBIOS 单封装报告，非逐核 CPUID 实测" : "";
      const detail = available(row) ? [scope, row.source || "", time(row.observed_at_ms)].filter(Boolean).join(" · ")
        : [scope,reasonText(row?.reason)].filter(Boolean).join(" · ");
      value.append(el("small", detail));
      list.append(name,value);
    }
    return list;
  }

  function recordBody(record) {
    const content = document.createDocumentFragment();
    if (record?.reason) content.append(el("p",reasonText(record.reason),"muted"));
    if (record?.summary && Object.keys(record.summary).length) content.append(detailsFields(record.summary));
    const devices = Array.isArray(record?.devices) ? record.devices : [];
    for (let i=0;i<devices.length;i++) {
      const box = el("section", null, "hi-device");
      if (devices.length > 1 || ["memory","adapters","disks"].includes(record.category)) {
        box.append(el("h3", categories.get(record.category) + " " + (i+1) + "（本轮编号）"));
      }
      box.append(detailsFields(devices[i]?.fields));
      content.append(box);
    }
    if (!record?.reason && !devices.length && !Object.keys(record?.summary || {}).length) {
      content.append(el("p", "本次没有可核实字段。", "muted"));
    }
    return content;
  }

  async function refreshCatalog() {
    if(catalogPending)return;
    catalogPending=true;
    try{
      const status=await bridge()?.get_cpu_catalog_status?.();
      if(status?.schema_version!==1 || typeof status.active_version!=="string" ||
        typeof status.builtin_version!=="string" || !["builtin","signed_offline"].includes(status.active_source)){
        throw Error("catalog not confirmed");
      }
      const label=status.active_source==="builtin"?"内置识别库":"已验证离线库";
      $("hi-catalog-short").textContent=label+" · "+status.active_version;
      const update=status.update_source_status==="update_source_not_configured"?"在线更新源未配置":"在线更新状态未核实";
      $("hi-catalog-info").textContent="当前 "+label+" "+status.active_version+"；内置库 "+status.builtin_version+
        "。最近检查："+(validTime(status.last_check_at_ms)?time(status.last_check_at_ms):"尚未检查")+"。"+update+"。"+
        "收录范围为 Intel、AMD 的 x86/x64 处理器。硬件型号资料不代表本机实际核心映射。";
      const rollback=status.rollback_available===true?"存在已验证历史版本，当前未授权回退":"暂无可回退的已验证版本";
      $("hi-catalog-reasons").textContent=update+"；"+rollback+"。本机扫描不受影响。";
      const descriptions={update_source_not_configured:"在线更新源未配置",desktop_catalog_activation_not_enabled:"当前版本未开放导入或回退",
        no_verified_previous_version:"无可信历史版本"};
      for(const [id,key] of [["check","check_update"],["import","import_offline"],["rollback","rollback"]]){
        // This renderer has no authorized update mutation interface.
        const button=$("hi-catalog-"+id);button.disabled=true;
        button.title=descriptions[status.operations?.[key]?.reason]||"当前版本未开放此操作";
      }
      catalogReady=true;
    }catch{
      $("hi-catalog-short").textContent="识别库版本未核实";
      $("hi-catalog-info").textContent="本机扫描无需联网，型号资料暂无法核实。";
      $("hi-catalog-reasons").textContent="在线检查、导入和回退当前均不可用。";
      catalogReady=false;
    }finally{catalogPending=false;}
  }

  const normalizeBrand=value=>typeof value==="string"?value.normalize("NFKC").replace(/\((?:r|tm)\)|[™®]/gi," ").trim().replace(/\s+/g," ").toLowerCase():"";
  async function cpuArchitecture(record){
    try{
      const arch=await bridge()?.get_cpu_architecture?.();
      const physical=record?.summary?.physical_cores?.value, logical=record?.summary?.logical_processors?.value;
      const observedBrand=record?.devices?.length===1?record.devices[0]?.fields?.name?.value:null;
      if(arch?.schema_version!==2 || arch.status!=="available" || typeof arch.snapshot_id!=="string"||!arch.snapshot_id||
        !Number.isSafeInteger(physical)||!Number.isSafeInteger(logical)||
        arch.physical_count!==physical||arch.logical_count!==logical||!normalizeBrand(observedBrand)||
        normalizeBrand(observedBrand)!==normalizeBrand(arch.brand))return null;
      return arch;
    }catch{return null}
  }
  function architectureDetails(record){
    const panel=el("details",null,"hi-architecture hi-previous");
    panel.append(el("summary","查看识别依据"));
    const arch=record.architecture;
    if(!arch){panel.append(el("p","本次型号和分区信息未能与清单核对；仅显示已确认的核心数。","muted")); return panel;}
    const model=arch.model_specification||{};
    const status={matched_specification:"已收录型号资料",unknown_model:"型号待补充",outside_scope:"此处理器暂未收录",
      identity_unavailable:"处理器型号未核实",unknown_vendor:"厂商未核实"}[model.status]||"型号资料未核实";
    panel.append(el("p","Windows 独立拓扑读取："+arch.physical_count+" 核 "+arch.logical_count+" 线程 · "+(arch.source||"来源未核实")+
      "。型号和核心数量与本轮清单相符，但不是同一个原子快照。"));
    panel.append(el("p","离线型号资料："+status+(model.status==="matched_specification"?
      " · "+(model.sku||"")+" · "+(model.architecture||"")+"；规格 "+model.physical_core_count+" 核 "+model.logical_processor_count+" 线程":"")));
    panel.append(el("p","识别库版本："+(arch.catalog_version||"未核实"),"muted"));
    const conclusion={confirmed:"分区已核对",partial:"部分确认",unknown_model:"型号待补充",conflict:"信息冲突"}[arch.classification_status]||"无法确认";
    panel.append(el("p","当前结论："+conclusion+"。型号资料不是本机分区证明。"));
    if(arch.classification_status!=="conflict"&&Array.isArray(arch.sections)){
      const list=el("ul",null,"hi-partitions");
      for(const section of arch.sections.slice(0,128)){
        if(section?.status!=="confirmed"||typeof section.label!=="string")continue;
        const item=el("li"), members=Array.isArray(section.logical_processors)?section.logical_processors:[];
        item.append(el("b",section.label));
        if(members.length<=512&&members.every(m=>Number.isSafeInteger(m.group_id)&&m.group_id>=0&&Number.isSafeInteger(m.processor_number)&&m.processor_number>=0)){
          item.append(el("small",members.map(m=>m.group_id+" · "+m.processor_number).join("，")));
        }else item.append(el("small","成员范围较大或尚未核实，请前往核心分配查看。"));
        list.append(item);
      }
      if(arch.sections.length>128) list.append(el("li","其余区段请在核心分配中查看。"));
      panel.append(list);
    }
    if(arch.selection_scope!=="group0"||arch.classification_status==="conflict")
      panel.append(el("p","当前部分操作受限，请在核心分配中重新核对。","muted"));
    return panel;
  }

  function render(category, record, pending=false) {
    const ui = entries.get(category);
    ui.state.textContent = pending ? "扫描中" : !record ? "等待" :
      ({available:"已读取",partial:"部分读取",unavailable:"未读取"}[record.status] || "未核实");
    ui.row.dataset.state = pending ? "loading" : record?.status || "waiting";
    ui.brief.textContent = pending ? "正在读取当前设备…" : brief(record);
    ui.row.setAttribute("aria-busy", String(pending));
    ui.time.textContent = pending ? (record ? "扫描中 · 下方是上次结果，非本轮数据" : "正在扫描…") : record ? "本轮扫描 " + time(record.completed_at_ms) : "尚未扫描";
    if (!record || pending) return;
    const scrollTop=views.devices.scrollTop;
    const previousOpen=ui.body.querySelector(".hi-previous:not(.hi-architecture)")?.open === true;
    const architectureOpen=ui.body.querySelector(".hi-architecture")?.open === true;
    // Keep stable controls intact; if a replaced descendant owns focus,
    // move deliberately to this category's own disclosure before removal.
    if (ui.body.contains(document.activeElement)) ui.row.querySelector("summary").focus({preventScroll:true});
    ui.body.replaceChildren(recordBody(record));
    if (category === "cpu") {
      const note = el("p","上方核心计数来自 Windows 拓扑；型号规格或分区与逻辑线程映射须另行核对。","muted");
      const open = el("button","前往核心分配");
      open.type = "button";
      open.onclick = () => nav("processes")?.click();
      const evidence=architectureDetails(record);
      evidence.open=architectureOpen;
      ui.body.append(note,evidence,open);
    }
    if (record.previous) {
      const previous = el("details",null,"hi-previous");
      previous.open=previousOpen;
      previous.append(el("summary","上次扫描 " + time(record.previous.completed_at_ms) + " · 非当前数据"));
      previous.append(recordBody(record.previous));
      ui.body.append(previous);
    }
    views.devices.scrollTop=scrollTop;
  }

  for (const [category,title] of categories) {
    const row = el("details",null,"hi-row");
    row.dataset.category = category;
    const head = el("summary"), name = el("b",title),
      description = el("span","等待扫描","hi-brief"), state = el("span","等待","hi-state");
    head.append(name, description, state);
    const toolbar = el("div",null,"hi-row-toolbar"), stamp=el("span","尚未扫描","muted"),
      retry = el("button","重试此项");
    retry.type="button"; retry.setAttribute("aria-label","重新扫描"+title);
    retry.onclick = () => run([category]);
    toolbar.append(stamp,retry);
    const body = el("div",null,"hi-fields");
    row.append(head,toolbar,body); $("hi-device-list").append(row);
    entries.set(category,{row,brief:description,state,time:stamp,retry,body});
  }

  function setScanBusy(value) {
    scanning = value;
    $("hi-rescan").setAttribute("aria-disabled",String(value));
    $("hi-copy-preview").setAttribute("aria-disabled",String(value));
    for (const ui of entries.values()) ui.retry.setAttribute("aria-disabled",String(value));
  }

  async function run(selected) {
    if (scanning) return;
    started = true;
    if (!bridge()?.scan_hardware_inventory) {
      for (const category of selected) {
        const record = {category,status:"unavailable",reason:"bridge_unavailable",devices:[],summary:{}};
        states.set(category,record); render(category,record);
      }
      $("hi-progress").textContent = "当前版本尚未开放本机设备清单读取。";
      return;
    }
    setScanBusy(true);
    let count=0;
    try {
      for (const category of selected) {
        $("hi-progress").textContent = "扫描 " + (count+1) + " / " + selected.length + " · " + categories.get(category);
        render(category,states.get(category),true);
        let record;
        try {
          const response=await bridge().scan_hardware_inventory(category);
          record=response?.schema_version===1 && response.categories?.length===1 &&
            response.categories[0]?.category===category ? response.categories[0] : null;
          if (!record || !["available","partial","unavailable"].includes(record.status)) {
            record = {category,status:"unavailable",reason:response?.status==="busy"?"busy":"invalid_provider_response",devices:[],summary:{}};
          }
        } catch {
          record={category,status:"unavailable",reason:"provider_failed",devices:[],summary:{}};
        }
        if(category==="cpu"&&meaningful(record)){
          record={...record,architecture:await cpuArchitecture(record)};
          void refreshCatalog();
        }
        // Retain the latest meaningful result independently of the latest
        // attempt, so a second timeout/busy cannot erase the first success.
        if (meaningful(record.previous) && !lastFacts.has(category)) {
          lastFacts.set(category,{...record.previous,previous:null});
        }
        if (meaningful(record)) {
          lastFacts.set(category,{...record,previous:null});
        } else if (!meaningful(record.previous) && lastFacts.has(category)) {
          record={...record,previous:lastFacts.get(category)};
        }
        states.set(category,record); render(category,record);
        count++;
      }
      const responses=Array.from(states.values());
      const ok=responses.filter(item=>item.status==="available").length,
        partial=responses.filter(item=>item.status==="partial").length;
      $("hi-progress").textContent = "本机扫描 · " + ok + " 类完整，" + partial + " 类部分读取，" +
        (responses.length-ok-partial) + " 类未读取";
      const stamps=responses.map(x=>x.completed_at_ms).filter(validTime);
      $("hi-scan-time").textContent = stamps.length ? "最近扫描 " + time(Math.max(...stamps)) : "未取得可核实的扫描时间";
    } finally {
      setScanBusy(false);
    }
  }

  const staticMetrics = [
    ["cpu.total","utilization","CPU 利用率"], ["cpu.total","mean_frequency","CPU 平均频率"],
    ["cpu.package","temperature","CPU 封装温度"], ["system.thermal_zone","temperature","系统热区"],
    ["memory","utilization","内存占用"], ["board","temperature","主板温度"],
  ];
  const readingNodes=new Map();
  function currentRow(target,metric,title,source) {
    const key=target+"/"+metric;
    if (!readingNodes.has(key)) {
      const row=el("div",null,"hi-metric"), titleNode=el("b",title), value=el("strong","—"),
        details=el("small","尚未读取","muted");
      row.append(titleNode,value,details); $("hi-reading-list").append(row);
      readingNodes.set(key,{row,title:titleNode,value,details,lastValidAt:null,lastValidSource:null,
        lastUnavailableReason:target==="cpu.package"?"enhanced_provider_not_enabled":"source_not_established",
        snapshotOnly:target.startsWith("gpu")});
    }
    const entry=readingNodes.get(key); entry.title.textContent=title;
    const group=target.startsWith("cpu.")?"cpu":target.startsWith("gpu")?"gpu":"other";
    entry.row.dataset.sensorGroup=group;
    const filter=$("hi-reading-filter").value;
    entry.row.hidden=filter!=="all"&&filter!==group;
    return entry;
  }
  for (const spec of staticMetrics) currentRow(...spec);
  $("hi-reading-filter").onchange=()=>{
    const filter=$("hi-reading-filter").value;
    for(const {row} of readingNodes.values()) row.hidden=filter!=="all"&&row.dataset.sensorGroup!==filter;
  };

  function renderReadings(packet, expired=false) {
    const snapshot=packet?.sensorSnapshot, at=snapshot?.observed_at_ms;
    const fresh=!expired && snapshot?.status==="available" && validTime(at) &&
      validTime(packet?.expiresAt) && packet.expiresAt>Date.now() && at<=Date.now();
    const metrics=Array.isArray(snapshot?.metrics) ? snapshot.metrics : [];
    const usable=row=>fresh&&row?.status==="available"&&row.observed_at_ms===at&&Number.isFinite(row.value);
    const set=(ui,row,reason,timing=null)=> {
      const stamp=timing?timing.at:at, isExpired=timing?timing.expired:expired;
      const valid=timing?timing.fresh:usable(row);
      if (valid) {
        ui.lastValidAt=stamp;
        ui.lastValidSource=row.source||null;
      } else if (!isExpired) {
        if (row?.reason || reason) ui.lastUnavailableReason=row?.reason||reason;
        // The current value is always unavailable when this packet lacks
        // proof; retain the last verified timestamp for stable metric targets.
      }
      if (ui.snapshotOnly) {
        // A GPU observation index is only meaningful within this packet.
        // It may expire only if the very packet contains a valid GPU row.
        ui.lastValidAt=isExpired&&row?.status==="available"&&row.observed_at_ms===stamp&&
          Number.isFinite(row.value)?stamp:valid?stamp:null;
        ui.lastValidSource=ui.lastValidAt!==null?row?.source||null:null;
        if (!row) ui.lastUnavailableReason="not_reported";
      }
      ui.value.textContent=valid?row.value.toLocaleString(undefined,{maximumFractionDigits:1})+" "+(row.unit||""):"—";
      if (valid) {
        ui.details.textContent=(row.source||"来源未核实")+" · "+time(stamp);
      } else if (isExpired && validTime(ui.lastValidAt) && Date.now()-ui.lastValidAt>=5000) {
        ui.details.textContent="已过期 · "+time(ui.lastValidAt)+(ui.lastValidSource?" · "+ui.lastValidSource:"");
      } else {
        ui.details.textContent=reasonText(row?.reason||reason||ui.lastUnavailableReason)+
          (validTime(ui.lastValidAt)?" · 上次 "+time(ui.lastValidAt):"");
      }
    };
    for (const spec of staticMetrics) {
      const [target,metric]=spec;
      if(target==="memory"){
        const m=packet?.memoryReading, stamp=m?.observed_at_ms;
        const validStamp=validTime(stamp)&&stamp<=Date.now();
        const valid=validStamp&&stamp+5000>Date.now()&&m.status==="available"&&m.source==="windows.global_memory_status_ex"&&
          Number.isFinite(m.utilization)&&m.utilization>=0&&m.utilization<=100;
        const row=m?{status:m.status,value:m.utilization,unit:"%",reason:m.reason,source:m.source,observed_at_ms:stamp}:null;
        set(currentRow(...spec),row,m?.reason||"source_not_established",
          {at:stamp,fresh:valid,expired:validStamp&&stamp+5000<=Date.now()});
        continue;
      }
      const row=metrics.find(r=>r.target===target&&r.metric===metric);
      set(currentRow(...spec),row,target==="cpu.package"&&!row?"enhanced_provider_not_enabled":"");
    }
    const gpuRows = metrics.filter(row => /^gpu\.observation\.[1-9]\d*$/.test(row.target) &&
      ["kernel_utilization","busiest_engine_utilization"].includes(row.metric));
    const seen = new Set();
    for (const row of gpuRows) {
      const label="显卡 "+row.target.split(".").at(-1)+(row.metric==="kernel_utilization"?" · 内核占用":" · 最忙引擎");
      const key=row.target+"/"+row.metric;
      seen.add(key); set(currentRow(row.target,row.metric,label),row);
    }
    for (const [key,ui] of readingNodes) if (key.startsWith("gpu.") && !seen.has(key)) set(ui,null,"not_reported");
    if (!gpuRows.length && !Array.from(readingNodes.keys()).some(key=>key.startsWith("gpu."))) set(currentRow("gpu","utilization","显卡占用"),null,"not_reported");
    if (gpuRows.length) {
      readingNodes.get("gpu/utilization")?.row.remove();
      readingNodes.delete("gpu/utilization");
    }
    const memoryAt=packet?.memoryReading?.observed_at_ms;
    const memoryLabel=packet?.memoryReading?.status==="available"&&validTime(memoryAt)&&memoryAt<=Date.now()?
      " · 内存 "+time(memoryAt)+(memoryAt+5000<=Date.now()?" 已过期":""):"";
    $("hi-reading-time").textContent=(fresh?"共享采样 "+time(at):expired&&validTime(lastReadingAt)?
      "共享上次 "+time(lastReadingAt)+" 已过期":"共享读数待更新")+memoryLabel;
    renderHistory(fresh?packet:null);
  }

  function renderHistory(packet) {
    const figure=$("hi-history-figure"), line=$("hi-history-line"), range=$("hi-history-range");
    let points=[];
    if (packet) {
      const reducer=createMonitorCpuHistory();
      const now=Date.now();
      for (const p of (Array.isArray(packet.cpuHistory)?packet.cpuHistory.slice(-60):[])) {
        const at=p?.at;
        if (!validTime(at) || at>now || at<now-120000) continue;
        reducer.observe({cpuHistoryBasis:p.basis,expiresAt:at+5000,
          sensorSnapshot:{status:"available",observed_at_ms:at,metrics:p.metrics}},at,at);
      }
      const latest=packet.sensorSnapshot?.observed_at_ms;
      if (validTime(latest)) points=reducer.observe(packet,now,latest).points;
    }
    figure.hidden=points.length<2;
    if (points.length<2) {
      line.removeAttribute("d");
      $("hi-history-status").textContent=points.length===1?"仅一条有效读数，暂无曲线":"等待连续有效读数";
      range.textContent="";
      return;
    }
    const coords=projectMonitorCpuHistory(points);
    line.setAttribute("d",coords.map((p,i)=>(i?"L":"M")+p.x.toFixed(2)+" "+p.y.toFixed(2)).join(" "));
    $("hi-history-status").textContent=points.length+" 条 · 当前 "+points.at(-1).value.toFixed(1)+"%";
    range.textContent=time(points[0].at)+" — "+time(points.at(-1).at)+" · Windows 系统计时";
  }

  function readingsVisible() {
    return !page.hidden && window.desktopVisible!==false && !document.hidden && (!narrow.matches || tab==="readings");
  }
  function stopReadings() {
    readingActive=false; ++readingGeneration;
    clearTimeout(readingTimer); clearTimeout(readingExpiry);
    const session=readingSession;
    readingSession=null;
    if(session!==null) bridge()?.end_inventory_readings?.(session)?.catch(()=>{});
    readingPacket=null; renderReadings(null);
  }
  async function beginReadings() {
    if(!readingActive||readingHandshake||readingSession!==null||!readingsVisible())return;
    // Older bridges can read a cached snapshot but cannot lease native sensors.
    if(!bridge()?.begin_inventory_readings){readingSession=0;pollReadings();return;}
    const generation=readingGeneration, attempt={};
    readingHandshake=attempt;
    try{
      const session=await bridge().begin_inventory_readings();
      if(generation!==readingGeneration||!readingActive||!readingsVisible()){
        if(Number.isSafeInteger(session))bridge()?.end_inventory_readings?.(session)?.catch(()=>{});
        return;
      }
      if(Number.isSafeInteger(session)&&session>0){readingSession=session;pollReadings();}
    }catch{}finally{
      if(readingHandshake===attempt)readingHandshake=null;
      if(readingActive&&readingSession===null&&readingsVisible()){
        clearTimeout(readingTimer);readingTimer=setTimeout(beginReadings,generation===readingGeneration?2000:0);
      }
    }
  }
  function armReadingExpiry(packet,generation) {
    clearTimeout(readingExpiry);
    const now=Date.now(), memoryAt=packet?.memoryReading?.observed_at_ms;
    const deadlines=[packet?.expiresAt,validTime(memoryAt)?memoryAt+5000:null].filter(x=>validTime(x)&&x>now);
    if(!deadlines.length)return;
    readingExpiry=setTimeout(()=>{
      if(generation===readingGeneration&&readingActive){
        renderReadings(packet,packet?.sensorSnapshot?.status==="stale"||packet?.expiresAt<=Date.now());
        armReadingExpiry(packet,generation);
      }
    },Math.max(0,Math.min(...deadlines)-now));
  }
  async function pollReadings() {
    if (!readingActive || readingSession===null || readingInFlight || !readingsVisible()) return;
    const generation=readingGeneration; readingInFlight=true;
    try {
      const packet=await bridge().hardware_inventory_readings(readingSession===0?null:readingSession);
      if (!readingActive || generation!==readingGeneration || !readingsVisible()) return;
      if(!packet&&readingSession!==0){
        // A native hide may retire the lease before the JS visibility event.
        readingSession=null;
        return;
      }
      readingPacket=packet;
      clearTimeout(readingExpiry);
      const stamp=packet?.sensorSnapshot?.observed_at_ms;
      if (validTime(stamp)&&packet.sensorSnapshot.status==="available"&&packet.expiresAt>Date.now()) lastReadingAt=stamp;
      renderReadings(packet,packet?.sensorSnapshot?.status==="stale");
      armReadingExpiry(packet,generation);
    } catch {
      if (generation===readingGeneration && readingActive) renderReadings(null);
    } finally {
      readingInFlight=false;
      if (readingActive && readingsVisible()) {
        clearTimeout(readingTimer); readingTimer=setTimeout(readingSession===null?beginReadings:pollReadings,
          generation===readingGeneration?2000:0);
      }
    }
  }

  function syncReadings() {
    const visible=readingsVisible() && !!bridge()?.hardware_inventory_readings;
    if (visible===readingActive) return;
    if (!visible) return stopReadings();
    readingActive=true; ++readingGeneration; void beginReadings();
  }
  function syncTabRoles() {
    for (const [key,panel] of Object.entries(views)) {
      if (narrow.matches) {
        panel.setAttribute("role","tabpanel");
        panel.setAttribute("aria-labelledby","hi-tab-"+key);
      } else {
        panel.removeAttribute("role");
        panel.setAttribute("aria-labelledby","hi-"+key+"-title");
      }
    }
  }
  function selectTab(next,focus=false) {
    tab=next;
    page.dataset.tab=tab;
    for (const key of Object.keys(views)) {
      const button=$("hi-tab-"+key);
      button.setAttribute("aria-selected",String(tab===key));
      button.tabIndex=tab===key?0:-1;
      if (focus&&tab===key) button.focus();
    }
    syncTabRoles();
    syncReadings();
  }
  for (const key of Object.keys(views)) {
    const button=$("hi-tab-"+key);
    button.onclick=()=>selectTab(key);
    button.onkeydown=e=>{
      if (["ArrowRight","ArrowLeft","Home","End"].includes(e.key)) {
        e.preventDefault(); selectTab(e.key==="Home"?"devices":e.key==="End"?"readings":tab==="devices"?"readings":"devices",true);
      }
    };
  }
  selectTab("devices");
  for (const button of page.querySelectorAll("[data-hi-metric-view]")) {
    button.onclick=()=>{
      readingMode=button.dataset.hiMetricView;
      for (const item of page.querySelectorAll("[data-hi-metric-view]")) item.setAttribute("aria-pressed",String(item===button));
      $("hi-reading-list").hidden=readingMode!=="current";
      $("hi-reading-filter-label").hidden=readingMode!=="current";
      $("hi-history").hidden=readingMode!=="history";
    };
  }
  $("hi-rescan").onclick=()=>run(Array.from(categories.keys()));
  const copy=$("hi-copy-dialog");
  let copyRevision=0;
  $("hi-copy-preview").onclick=async()=>{
    if (scanning || copy.open) return;
    $("hi-copy-text").value=""; $("hi-copy-status").textContent="正在读取脱敏预览…";
    copy.showModal();
    const revision=++copyRevision;
    try {
      const packet=await bridge()?.hardware_inventory_summary_preview?.();
      if (!copy.open || revision!==copyRevision) return;
      if (packet?.schema_version!==1 || !["available","partial"].includes(packet.status)) {
        $("hi-copy-status").textContent="尚无可用于摘要的已核实信息。"; return;
      }
      const lines=[];
      for (const row of packet.categories||[]) {
        lines.push(categories.get(row.category)||"其他");
        const sets=[row.summary,...(row.devices||[])];
        for (const fields of sets) for (const [key,value] of Object.entries(fields||{})) {
          if (labels[key]&&available(value)&&!["slot_label","part_number","associated_volumes"].includes(key)
              && !(row.category==="monitors"&&key==="model"))
            lines.push("  "+labels[key]+"："+fieldValue(value)+" · "+time(value.observed_at_ms));
        }
      }
      $("hi-copy-text").value=lines.join("\n");
      $("hi-copy-status").textContent="请先核对内容，再手动复制。";
    } catch { if (copy.open && revision===copyRevision) $("hi-copy-status").textContent="无法取得摘要，请重试。"; }
  };
  $("hi-copy-text-select").onclick=()=>{
    if (!$("hi-copy-text").value) return;
    $("hi-copy-text").focus(); $("hi-copy-text").select();
    $("hi-copy-status").textContent="已选择文本，可使用 Ctrl+C 复制。";
  };
  copy.addEventListener("close",()=>{++copyRevision;$("hi-copy-text").value="";$("hi-copy-preview").focus();});
  narrow.addEventListener("change",()=>{
    if (narrow.matches && views[tab==="devices"?"readings":"devices"].contains(document.activeElement)) {
      $("hi-tab-"+tab).focus();
    }
    syncTabRoles();
    syncReadings();
  });
  document.addEventListener("visibilitychange",syncReadings);
  window.addEventListener("ppm-desktop-visibility",syncReadings);
  return {sync(){
    if (!page.hidden && !started) void run(Array.from(categories.keys()));
    if (!page.hidden && !catalogReady && !catalogPending) void refreshCatalog();
    syncReadings();
  }};
})();
