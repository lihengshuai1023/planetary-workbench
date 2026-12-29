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
    throw Error(stage+" / "+["cq-alert","cq-description","prod-hint","cq-message","rv-export-about","rv-export-note","status"].map(id=>$(id).textContent).join(" / "));
  }
  function assert(value,label){if(!value)throw Error(label);}
  function checkPending(){
    const dialog=$("cq-dialog");
    assert(["ok","back","close"].every(id=>$("cq-"+id).disabled)&&!$("cq-pending").hidden,"单项提交未锁定");
    $("cq-back").click();$("cq-close").click();
    dialog.dispatchEvent(new Event("cancel",{cancelable:true}));
    assert(dialog.open,"取消关闭了已提交的作业");
  }
  const json=data=>new Response(JSON.stringify(data),{headers:{"Content-Type":"application/json"}});
  // The real GDAL comparison is covered by test_result_view. Supply a small
  // cross-frame response to the UI without adding another production job.
  async function compareZones(){
    const original=window.fetch,run=$("prod-runs").value;
    const other=Array.from($("prod-runs").options).find(o=>o.value&&o.value!==run)?.value;
    assert(other,"缺少对照版本");
    let mapped=false;
    const peak={point:[120,120],row:1,column:2,delta:3};
    const info={common:3,lost:1,gained:2,area:6,neither:0,bias:1,rmse:2,mae:1,min:0,max:3,higher:1,lower:0,peak};
    window.fetch=async(url,options)=>{
      if(url.endsWith("/"+other+"/view/layers")){
        const reply=await original(url,options),book=await reply.json();
        for(const g of Object.values(book.grids))g.proj="alternate-test-frame";
        return json(book);
      }
      if(url.endsWith("/view/compare"))return json({...info,numeric:true,alignment:"projected_linear",
        resolution_a:30,resolution_b:30,regions:[{...info,lost:0,row:0,column:1,bounds:[0,0,3,2]},
          {common:0,gained:0,lost:1,neither:0,row:1,column:1,bounds:[0,2,3,3]}]});
      if(url.endsWith("/view/tile")){
        const d=JSON.parse(options.body);
        if(d.mode==="mapped"){
          mapped=d.peer?.run===other&&url.endsWith("/"+run+"/view/tile");
          delete d.peer;d.mode="values";options={...options,body:JSON.stringify(d)};
        }
      }
      if(url.endsWith("/view/probe")){
        const d=JSON.parse(options.body);
        if(d.peer){
          delete d.peer;
          const data=await (await original(url,{...options,body:JSON.stringify(d)})).json();
          return json({...data,peer_point:[120,120],in_common_area:false,peer_supported:false,delta:null,aligned_b:null});
        }
      }
      return original(url,options);
    };
    try{
      $("rv-versus").click();
      $("rv-run-b").value=other;
      $("rv-run-b").dispatchEvent(new Event("change"));
      await wait(()=>mapped&&q("#rv-change-info details"),"跨投影卷帘与分区差分");
      const details=q("#rv-change-info details");
      details.open=true;
      assert(details.textContent.includes("新增 2")&&details.textContent.includes("导出分区 CSV"),"缺少分区统计");
      const order=details.querySelector("select");
      order.value="lost";order.onchange();
      assert(details.querySelector("div").textContent.startsWith("2 行 2 列"),"问题区没有按覆盖损失排序");
      details.querySelector("button").click();
      await wait(()=>$("rv-compared-values").textContent.includes("孔洞"),"定位分区与区外读数");
      // 无传感器和辐射单位的镶嵌不能当作定量影像。改用同次运行的真实计数图层。
      window.fetch=original;
      const count=q('#rv-layers [data-layer$="/count"]');
      assert(count&&!q("#rv-change-info .rv-pin"),"未标明辐射单位的镶嵌不可加入多版对照");
      count.click();
      await wait(()=>$("rv-layer-b").value.endsWith("/count")&&q("#rv-change-info .rv-pin"),"两个运行的有值景数对照");
      q("#rv-change-info .rv-pin").click();
      const series=q("#rv-change-info .rv-series");
      assert(series.open&&series.textContent.includes("导出多版明细 JSON")&&q("#rv-change-info .rv-pin").disabled,"对照记录未固定或重复添加");
      const group=$("rv-series-store");
      group.open=true;
      [...group.querySelectorAll("button")].find(b=>b.textContent.includes("共同有值格")).click();
      await wait(()=>group.textContent.includes("导出共同样本统计 JSON"),"按两次实际运行的共同格统计");
      assert(group.textContent.includes("RMSE 0"),"相同输入的有值景数应一致");
      await snap("queue-compare");
      series.querySelector(".rv-summary-actions button:last-child").click();
      assert(series.hidden&&!q("#rv-change-info .rv-pin").disabled,"移出对照失败");
    }finally{
      window.fetch=original;
      if(!$("rv-compare").hidden)$("rv-versus").click();
    }
  }
  async function interruptedDelivery(){
    const original=window.fetch;
    let started=0,polls=0;
    const running={id:"offline-23",task_id:fixture.task,status:"running",percent:28,activity:"正在导出",cancellable:true};
    window.fetch=async(url,options)=>{
      // Use actual registered layers, sources and sizes for the read-only plan.
      // Only submission and the interrupted status channel are simulated.
      if(url.endsWith("/delivery_start")){
        if(++started===2)throw Error("模拟启动应答丢失");
        const {hash,plan}=JSON.parse(options.body);
        running.run=plan.groups[0].run;
        running.plan_hash=hash;
        running.choices=plan;
        running.choices.options.extras_ack=false;
        return json(running);
      }
      if(url.endsWith("/delivery_status")&&started){
        if(!polls++)throw Error("离线模拟中断");
        if(polls===2)return json(running);
        return json({...running,status:"cancelled",activity:"已取消",cancellable:false});
      }
      return original(url,options);
    };
    try{
      await wait(()=>!$("rv-export").disabled,"等待导出入口");
      $("rv-export").click();
      await wait(()=>$("rv-export-dialog").open&&!$("rv-preview-export").disabled,"核对导出选项");
      edit("rv-output",fixture.delivery);
      $("rv-inputs").click();$("rv-extras_ack").click();
      $("rv-preview-export").click();
      await wait(()=>!$("rv-export-go").disabled,"检查模拟交付");
      $("rv-export-go").click();
      await wait(()=>!$("rv-export-recheck").hidden,"轮询失败时提供原位重查");
      assert($("rv-export-note").textContent.includes(running.id)&&$("rv-preview-export").disabled&&$("rv-export-go").disabled,"状态未知仍可提交");
      $("rv-export-go").click();$("rv-export-recheck").click();
      await wait(()=>!$("rv-stop-export").hidden,"恢复原批次");
      await wait(()=>!$("rv-preview-export").disabled,"后台确认停止");
      assert(started===1&&$("rv-output").value===fixture.delivery&&$("rv-inputs").checked&&!$("rv-extras_ack").checked&&$("rv-export-go").disabled,"选项或授权恢复错误");
      $("rv-extras_ack").click();$("rv-preview-export").click();
      await wait(()=>!$("rv-export-go").disabled,"重新授权并检查交付");
      $("rv-export-go").click();
      await wait(()=>!$("rv-export-recheck").hidden,"启动应答丢失须重新确认");
      $("rv-export-recheck").click();
      await wait(()=>$("rv-export-note").textContent.includes("未查到新批次"),"区分此前批次与本次提交");
      assert($("rv-export-go").disabled&&!$("rv-extras_ack").checked,"重查后不得复用授权");
      $("rv-export-close").click();
    }finally{window.fetch=original;}
  }
  async function planarReview(){
    const x=k=>$("rv-xy-"+k);
    await wait(()=>!$("rv-xy").hidden,"平面检查入口");
    $("rv-xy").click();
    await wait(()=>!x("edit").disabled&&!x("edit").hidden,"平面检查表单");
    edit("rv-xy-mode","dependent");
    edit("rv-xy-source","合成位置");
    edit("rv-xy-source-version","test-1");
    if(!x("frame").checked)x("frame").click();
    edit("rv-xy-limit",5);
    const [left,,,top]=fixture.extent;
    for(const [i,id] of ["P1","P2"].entries()){
      if(i)x("add").click();
      const ref=120+i*5;
      const values={id,lon_deg:ref*180/Math.PI/1737400,lat_deg:120*180/Math.PI/1737400,
        sigma_xy_m:.5,column:(ref-left+i*15)/30-.5,row:(top-120)/30-.5};
      for(const [key,v] of Object.entries(values))edit("rv-xy-"+key,v);
    }
    x("save").click();
    await wait(()=>q(".xy-cells button.excess"),"两点检验与超限提示");
    const region=q(".xy-cells button.excess");
    assert(region.textContent==="2"&&q(".xy-cells").children.length===16,"检查点分区");
    region.click();
    assert(q(".xy-loc").textContent.includes("P2"),"从超限格定位到偏差最大的点");
    x("back").click();
  }
  async function retryLabels(){
    const original=window.fetch;
    window.fetch=async(url,options)=>{
      if(url.endsWith("/compute/detail"))return json({job:{run_id:queueRun},saved_steps:[{label:"测试正射"}]});
      const response=await original(url,options);
      if(!url.endsWith("/compute"))return response;
      const data=await response.json();
      queueRun=data.items[0].run_id;
      data.items=data.items.map((job,i)=>({...job,status:"failed",engine:i?"command":"production",completed:i?0:1,
        recovery:i?null:{wait:"磁盘不足，含在算预留还需 123 MiB",check_disk:true}}));
      return json(data);
    };
    let queueRun;
    try{
      $("cq-refresh").click();
      await wait(()=>all("[data-act=retry]").length===2,"两种重试入口");
      for(const [i,b] of all("[data-act=retry]").entries()){
        b.click();
        assert(b.textContent===(i?"从头重跑":"核验断点并继续")&&$("cq-ok").textContent===b.textContent,"重试含义不一致");
        assert($("cq-detail").textContent.includes(i?"单条命令":"已完成 1 步"),"缺少复用说明");
        if(!i)await wait(()=>$("cq-fields").textContent.includes("测试正射"),"核对已保存的步骤名称");
        $("cq-close").click();
      }
      assert($("cq-list").textContent.includes("还需 123 MiB"),"没有显示当前资源缺口");
      const storage=q("[data-act=storage]");
      const expected=storage.closest(".cq-row").dataset.id;
      window.fetch=original;
      storage.click();
      await wait(()=>!$("data-center").hidden&&!$("dc-space").hidden&&!$("dc-return-order").hidden,"定位空间检查");
      $("dc-return-order").click();
      await wait(()=>!$("compute-panel").hidden&&document.activeElement.closest(".cq-row")?.dataset.id===expected,
        "从空间检查返回原作业");
    }finally{window.fetch=original;}
    $("cq-refresh").click();await wait(()=>all("#cq-list [data-state=succeeded]").length===2,"恢复真实队列");
  }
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
    assert($("prod-output-scope").value==="images","有研究区也按正射覆盖并集出图");
    if(fixture.study)edit("prod-output-scope","task");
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
      checkPending();
      assert($("cq-val-priority").disabled&&$("cq-val-cpu").disabled,"加入时仍可改资源");
      await wait(()=>$("cq-title").textContent==="已加入计算队列","加入未启动项");
      assert(!$("production-panel").hidden,"自动离开原页面");
      if(i)$("cq-ok").click();
      else $("cq-close").click();
    }
    await wait(()=>all(".cq-row").length===2,"待启动项目");
    assert(document.activeElement.closest(".cq-row")?.textContent.includes("首个有效值"),"没有定位新入队项");
    assert(all("[data-state=held]").length===2,"未确认前运行");
    const original=api;
    try{
      // 仅模拟拒绝单项启动，不改变后续批量操作的范围。
      api=async(path,...rest)=>{
        if(path.endsWith("/compute/update"))throw Error("模拟拒绝启动");
        return original(path,...rest);
      };
      q("[data-act=start]").click();$("cq-ok").click();checkPending();
      await wait(()=>$("cq-alert").textContent.includes("模拟拒绝启动"),"单项提交失败");
      assert(!$("cq-back").disabled&&!$("cq-ok").disabled,"提交失败未恢复按钮");
      $("cq-back").click();
    }finally{api=original;}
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
    assert($("cq-fields").textContent.includes("回传上限")&&$("cq-fields").textContent.includes("两端版本一致"),"未列出回传和环境条件");
    await snap("node-check");
    $("cq-node-recheck").click();
    await wait(()=>$("cq-location")?.value==="isolated","复查时未保留拟用节点");
    $("cq-ok").click();
    await wait(()=>$("cq-title").textContent==="确认隔离计算范围","重新确认传输范围");
    $("cq-ok").click();
    await wait(()=>!$("cq-dialog").open&&$("cq-list").textContent.includes("本机隔离节点"),"仅保存计算位置");
    assert(all("[data-state=held]").length===2,"保存位置时自动启动");
    $("cq-config").click();
    await wait(()=>$("cq-val-parallel"),"读取本机资源设置");
    edit("cq-val-parallel",2);
    assert(!$("cq-val-protect").checked,"自动暂停应默认关闭");
    assert(!$("cq-val-adaptive").checked,"动态并发应默认关闭");
    $("cq-val-adaptive").click();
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
    await wait(()=>all("#cq-list [data-state=succeeded]").length===2,"两项任务均已完成");
    await snap("queue-finished");
    const key=q(".cq-row").dataset.id;
    q("[data-act=output]").click();
    await wait(()=>$("rv-dialog").open&&q("#rv-layers [aria-current=true]"),"直接查看排队成果");
    const run=$("prod-runs").value;
    await interruptedDelivery();
    await planarReview();
    await compareZones();
    $("rv-close").click();
    q("#results-panel [data-go=compute-panel]").click();
    await wait(()=>!$("compute-panel").hidden&&all(".cq-row").length===2,"成果回到队列");
    q("[data-act=open]").click();
    await wait(()=>!$("results-panel").hidden&&$("prod-state").textContent.includes("运行完成"),"回到运行记录");
    assert($("prod-runs").value===run,"查看成果和运行记录对应的运行不一致");
    await openTask(fixture.other);
    window.workbenchView.show("compute-panel");
    await wait(()=>$("cq-list").textContent.includes("还没有"),"切换任务");
    await openTask(fixture.task);
    window.workbenchView.show("compute-panel");
    await wait(()=>all(".cq-row").length===2,"重开队列");
    assert(q(".cq-row").dataset.id===key,"历史记录错位");
    await retryLabels();
    $("cq-config").click();
    await wait(()=>$("cq-val-protect"),"重读本机资源设置");
    assert($("cq-val-protect").checked&&$("cq-val-ram_keep_mib").value==="768","资源保护未保存");
    assert($("cq-val-adaptive").checked,"动态并发未保存");
    $("cq-close").click();
    q("[data-act=remove]").click();$("cq-ok").click();
    await wait(()=>all(".cq-row").length===1,"仅移除队列项");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
