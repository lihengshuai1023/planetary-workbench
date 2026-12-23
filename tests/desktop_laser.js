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
    state.ok=true;
  }catch(err){state.error=String(err);state.trace=err.stack;}
  state.done=true;
})();
