// Only a backend-created redacted PNG can reach this preview. Save passes no image/path.
(() => {
  const $=id=>document.getElementById(id), page=$("pro-hardware"), open=$("hi-image-preview"),
    dialog=$("hi-image-dialog"), image=$("hi-image-pixels"), status=$("hi-image-status"), save=$("hi-image-save");
  if(!page||!open||!dialog)return;
  const api=()=>window.pywebview?.api;
  const available=()=>typeof api()?.preview_hardware_inventory_image==="function"
    && typeof api()?.save_hardware_inventory_image==="function"
    && typeof api()?.cancel_hardware_inventory_image==="function";
  const visible=()=>!page.hidden&&!document.hidden
    && document.documentElement.dataset.mode==="pro"&&window.desktopVisible!==false;
  let generation=0, token=null, busy=false;
  const sync=()=>{
    open.disabled=!available();
    open.title=available()?"":"当前桌面连接尚未提供脱敏截图保存";
    if(!visible()&&dialog.open)dialog.close();
  };
  function cancel(id){if(id)Promise.resolve(api()?.cancel_hardware_inventory_image?.(id)).catch(()=>{});}
  function reset(){
    ++generation; cancel(token); token=null; busy=false; save.disabled=true;
    image.hidden=true; image.removeAttribute("src");
  }
  open.onclick=async()=>{
    if(!available()||!visible()||dialog.open)return;
    reset(); dialog.showModal(); status.textContent="正在生成脱敏图片…";
    const started=generation;
    try {
      const result=await api().preview_hardware_inventory_image();
      if(!dialog.open||started!==generation||!visible()){cancel(result?.preview_id);return;}
      const uri=result?.data_uri, id=result?.preview_id;
      if(result?.status!=="ready" || typeof id!=="string" || !/^[a-f0-9]{32}$/.test(id)
         || typeof uri!=="string" || uri.length>1400000 || !/^data:image\/png;base64,[A-Za-z0-9+/]+={0,2}$/.test(uri)
         || result.width!==920 || !Number.isInteger(result.height) || result.height<64 || result.height>1500){
        cancel(id);
        status.textContent=result?.status==="busy"?"另一轮图片生成中，请稍后重试。":"尚无可用的脱敏图片。请先扫描硬件或重新预览。";
        return;
      }
      token=id;
      image.onload=()=>{
        if(generation!==started||!dialog.open||token!==id||!visible())return;
        if(image.naturalWidth!==result.width||image.naturalHeight!==result.height){
          cancel(token);token=null;image.hidden=true;image.removeAttribute("src");
          status.textContent="图片大小无法核对，未启用保存。";return;
        }
        save.disabled=false; status.textContent="请检查实际图片内容。尚未写入文件。";
      };
      image.onerror=()=>{
        if(generation!==started||token!==id)return;
        cancel(token);token=null;save.disabled=true;image.hidden=true;
        status.textContent="无法展示图片，未启用保存。";
      };
      image.src=uri;image.hidden=false;
    }catch{if(dialog.open&&generation===started)status.textContent="生成失败。请重新预览。";}
  };
  save.onclick=async()=>{
    if(!token||busy||!dialog.open||!visible())return;
    busy=true;save.disabled=true;const id=token,started=generation;status.textContent="请选择本机保存位置…";
    try{
      const result=await api().save_hardware_inventory_image(id);
      if(!dialog.open||generation!==started)return;
      const messages={exported:"已保存脱敏 PNG 图片。",cancelled:"已取消；未保存图片。",
        exists:"文件已存在，未覆盖。请关闭后重新预览并选择新文件名。",
        expired:"预览已过期，请重新预览。",busy:"另一轮保存正在处理，请稍后重新预览。",
        outcome_unknown:"保存结果未能确认，请核对所选位置。不要重复提交。",
        cleanup_unknown:"文件清理结果未能确认，请核对所选位置。不要重复提交。"};
      status.textContent=messages[result?.status]||"无法保存图片，请重新预览并选择本机普通文件夹。";
    }catch{if(dialog.open&&generation===started)status.textContent="未收到保存结果，请核对所选位置，不要重复提交。";}
    finally{if(generation===started){token=null;busy=false;}}
  };
  dialog.addEventListener("close",()=>{reset();if(visible())open.focus();});
  if(typeof MutationObserver==="function"){
    const observer=new MutationObserver(sync);observer.observe(page,{attributes:true,attributeFilter:["hidden"]});
    observer.observe(document.documentElement,{attributes:true,attributeFilter:["data-mode"]});
  }
  document.addEventListener("visibilitychange",sync);window.addEventListener("ppm-desktop-visibility",sync);
  window.addEventListener("pywebviewready",sync);
  sync();
})();
