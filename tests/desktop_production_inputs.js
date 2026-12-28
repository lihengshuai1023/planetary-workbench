(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture,ui=productionUI;
  const el=k=>$("prod-"+k),path="tasks/"+f.task+"/production/draft",request=api;
  const expect=(value,msg)=>{if(!value)throw Error(msg+" / "+el("draft-note").textContent+" / "+el("hint").textContent);};
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(test,msg){
    for(let i=0;i<200;i++){if(test())return;await delay(40);}
    expect(false,msg);
  }
  function edit(e,value,type="input"){
    e.value=value;e.dispatchEvent(new Event(type,{bubbles:true}));
  }
  const mode=m=>edit(el("mode"),m,"change");
  const order=()=>Array.from(el("chosen").querySelectorAll("li>span"),s=>s.title.split("/").pop()).join();
  const two="left.tif,middle.tif",three=two+",right.tif";
  async function openSlow(){
    let release,loading=false;
    const gate=new Promise(resolve=>release=resolve);
    api=async(url,...rest)=>{
      if(url.endsWith("/production/inputs")||url.endsWith("/analysis/targets")){
        loading=true;await gate;
      }
      return request(url,...rest);
    };
    const opening=openTask(f.task);
    try{
      await wait(()=>loading,"载入任务");
      workbenchView.show("production-panel");
      mode("mosaic");edit(el("res"),"7.5");
    }finally{release();api=request;}
    await opening;await ui.flushDraft();
    const saved=await request(path);
    expect(saved.form.target===1&&saved.form.grid.image==="7.5"&&saved.form.order.length===3,"慢载入覆盖了手动格距或目标版本");
  }
  async function write(){
    mode("dem");expect(el("res").value==="10","首次 DEM 未用生产指标");
    edit(el("res"),"15");mode("stereo_dom");
    expect(el("res").value==="7.5"&&el("dem-res").value==="15","立体 DOM 格距混用");
    const tools=document.querySelector('[aria-controls="prod-tools-menu"]');
    expect(!el("terrain").getClientRects().length,"辅助工具默认应收起");
    tools.click();
    expect(el("terrain").getClientRects().length&&el("aux").getClientRects().length,"无法打开辅助工具");
    tools.dispatchEvent(new KeyboardEvent("keydown",{key:"Escape",bubbles:true}));
    expect(!el("terrain").getClientRects().length,"Esc 未收起辅助工具");
    mode("mosaic");await ui.flushDraft();
    expect(!tools.getClientRects().length,"镶嵌无需显示相机相关功能");
    expect(order()===three&&!ui.unsaved(),"三景草稿");
    expect(el("available").querySelector("button").disabled&&el("all").disabled,"全选异常文件");
    el("conditions").click();edit($("ip-q"),"bad.tif");
    await wait(()=>$("ip-count").textContent.includes("匹配 0"),"异常文件不应匹配");
    expect($("ip-apply").disabled&&$("image-picker").textContent.includes("bad.tif"),"应禁用并说明跳过的文件");
    $("image-picker").close();await wait(()=>!$("image-picker"),"关闭筛选");

    // 目录刷新已使页面变成两景；显式载入仍需更新磁盘，且写请求完成前不得显示已保存。
    workbenchView.show("input-panel");
    const row=[...$("products").children].find(r=>r.textContent.includes("right.tif"));
    row.querySelector("input[type=checkbox]").click();
    await wait(()=>!selectionPending&&catalogPage.selected===3&&order()===two,"目录保留坏文件的勾选，处理只用两景");
    expect(!el("draft-note").textContent.includes("草稿已保存"),"过早显示保存成功");
    let release,entered=false;
    const gate=new Promise(resolve=>release=resolve);
    api=async(url,method,...args)=>{
      if(url===path&&method==="PUT"){entered=true;await gate;}
      return request(url,method,...args);
    };
    try{
      $("catalog-process").click();
      await wait(()=>entered,"显式载入未触发防抖保存");
      expect(ui.unsaved()&&el("draft-note").textContent.includes("正在保存"),"请求未完成应提示保存中");
    }finally{release();api=request;}
    await wait(()=>!ui.unsaved(),"防抖保存完成");
    expect((await api(path)).form.order.length===2&&el("draft-note").textContent.includes("草稿已保存"),"仍保存为三景");

    // 在好坏混合的候选里，两种批量入口都只能追加可用项。
    el("all").click();expect(order()===three&&el("hint").textContent.includes("bad.tif"),"全选未跳过坏文件");
    const remove=()=>el("chosen").querySelector('[aria-label="移除 right.tif"]').click();
    remove();el("conditions").click();await wait(()=>!$("ip-apply").disabled,"混合候选");
    expect($("ip-count").textContent.includes("匹配 3"),"条件统计含坏文件");
    $("ip-apply").click();await wait(()=>!$("image-picker"),"追加匹配");
    expect(order()===three,"条件追加含坏文件");remove();await ui.flushDraft();
  }
  async function lateFailure(){
    const saved=await api(path);
    let release,checking=false;
    const gate=new Promise(resolve=>release=resolve);
    api=async(url,...rest)=>{
      if(url.endsWith("/raster")){checking=true;await gate;}
      return request(url,...rest);
    };
    try{
      [...el("available").querySelectorAll("button")].find(b=>b.title.endsWith("/late.tif")).click();
      el("header-check").click();
      await wait(()=>checking,"开始头部检查");await delay(500);
      expect((await api(path)).version===saved.version,"初检结束前不应覆盖草稿");
    }finally{release();api=request;}
    await wait(()=>el("raster-warning")&&!ui.unsaved(),"后到的异常项未阻止自动保存");
    expect(el("draft-save").disabled&&el("plan").disabled&&(await api(path)).version===saved.version,"异常项覆盖草稿");
    el("chosen").querySelector('[aria-label="移除 late.tif"]').click();
  }
  async function checkPlan(){
    expect(order()===two&&el("mode").value==="mosaic"&&el("res").value==="7.5","输入或影像格距变化");
    expect(!el("ortho").checked&&el("start").disabled&&!el("plan").disabled,"未检查前状态");
    api=async(url,...rest)=>{
      const data=await request(url,...rest);
      if(url.endsWith("/production/plan")){
        t.plan=data.snapshot.images.map(r=>r.path.split("/").pop()).join();
        t.res=data.snapshot.options.resolution_m;
      }
      return data;
    };
    el("ortho").click();el("plan").click();
    await wait(()=>!el("start").disabled,"实际检查未通过");
    expect(t.plan===two&&t.res===7.5,"实际检查快照不一致");
    api=request;
  }
  try{
    if(f.stage==="write")await openSlow();
    else await openTask(f.task);
    workbenchView.show("production-panel");
    if(f.stage==="write")await write();
    await checkPlan();
    if(f.stage==="read"){
      await lateFailure();
      mode("dem");expect(el("start").disabled&&el("res").value==="15","重开后 DEM 格距");
      mode("stereo_dom");edit(el("dem-res"),"13");mode("dem");
      expect(el("res").value==="13","立体 DOM 的 DEM 编辑未带回双景 DEM");
      edit(el("res"),"15");mode("mosaic");await ui.flushDraft();
    }
    t.stage=f.stage;t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  finally{api=request;t.done=true;}
})();void 0;
