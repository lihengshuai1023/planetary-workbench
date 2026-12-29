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
    assert($("prod-output-scope").value==="images"&&$("prod-auto").hidden&&$("prod-windows").hidden,
      "默认按影像出图，隐藏研究区外扩参数");
    $("prod-output-scope").value="task";
    $("prod-output-scope").dispatchEvent(new Event("change"));
    assert(!$("prod-crop").hidden&&!$("prod-auto").hidden&&$("prod-windows").hidden,"按研究区裁切时的自动窗口");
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
    await wait(()=>!selectionPending&&products.length===3,"原任务的合格成果也应已自动加入");
    assert(!catalogPage.selected&&products.filter(p=>p.path.endsWith("/DOM.tif")).length===1,
      "复核不得重复加入或改变原有勾选");
    for(const [n,file] of ["left.tif","right.tif"].entries()){
      const at=products.findIndex(p=>p.path.endsWith("/"+file));
      assert(at>=0,"缺少原始输入 "+file);
      $("products").querySelectorAll("tr")[at].querySelector("input[type=checkbox]").click();
      await wait(()=>!selectionPending&&catalogPage.selected===n+1,"手动勾选原正射影像 "+file);
    }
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
    const byImage=$("prod-output-scope").value==="images";
    assert(document.querySelector(".prod-plan-summary").textContent.includes(byImage?"按影像范围出图":"按研究区裁切"),
      "方案应直接标出出图边界");
    assert(document.querySelector(".prod-grid-overview").textContent.includes("DOM")&&
      process.textContent.includes("按有效像元镶嵌"),"格网应标出最终产品，展开后可核对镶嵌局限");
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
    // WebKit can expose the dimensions a turn before dispatching load.
    await wait(()=>document.querySelector("#prod-results .prod-zoom:enabled img")?.naturalWidth>0,"显示已解码且可放大的预览");
    assert($("prod-results").textContent.includes("DOM.tif"),"未生成 DOM");
    assert($("prod-results").textContent.includes("首个有效值"),"未按确认参数运行");
    document.querySelector("#prod-results .prod-zoom").click();
    await wait(()=>$("prod-large").open&&$("prod-large-img").naturalWidth>0,"查看大图");
    assert($("prod-large-img").src===document.querySelector("#prod-results .prod-zoom img").src&&
      $("prod-large-label").textContent.includes($("prod-runs").value.slice(0,8)),"大图应对应所选运行");
    $("prod-large").close();
    await wait(()=>!$("prod-large-img").getAttribute("src"),"关闭大图释放预览");
    await snap("prod-generated");
    await wait(()=>document.querySelector("[data-locate-input=mosaic]")&&!document.querySelector("[data-register=mosaic]"),
      "新运行的完成成果自动加入本地输入");
    const run=$("prod-runs").value;
    // Two same-named mosaics are both automatically available. Catalog sort order is not a run ID.
    const mosaics=(await api("tasks/"+fixture.task+"/production/inputs")).filter(i=>i.path.endsWith("/DOM.tif"));
    assert(mosaics.length===2&&new Set(mosaics.map(i=>i.source_run)).size===2&&
      mosaics.every(i=>i.source_step==="mosaic"&&!i.selected),"同名两次成果应分别加入、保持未勾选");
    const result=mosaics.find(i=>i.source_run===run);
    assert(result,"缺少当前运行的独立镶嵌成果");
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
    const detail=document.querySelector("#products details"),confirmBefore=window.confirm;
    detail.open=true;
    const remove=[...detail.querySelectorAll("button")].find(b=>b.textContent==="从本任务移除");
    let asked=false;
    try{
      window.confirm=message=>{asked=/移除 1 项引用/.test(message);return asked;};
      remove.click();
      await wait(()=>asked&&!selectionPending&&!readingCatalog&&!products.length,"只移除这次镶嵌成果的本地引用");
    }finally{window.confirm=confirmBefore;}
    window.workbenchView.showResults();
    await wait(()=>document.querySelector("[data-register=mosaic]")?.textContent==="恢复到本地输入","返回成果直接提示移除状态");
    await openTask(fixture.other);
    await openTask(fixture.task);
    window.workbenchView.showResults();
    await wait(()=>document.querySelector("[data-register=mosaic]")?.textContent==="恢复到本地输入","重开提示移除状态");
    assert($("prod-auto-registration").hidden,"个人移除不应触发后台补登");
    const stillHere=(await api("tasks/"+fixture.task+"/production/inputs")).filter(i=>i.path.endsWith("/DOM.tif"));
    assert(stillHere.length===1&&stillHere[0].source_run!==run,"相同文件名的其他运行不受移除影响");
    document.querySelector("[data-register=mosaic]").click();
    await wait(()=>document.querySelector("[data-locate-input=mosaic]")&&!readingCatalog,"手动恢复本地输入");
    const restored=(await api("tasks/"+fixture.task+"/production/inputs")).filter(i=>i.path.endsWith("/DOM.tif"));
    assert(restored.length===2&&restored.some(i=>i.id===result.id&&i.source_run===run&&!i.selected),
      "原成果恢复后没有复用原标识或改变了勾选");
    assert(document.documentElement.scrollWidth<=innerWidth+1,"页面出现横向滚动");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
