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
    $("prod-mode").value="mosaic";
    $("prod-mode").dispatchEvent(new Event("change"));
    assert(!$("prod-chosen").children.length,"导入后不应默认全选");
    document.querySelector("[data-section=input-panel]").click();
    $("catalog-select-all").click();
    await wait(()=>!selectionPending&&catalogPage.selected===2,"手动全选正射影像");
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
    $("prod-plan").click();
    await wait(()=>$("prod-hint").classList.contains("error"),"未明确正射级别时拒绝");
    assert($("prod-start").disabled,"未确认也可启动");
    $("prod-ortho").click();
    $("prod-plan").click();
    await wait(()=>!$("prod-start").disabled,"显示可用方案");
    await snap("prod-ready");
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
    assert(document.documentElement.scrollWidth<=innerWidth+1,"页面出现横向滚动");
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  t.done=true;
})();void 0;
