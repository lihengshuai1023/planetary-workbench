(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const q=s=>document.querySelector(s),all=s=>Array.from(document.querySelectorAll(s));
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,stage){
    t.stage=stage;
    for(let i=0;i<350;i++){
      if(check())return;
      await delay(60);
    }
    throw Error(stage+" / "+["cq-alert","cq-description","prod-hint","cq-message","status"].map(id=>$(id).textContent).join(" / "));
  }
  function assert(value,label){if(!value)throw Error(label);}
  function edit(id,value){
    $(id).value=value;
    for(const type of ["input","change"])$(id).dispatchEvent(new Event(type,{bubbles:true}));
  }
  async function snap(name){
    await delay(250);
    for(const id of ["compute-panel","cq-dialog","cq-list","production-panel"]){
      const e=$(id);
      if(e.clientWidth)assert(e.scrollWidth<=e.clientWidth+2,name+" 横向溢出 "+id);
    }
    if(!fixture.snapshots)return;
    t.capture=name;
    await wait(()=>!t.capture,"截图 "+name);
  }
  try{
    await openTask(fixture.task);
    window.workbenchView.show("production-panel");
    edit("prod-mode","mosaic");
    window.workbenchView.show("input-panel");
    $("catalog-select-all").click();
    await wait(()=>!selectionPending&&catalogPage.selected===2,"选择两景正射影像");
    $("catalog-process").click();
    await wait(()=>!$("production-panel").hidden&&$("prod-chosen").children.length===2,"进入处理");
    edit("prod-res","30");
    $("prod-ortho").click();
    for(const [i,method] of ["mean","first"].entries()){
      edit("prod-blend",method);
      assert($("prod-queue").disabled,"改参未使加入队列失效");
      $("prod-plan").click();
      await wait(()=>!$("prod-queue").disabled,"检查方案");
      $("prod-queue").click();
      await wait(()=>$("cq-val-priority"),"计算预留");
      edit("cq-val-priority",i?2:0);
      if(!i)await snap("queue-add");
      $("cq-ok").click();
      await wait(()=>$("cq-title").textContent==="已加入计算队列","加入未启动项");
      assert(!$("production-panel").hidden,"自动离开原页面");
      if(i)$("cq-ok").click();
      else $("cq-close").click();
    }
    await wait(()=>all(".cq-row").length===2,"待启动项目");
    assert(all("[data-state=held]").length===2,"未确认前运行");
    assert($("cq-list").textContent.includes("首个有效值")&&$("cq-list").textContent.includes("有效值均值"),"缺少参数摘要");
    q("[data-act=detail]").click();
    await wait(()=>q("#cq-fields pre")?.textContent.includes("resolution_m"),"查看完整参数");
    $("cq-close").click();
    q("[data-act=edit]").click();
    await wait(()=>$("cq-val-cpu"),"项目设置");
    edit("cq-val-cpu",1);
    $("cq-ok").click();
    await wait(()=>$("cq-list").textContent.includes("1 核"),"修改预留");
    q("[data-act=location]").click();
    await wait(()=>$("cq-location"),"选择计算位置");
    assert($("cq-location").value==="local","应默认本机");
    edit("cq-location","ssh");
    assert($("cq-alias").required&&$("cq-alias").isConnected,"须指定明确的远程主机");
    edit("cq-location","isolated");
    $("cq-ok").click();
    await wait(()=>$("cq-title").textContent==="确认隔离计算范围","确认传输范围");
    assert($("cq-fields").textContent.includes("left.tif")&&$("cq-description").textContent.includes("2 个栅格"),"未列出具体输入");
    await snap("node-check");
    $("cq-ok").click();
    await wait(()=>!$("cq-dialog").open&&$("cq-list").textContent.includes("本机隔离节点"),"仅保存计算位置");
    assert(all("[data-state=held]").length===2,"保存位置时自动启动");
    $("cq-config").click();
    edit("cq-val-parallel",2);
    assert(!$("cq-val-protect").checked,"自动暂停应默认关闭");
    $("cq-val-protect").click();edit("cq-val-ram_keep_mib",768);
    await snap("queue-limits");
    $("cq-ok").click();
    await wait(()=>$("cq-host").textContent.includes("0 / 2"),"修改并发设置");
    assert(!$("cq-pressure").hidden&&$("cq-host").textContent.includes("768 MiB"),"未展示保留内存和暂停保护");
    await snap("queue-ready");
    $("cq-run").click();
    await wait(()=>$("cq-dialog").open,"预览批量操作");
    assert($("cq-title").textContent.includes("2 项"),"加入数量");
    assert($("cq-fields").textContent.includes("本机隔离节点"),"未标注传输位置");
    $("cq-ok").click();
    await wait(()=>all("[data-state=succeeded]").length===2,"两项任务均已完成");
    await snap("queue-finished");
    const key=q(".cq-row").dataset.id;
    q("[data-act=open]").click();
    await wait(()=>!$("results-panel").hidden&&$("prod-state").textContent.includes("运行完成"),"回到运行记录");
    await openTask(fixture.other);
    window.workbenchView.show("compute-panel");
    await wait(()=>$("cq-list").textContent.includes("还没有"),"切换任务");
    await openTask(fixture.task);
    window.workbenchView.show("compute-panel");
    await wait(()=>all(".cq-row").length===2,"重开队列");
    assert(q(".cq-row").dataset.id===key,"历史记录错位");
    $("cq-config").click();
    assert($("cq-val-protect").checked&&$("cq-val-ram_keep_mib").value==="768","资源保护未保存");
    $("cq-close").click();
    q("[data-act=remove]").click();$("cq-ok").click();
    await wait(()=>all(".cq-row").length===1,"仅移除队列项");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
