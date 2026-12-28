(async()=>{
  const t=window.archiveTest={},fixture=window.archiveFixture;
  const delay=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  async function wait(check,step){
    t.stage=step;
    for(let i=0;i<250;i++){
      if(check())return;
      await delay(60);
    }
    throw Error(step+" / "+["prod-error","prod-message","prod-hint","status"].map(id=>$(id).textContent).join(" / "));
  }
  async function snap(name){
    if(!fixture.snapshots)return;
    await delay(300);
    t.capture=name;
    await wait(()=>!t.capture,"界面截图 "+name);
  }
  function assert(value,label){if(!value)throw Error(label);}
  try{
    await openTask(fixture.task);
    document.querySelector("[data-section=results-panel]").click();
    await wait(()=>$("prod-runs").value===fixture.prior&&$("prod-error").textContent.includes("SHA-256"),"原片状态时间变化");
    assert(!$("prod-resume").hidden&&!$("prod-resume").disabled&&$("prod-resume").textContent==="复核输入与成果","找不到复核入口");
    await snap("prod-recheck");
    $("prod-resume").click();
    await wait(()=>$("prod-resume").hidden&&$("prod-state").textContent.includes("运行完成")&&
      !$("prod-error").textContent&&document.querySelector("#prod-results img")?.naturalWidth>0,"复核原成果并重开预览");
    document.querySelector("[data-section=production-panel]").click();
    $("prod-mode").value="stereo_dom";
    $("prod-mode").dispatchEvent(new Event("change"));
    assert(!$("prod-crop").hidden&&!$("prod-auto").hidden&&$("prod-windows").hidden,"自动窗口默认值");
    $("prod-crop-mode").value="manual";
    $("prod-crop-mode").dispatchEvent(new Event("change"));
    assert(!$("prod-windows").hidden&&$("prod-auto").hidden,"无法手动调整窗口");
    $("prod-crop-mode").value="full";
    $("prod-crop-mode").dispatchEvent(new Event("change"));
    assert($("prod-windows").hidden&&$("prod-auto").hidden,"全幅匹配窗口状态错误");
    assert($("prod-switch-mosaic")&&$("prod-source-info").textContent.includes("IMG 或 CUB")&&
      !$("prod-source-info").textContent.includes("从下方直接添加")&&$("prod-available").hidden,
      "格式不匹配时应明确指出当前要求并提供适用工序");
    $("prod-switch-mosaic").click();
    assert($("prod-mode").value==="mosaic"&&!$("prod-ortho").checked,"改为镶嵌仍需用户确认正射级别");
    assert(!$("prod-chosen").children.length,"导入后不应默认全选");
    assert($("prod-source-info").textContent.includes("尚未勾选")&&$("prod-sync").disabled&&$("prod-plan").disabled,
      "有文件但未勾选时应提示手动选择");
    document.querySelector("#prod-available button").click();
    assert(!$("prod-plan").disabled&&$("prod-sync").disabled,"本次手选一景后能检查方案且不影响目录勾选");
    assert($("prod-sync").hidden&&!$("prod-source-info").textContent.includes("尚未勾选"),"本次已选时不应引导重复勾选");
    $("prod-clear").click();
    assert($("prod-plan").disabled,"清空选择后禁用检查");
    document.querySelector("[data-section=input-panel]").click();
    $("catalog-select-all").click();
    await wait(()=>!selectionPending&&catalogPage.selected===2,"手动全选正射影像");
    await wait(()=>!$("prod-sync").disabled&&!$("prod-sync").hidden,"目录勾选后恢复载入");
    assert(!$("catalog-unlink").disabled,"未提供移除当前任务输入的入口");
    $("catalog-process").click();
    await wait(()=>!$("production-panel").hidden&&$("prod-chosen").children.length===2,"本地选择带入镶嵌");
    document.querySelector("[data-section=workflow-panel]").click();
    await wait(()=>!$("wf-route").disabled&&$("wf-route").querySelector('option[value="mosaic"]'),"规划支持已有正射镶嵌");
    $("wf-route").value="mosaic";$("wf-route").dispatchEvent(new Event("change"));
    await wait(()=>!$("workflow-plan").disabled&&$("wf-route").value==="mosaic"&&
      $("workflow-nodes").textContent.includes("已选 TIFF 2 项"),"规划区分已有正射和原片");
    document.querySelector("[data-section=production-panel]").click();
    $("prod-res").value="30";
    $("prod-res").dispatchEvent(new Event("input"));
    assert($("prod-chosen").children.length===2,"已勾选影像没有进入镶嵌输入");
    await wait(()=>!$("prod-plan").disabled&&$("prod-source-info").textContent.includes("头部已读 2"),"两景首次头部检查完成");
    $("prod-plan").click();
    await wait(()=>$("prod-hint").classList.contains("error"),"未明确正射级别时拒绝");
    assert($("prod-start").disabled,"未确认也可启动");
    $("prod-ortho").click();
    const realApi=api;
    const blocked=async message=>{
      api=async(path,...args)=>{
        const data=await realApi(path,...args);
        return path.endsWith("/production/plan")?{...data,free_bytes:1,runnable:false,blockers:[message]}:data;
      };
      try{
        $("prod-plan").click();
        await wait(()=>!$("prod-plan").disabled&&$("prod-hint").classList.contains("error"),"显示具体阻断原因");
        assert($("prod-start").disabled&&$("prod-queue").disabled,"缺项时不能运行或入队");
        return $("prod-hint").textContent;
      }finally{api=realApi;}
    };
    const disk=await blocked("工作台所在磁盘的可用空间不足");
    assert(disk.includes("空间不足")&&disk.includes("运行需预留")&&disk.includes("可用 1 B")&&disk.includes("调整研究区")&&!disk.includes("本地输入"),"空间问题误导至输入");
    const env=await blocked("所选科研环境未找到 python");
    assert(env.includes("未找到 python")&&env.includes("检查基础配置")&&!env.includes("本地输入"),"环境问题误导至输入");
    $("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"显示可用方案");
    const process=$("prod-process-detail"),inputs=$("prod-input-detail");
    assert(!process.open&&!inputs.open&&process.querySelectorAll(".prod-steps li").length&&
      document.querySelector(".prod-plan-summary").textContent.includes("景"),"检查结果应先显示摘要并保留技术详情");
    assert($("prod-hint").textContent.includes("运行需预留")&&inputs.textContent.includes("中间文件"),"区分预留空间和最终图件大小");
    await snap("prod-ready");
    process.querySelector("summary").click();
    assert(process.open&&process.querySelector(".prod-command-links button").getClientRects().length,"展开后命令应可见");
    document.querySelector(".prod-command-links button").click();
    await wait(()=>document.querySelector("#cmd-detail h2")?.textContent==="gdal_mosaic","定位镶嵌命令");
    document.querySelector("#cmd-detail .cmd-unavailable button").click();
    assert(!$("production-panel").hidden&&$("prod-mode").value==="mosaic","返回处理方案");
    $("prod-blend").value="first";
    $("prod-blend").dispatchEvent(new Event("input"));
    assert($("prod-start").disabled,"参数改变未使方案失效");
    $("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"重新检查方案");
    $("prod-start").click();
    await wait(()=>$("prod-runs").value!==fixture.prior&&$("prod-state").textContent.includes("运行完成"),"后台实际运行");
    assert(!$("results-panel").hidden&&$("production-panel").hidden,"启动后没有切换到运行与成果");
    await wait(()=>document.querySelector("#prod-results img")?.naturalWidth>0,"显示经过身份验证的预览");
    assert($("prod-results").textContent.includes("DOM.tif"),"未生成 DOM");
    assert($("prod-results").textContent.includes("首个有效值"),"未按确认参数运行");
    document.querySelector("#prod-results .prod-zoom").click();
    await wait(()=>$("prod-large").open,"查看大图");
    $("prod-large").close();
    await snap("prod-generated");
    document.querySelector("[data-register=mosaic]").click();
    await wait(()=>$("prod-message").textContent.includes("已登记"),"登记成果");
    const result=(await api("tasks/"+fixture.task+"/production/inputs")).find(i=>i.path.endsWith("/DOM.tif"));
    assert(result&&!result.selected,"不应自动勾选成果");
    const run=$("prod-runs").value;
    await openTask(fixture.other);
    assert($("prod-detail").hidden&&!$("prod-results").children.length,"跨任务残留");
    await openTask(fixture.task);
    assert(run===$("prod-runs").value&&$("prod-state").textContent.includes("运行完成"),"重开后没有恢复历史");
    window.workbenchView.showResults();
    const locate=document.querySelector("[data-locate-input=mosaic]");
    assert(locate&&!locate.disabled&&!document.querySelector("[data-register=mosaic]"),"已登记成果缺少本地入口");
    locate.click();
    await wait(()=>!$("input-panel").hidden&&products.length===1&&products[0].path===result.path,"按原运行定位登记成果");
    assert(!products[0].selected,"查看登记结果时自动勾选了输入");
    assert(document.documentElement.scrollWidth<=innerWidth+1,"页面出现横向滚动");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
