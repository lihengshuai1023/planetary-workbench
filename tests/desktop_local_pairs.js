// Real dialogs and control previews, without submitting a production or matching job.
(async()=>{
  const t=window.archiveTest={},f=window.archiveFixture,ask=window.confirm;
  const check=(value,reason)=>{if(!value)throw Error([reason,$("an-message").textContent,$("an-count").textContent,
    $("an-skipped").textContent,$("an-dem-status").textContent,$("prod-hint").textContent].join(" / "));};
  async function wait(fn,reason){
    for(let i=0;i<100;i++){if(fn())return;await new Promise(resolve=>setTimeout(resolve,40));}
    check(false,reason);
  }
  function click(el){
    if(typeof el==="string")el=$(el);
    check(el&&!el.disabled&&el.getClientRects().length,"按钮不可见 "+el?.id);
    el.scrollIntoView({block:"nearest"});el.click();
  }
  try{
    await openTask(f.task);
    if($("workspace").dataset.view!=="production-panel"){
      if($("sidebar").hidden)click("toggle-tasks");
      click(document.querySelector('[data-section="production-panel"]'));
    }
    const ui=window.productionUI;
    await wait(()=>ui.pairSources().selected===9&&!$("prod-local-pairs").disabled,"目录未就绪");
    const mode=$("prod-mode");
    mode.value="stereo_dom";mode.dispatchEvent(new Event("change",{bubbles:true}));
    check(!$("prod-local-choice").hidden&&$("prod-sync").textContent==="用目录勾选组对"&&
      $("prod-local-route").textContent.includes("接续正射"),"多对进入立体 DEM 与 DOM 时未说明处理路径");
    mode.value="dem";mode.dispatchEvent(new Event("change",{bubbles:true}));
    const extent=$("prod-output-scope");
    check(extent.value==="images"&&extent.getClientRects().length,"保存了研究区也应默认按影像范围出图");
    extent.value="task";extent.dispatchEvent(new Event("change",{bubbles:true}));
    check(!ui.imageScope(),"明确选择裁切时应按研究区处理");
    extent.value="images";extent.dispatchEvent(new Event("change",{bubbles:true}));
    check(ui.imageScope()&&!$("prod-scope-note").hidden,"未切到整幅影像范围");
    click("prod-local-pairs");
    check($("an-scope").textContent.includes("按整幅足迹筛选"),"选对未沿用出图范围");
    check($("an-source").value==="local-selected"&&!$("an-stage-field").hidden,"应从九项勾选开始");
    const stage=$("an-local-stage");
    stage.value="camera";stage.dispatchEvent(new Event("input",{bubbles:true}));
    click("an-review");
    await wait(()=>$("an-list").rows.length===2&&!$("an-local-recommend").disabled,"应筛出 AB、BC");
    check(!$("an-list").querySelector("input")&&$("an-skipped").textContent.includes("已初始化 3"),"范围或状态错误");
    click("an-local-recommend");
    await wait(()=>!$("an-dem-visual").hidden&&!$("an-preview-send").disabled,"推荐及联合预估");
    check($("an-preview-send").textContent.includes("2 对 · 3 景"),"推荐未覆盖两对");
    async function control(){
      await wait(()=>!$("analysis-dialog").open&&$("workspace").dataset.view==="control-panel"&&
        $("cn-guide").textContent.includes("原 DEM 组合 2 对")&&!$("cn-plan").disabled,"未带入控制网");
      click("cn-plan");
      await wait(()=>$("cn-report").open&&$("cn-report").textContent.includes("计划直接匹配其中 2 对"),
        "控制网预览缺少原组合 "+$("cn-message")?.textContent);
      $("cn-report").close();
    }
    click("an-preview-control");
    await control();
    click(document.querySelector('[data-section="production-panel"]'));
    await wait(()=>!$("prod-local-pairs").disabled,"返回处理页");
    check(ui.imageScope(),"构网后丢失影像出图范围");
    extent.value="task";extent.dispatchEvent(new Event("change",{bubbles:true}));
    const filter=$("prod-input-stage");
    filter.value="camera";filter.dispatchEvent(new Event("change",{bubbles:true}));
    check($("prod-all").textContent.includes("3 景选对"),"匹配筛选未提供三景入口");
    click("prod-conditions");
    await wait(()=>$("ip-apply")?.textContent==="用 3 景选对","按条件选择没有提供多景入口");
    click("ip-apply");
    await wait(()=>!$("image-picker")&&$("analysis-dialog").open&&$("an-source").value==="processing-filter"&&
      $("an-scope").textContent.includes("匹配 3 项"),"按条件选择应仅带入三份匹配的文件");
    click("an-close");
    await wait(()=>!$("analysis-dialog").open&&!ui.pairSources().ids.length,"取消组对不应改变输入");
    click("prod-all");
    check($("an-source").value==="processing-filter"&&$("an-scope").textContent.includes("匹配 3 项")&&
      !stage.value,"处理页匹配应限制到三份相机版且不保留上次二次筛选");
    click("an-review");
    await wait(()=>$("an-list").rows.length===2&&!$("an-local-add").disabled,"按处理页筛选的范围组对");
    check($("an-count").textContent.includes("读取 3 景")&&$("an-skipped").textContent.includes("已初始化 3"),
      "错误扩大到全部勾选");
    click("an-local-add");
    await wait(()=>!$("an-dem-visual").hidden&&!$("an-preview-send").disabled,"整表加入并预估");
    check($("an-local-send").textContent.includes("2 对 · 3 景"),"共景未去重");
    window.confirm=()=>true;
    click("an-preview-send");
    await wait(()=>!$("analysis-dialog").open&&!$("prod-pair-batch").hidden,"未带入生产页");
    t.totals=$("prod-pair-totals").textContent;
    const sources=ui.pairSources();
    check(t.totals.includes("主像对 2")&&sources.ids.length===3&&f.ids.every(id=>sources.ids.includes(id)),
      "批量分组与唯一输入数不符 "+t.totals);
    check(!$("prod-trial").checked&&$("prod-start").disabled&&$("prod-queue").disabled,"不应直接运行");
    await ui.flushDraft();
    click("prod-pair-control");
    await control();
    click(document.querySelector('[data-section="production-panel"]'));
    await wait(()=>!$("prod-pair-batch").hidden,"未保留本地批量草稿");
    window.analysisUI.openLocalBatch(f.calibrated);
    click("an-review");
    await wait(()=>$("an-list").rows.length===2&&!$("an-local-add").disabled&&
      $("an-skipped").textContent.includes("已定标 3"),"仅用定标影像组对");
    click("an-local-add");
    await wait(()=>!$("an-local-control").hidden&&!$("an-local-control").disabled,"未提供相机准备");
    check($("an-local-control").textContent.includes("先准备相机"),"定标版需先准备相机");
    click("an-local-control");
    await wait(()=>!$("analysis-dialog").open&&$("prod-mode").value==="camera"&&
      $("prod-help").textContent.includes("已保留 2 对"),"相机草稿未保留组合");
    check(!$("prod-web").checked&&$("prod-start").disabled&&$("prod-queue").disabled,"相机准备不应启动联网或生产");
    await ui.flushDraft();
    t.ok=true;
  }catch(e){t.error=e.message;t.stack=e.stack;}
  finally{window.confirm=ask;t.done=true;}
})();
