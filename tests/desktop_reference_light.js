(async()=>{
  const s=window.archiveTest={},f=window.archiveFixture,o=f.opts;
  const el=key=>$("prod-"+key),d=key=>$("dt-"+key);
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  function check(ok,label){
    if(!ok)throw Error([label,el("hint").textContent,el("message").textContent,d("message").textContent].join(" | "));
  }
  const until=async(fn,label)=>{for(let i=0;i<500;i++){if(fn())return;await wait(100);}check(false,label);};
  const snap=async name=>{await wait(500);if(f.snapshots){s.capture=name;await until(()=>!s.capture,name);}};
  const update=(key,v)=>{el(key).value=v;el(key).dispatchEvent(new Event("input",{bubbles:true}));};
  try{
    await openTask(f.task);
    if(o.camera_solution)await window.productionUI.useSolution(f.ids,"ortho",o.camera_solution);
    else await window.productionUI.useSelection(f.ids,"ortho");
    await until(()=>!el("light-check").hidden,"正射检查设置");
    check(!el("ref-sun").valueAsNumber&&!el("ref-trace").valueAsNumber,"应默认关闭");
    update("res",2);update("ref-sun",1025);el("plan").click();
    await until(()=>el("hint").textContent.includes("太阳方向"),"距离范围反馈");
    check(el("light-check").open&&el("start").disabled&&document.activeElement===el("ref-sun"),"错误没有定位");
    await snap("light-invalid");
    update("res",o.resolution_m);update("ref-sun",o.sun_m||0);update("ref-trace",o.trace_m||0);
    if(o.nac_spice===false&&el("spice").checked)el("spice").click();
    if(o.confirm_calibrated&&!el("cal").checked)el("cal").click();
    el("plan").click();await until(()=>!el("start").disabled||el("hint").classList.contains("error"),"检查方案");
    check(!el("start").disabled,"检查方案未通过");
    check(el("plan-body").textContent.includes(o.sun_m?"阴影":"地形遮挡")&&el("plan-body").textContent.includes("邻域"),"未写入光照范围");
    el("light-check").scrollIntoView({block:"center"});await snap("light-params");
    el("light-off").click();check(el("start").disabled&&el("light-state").textContent==="可选","关闭未失效");
    await window.productionUI.showRun(f.solar);
    await until(()=>$("df-open"),"未带入正射结果");
    const layer=o.sun_m?"illumination":"visibility";
    const targets=document.querySelectorAll('[data-evidence$="/'+layer+'"]');
    if(!o.camera_solution)check(el("results").textContent.includes("影像附带的相机"),"未识别未绑定相机");
    check(targets.length===f.ids.length&&el("results").textContent.includes("补缺历史未核验"),"未区分参考地形来源");
    targets[0].scrollIntoView({block:"center"});await snap("light-source");
    targets[0].click();
    await until(()=>$("rv-dialog").open&&$("rv-layers").querySelector('[data-layer$="/'+layer+'"][aria-current="true"]'),"正射诊断图层");
    await wait(1350);await snap("light-reference-map");$("rv-close").click();
    $("df-open").click();await until(()=>d("dialog").open,"显示融合");
    check(d("sun-guided").disabled===!o.sun_m,"光照条件启用错误");
    if(o.sun_m)d("sun-guided").click();
    else check($("df-sun-note").textContent.includes("太阳方向距离"),"缺少获取光照图提示");
    d("blend").value="adaptive";d("blend").dispatchEvent(new Event("change",{bubbles:true}));
    d("guard-edges").click();d("check").click();
    await until(()=>!d("start").disabled,"DOM 复核方案");
    check(d("checks").textContent.includes("避让亮度突变")&&(!o.sun_m||d("checks").textContent.includes("光照")),"接缝策略");
    await snap("light-reference-plan");d("close").click();
    s.ok=true;
  }catch(e){s.error=String(e)+" "+e.stack;}finally{s.done=true;}
})();void 0;
