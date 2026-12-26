// Chromium fixture: exact backend PNG preview and explicit save, no real capture or file writes.
const assert=require("node:assert/strict");
const path=require("node:path");
const {pathToFileURL}=require("node:url");
const {chromium}=require("playwright");
(async()=>{
 const launch=process.env.PPM_CHROMIUM_BINARY?{executablePath:process.env.PPM_CHROMIUM_BINARY}:{channel:"chrome"};
 const browser=await chromium.launch({...launch,headless:true});
 try{
  const page=await browser.newPage({viewport:{width:900,height:600},reducedMotion:"reduce"});
  const errors=[];page.on("pageerror",error=>errors.push(error.message));
  await page.addInitScript(()=>{
   const state=window.imageFixture={previews:0,saves:[],cancels:[],bad:false,hold:false};
   const token="e".repeat(32),canvas=document.createElement("canvas");canvas.width=920;canvas.height=64;
   const png=canvas.toDataURL("image/png");
   window.pywebview={api:{
    operation:async()=>({value:{Mode:"Light",Accent:"Ocean",Workspace:"normal"}}),
    plan_overview:async()=>({status:"ready",plans:[{name:"测试计划",active:true,id:"00000000-0000-4000-8000-000000000001",
      timeouts:{display:{ac:30,dc:30},sleep:{ac:60,dc:60}}}]}),
    preview_hardware_inventory_image:async()=>{
      state.previews++; const result={status:"ready",preview_id:token,width:920,height:64,data_uri:state.bad?"file:///bad":png};
      return state.hold?new Promise(resolve=>state.finish=()=>resolve(result)):result;
    },
    save_hardware_inventory_image:async(id)=>{state.saves.push([id]);return {status:"exported"};},
    cancel_hardware_inventory_image:async(id)=>{state.cancels.push(id);},
   }};
  });
  await page.goto(pathToFileURL(path.resolve(__dirname,"../../../src/web/index.html")).href);
  await page.getByRole("button",{name:"专业模式"}).click();
  const nav=name=>page.getByRole("navigation",{name:"专业模式导航"}).getByRole("button",{name,exact:true});
  await nav("硬件信息").click();
  const start=page.locator("#hi-image-preview"),dialog=page.locator("#hi-image-dialog"),save=page.locator("#hi-image-save");
  await start.click();
  await page.waitForFunction(()=>!document.querySelector("#hi-image-save").disabled);
  assert.deepEqual(await page.evaluate(()=>imageFixture.saves),[]);
  await save.click();
  await dialog.getByText("已保存脱敏 PNG 图片。",{exact:true}).waitFor();
  assert.deepEqual(await page.evaluate(()=>imageFixture.saves),[["e".repeat(32)]]);
  await dialog.getByRole("button",{name:"关闭",exact:true}).click();
  await page.evaluate(()=>imageFixture.bad=true);
  await start.click();
  await dialog.getByText(/尚无可用的脱敏图片/).waitFor();
  assert.equal(await save.isDisabled(),true);
  await dialog.getByRole("button",{name:"关闭",exact:true}).click();
  await page.evaluate(()=>{imageFixture.bad=false;imageFixture.hold=true;});
  await start.click();
  await page.waitForFunction(()=>typeof imageFixture.finish==="function");
  await dialog.getByRole("button",{name:"关闭",exact:true}).click();
  await page.evaluate(()=>imageFixture.finish());
  await page.waitForFunction(()=>imageFixture.cancels.length===2);
  assert.equal(await dialog.isHidden(),true);
  assert.equal(await save.isDisabled(),true);
  assert.deepEqual(await page.evaluate(()=>imageFixture.saves),[["e".repeat(32)]]);
  assert.deepEqual(errors,[]);
  console.log("Hardware image: exact preview, explicit save and late/unsafe rejection passed");
 } finally { await browser.close(); }
})().catch(error=>{console.error(error);process.exitCode=1;});
