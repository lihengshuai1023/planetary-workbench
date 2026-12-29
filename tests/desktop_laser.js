(async()=>{
  const f=window.archiveFixture,state=window.archiveTest={},e=k=>$("lx-"+k);
  const sleep=ms=>new Promise(r=>setTimeout(r,ms));
  const check=(v,t)=>{if(!v)throw new Error(t+" "+e("status").textContent);};
  async function until(fn,t,n=250){
    state.stage=t;
    for(let i=0;i<n;i++){
      if(fn())return;
      if(e("status").classList.contains("error"))break;
      await sleep(100);
    }
    check(false,t);
  }
  const change=(k,value)=>{e(k).value=value;e(k).dispatchEvent(new Event("input",{bubbles:true}));};
  async function capture(name){
    await sleep(350);
    if(f.snapshots){state.capture=name;await until(()=>!state.capture,"截图 "+name);}
  }
  try{
    await openTask(f.task);
    window.workbenchView.show("data-center");
    $("dc-laser").click();await until(()=>e("dialog").open&&!e("tools").inert,"读取闸门");
    change("kind","csv");change("path",f.csv);change("frame","MOON_ME_DE421");
    check(!e("online").checked,"本地不主动联网");
    if(f.nrb){e("index-files").open=true;change("nrb",f.nrb);change("index",f.index);}
    e("estimate").click();
    await until(()=>!e("estimated").hidden&&!e("tools").inert,"本地大小");
    await capture("laser-source");
    e("acquire").click();
    await until(()=>!e("groups").hidden&&!e("tools").inert&&e("metrics").textContent.includes(String(f.count)),"检查本地点表");
    check(e("map").querySelector("canvas"),"光斑底图");
    change("check",25);
    e("preview").click();
    await until(()=>!e("tools").inert&&!e("lock").hidden&&e("orbits").children.length===f.orbits,"整轨分组");
    state.stats=e("summary").textContent;
    await capture("laser-split");
    if(f.comparison){
      e("consent").click();e("compare").click();
      await until(()=>!e("tools").inert&&e("regular").hidden,"切换对照预览");
      check(!e("consent").checked&&e("freeze").disabled,"不继承常规冻结确认");
      e("compare").click();
      check(!e("regular").hidden&&e("check").value==="25"&&e("summary").textContent===state.stats,"恢复常规预览");
    }
    e("orbits").children[1].click();
    await until(()=>!e("manual").hidden&&!e("fit-track").hidden,"按轨定位");
    e("fit-track").click();change("role","omit");e("assign").click();
    await until(()=>!e("tools").inert&&e("orbits").children[1].textContent.includes("手动")&&e("orbits").children[1].textContent.includes("不使用"),"轨道调整");
    e("all").click();e("consent").click();
    check(!e("freeze").disabled,"可冻结");
    e("freeze").click();
    await until(()=>e("badge").textContent.includes("已冻结")&&!e("tools").inert,"冻结版本");
    e("close").click();await sleep(150);
    window.workbenchView.show("control-panel");$("cn-laser").click();
    await until(()=>!e("tools").inert&&e("dialog").open&&e("status").textContent.includes("已恢复"),"恢复冻结版本");
    check(e("settings").hidden&&e("lock").hidden&&e("manual").hidden,"不能再改动分组");
    state.version=e("badge").textContent;state.map=e("note").textContent;
    await capture("laser-history");
    e("close").click();
    if(f.subset){
      await openTask(f.subset);window.workbenchView.show("control-panel");$("cn-laser").click();
      await until(()=>!e("tools").inert&&e("dialog").open&&e("form").hidden===false,"新区域读取");
      e("find-local").click();
      await until(()=>!e("tools").inert&&!e("local-choices").hidden,"查找本地点集");
      check(e("local-info").textContent.includes("极区轨道"),"点集来源");
      check(e("fit").textContent==="定位研究区","按任务取点时定位研究区");
      const option=e("local-source").selectedOptions[0],name=option.textContent;
      option.textContent=name.repeat(5);
      check(e("tools").scrollWidth<=e("tools").clientWidth+2,"长任务名称不应使整个取点面板横向滚动");
      option.textContent=name;
      change("buffer",3);
      check(e("local-choices").hidden,"缓冲已变，更换候选");
      e("find-local").click();
      await until(()=>!e("tools").inert&&!e("local-choices").hidden,"缓冲重查");
      await capture("laser-reuse");
      e("reuse").click();
      await until(()=>!e("tools").inert&&e("summary").textContent.includes("沿用"),"保留整轨用途");
      check(e("settings").hidden&&e("manual").hidden&&e("badge").textContent.includes("本地复用"),"沿用版本仍可编辑");
      await capture("laser-subset");
      e("close").click();
    }
    if(f.comparison){
      await openTask(f.comparison);window.workbenchView.show("data-center");$("dc-laser").click();
      await until(()=>!e("tools").inert&&e("dialog").open&&!e("form").hidden,"单轨任务");
      change("kind","csv");change("path",f.isolated);change("frame","MOON_ME_DE421");change("buffer",60);
      e("estimate").click();
      await until(()=>!e("tools").inert&&!e("estimated").hidden,"单轨文件检查");
      e("acquire").click();
      await until(()=>!e("tools").inert&&!e("groups").hidden,"单轨点集");
      check(e("status").textContent.includes("只有一轨"),"单轨引导");
      e("compare").click();
      await until(()=>!e("tools").inert&&e("regular").hidden&&!e("lock").hidden,"单轨对照预览");
      state.comparison=e("summary").textContent;
      check(state.comparison.includes("区内高程对照1 轨 · 2 点")&&state.comparison.includes("纯缓冲轨2 轨 · 2 点")&&
        state.comparison.includes("跨界轨的缓冲点1 点"),"纯缓冲轨不计区内，跨界轨的区外点单列");
      check(!e("consent").checked&&e("freeze").disabled&&!e("legend").textContent.includes("无控制点"),"不能自动冻结或标控制缺口");
      await capture("laser-comparison");
      e("orbits").children[0].click();
      await until(()=>!e("fit-track").hidden,"查看对照轨");
      check(e("manual").hidden,"对照模式禁止逐轨改作控制");
      e("consent").click();e("freeze").click();
      await until(()=>!e("tools").inert&&e("badge").textContent.includes("已冻结"),"确认冻结对照");
      e("close").click();await sleep(100);
      $("dc-laser").click();
      await until(()=>!e("tools").inert&&e("dialog").open&&e("status").textContent.includes("已恢复"),"恢复对照分组");
      check(e("settings").hidden&&e("lock").hidden&&e("summary").textContent.includes("「成图诊断」点「检验高程」或「新建高程检验」"),"对照分组恢复和下一步");
      e("close").click();
      // Real history response; exercise the selector only, never submit production.
      await window.heightCheckUI.open({task_id:f.comparison,id:"a".repeat(32),snapshot:{title:"对照小样"}},
        {id:"dem",label:"高程模型",result:{raster:{resolution_m:10}}});
      check($("hc-role").disabled&&$("hc-role").value==="tune"&&$("hc-confirm-row").hidden&&
        !$("hc-check").disabled&&$("hc-count").textContent.includes("1 轨 · 2 个光斑"),"只能选择高程对照用途");
      await capture("laser-comparison-check");
      window.heightCheckUI.close();
    }
    state.ok=true;
  }catch(err){state.error=String(err);state.trace=err.stack;}
  state.done=true;
})();
