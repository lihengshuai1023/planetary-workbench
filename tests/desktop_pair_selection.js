(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const click=id=>$(id).click(),q=selector=>document.querySelector(selector);
  const all=selector=>Array.from(document.querySelectorAll(selector));
  const visible=el=>el?.getClientRects().length>0;
  const rows=()=>all("#an-list tr"), scenes=row=>Array.from(row.querySelectorAll(".an-scene"));
  const idOf=el=>el.textContent.match(/M\d+S/)?.[0];
  const threshold=q("#an-filter [name=min_overlap]");
  const viewport=()=>q("#an-footprint-map .ol-viewport");
  const selected=()=>all("#an-selection-list button.an-remove");
  const check=(ok,detail)=>{if(!ok)throw Error(detail);};

  async function until(check,detail){
    for(let n=0;n<180;n++){if(check())return;await wait(50);}
    throw Error(detail+"，"+$("an-message").textContent+" "+$("an-scope").textContent+" "+$("status").textContent);
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(320);state.capture=name;await until(()=>!state.capture,"等待截图");
  }
  async function count(n){
    const label=new RegExp("勾选\\s*"+n+"\\s*景");
    await until(()=>!onlineBusy&&!$("an-close").disabled&&onlinePage.selected_count===n&&
      label.test($("an-scope").textContent),"勾选数应同步为 "+n);
  }
  async function review(){
    if($("an-selected").checked)click("an-selected");
    threshold.value="30";
    threshold.dispatchEvent(new Event("input",{bubbles:true}));
    click("an-review");
    await until(()=>visible($("an-results"))&&rows().length===3&&!$("an-close").disabled,"筛选 3 对");
  }
  function verifyRows(ids){
    check(visible($("an-results"))&&threshold.value==="30"&&rows().length===3,"筛选值或结果被重置");
    for(const row of rows()){
      const lines=scenes(row);
      check(lines.length===2,"每行应显示两景");
      let matched=0;
      for(const line of lines){
        const id=idOf(line);
        check(id&&line.classList.contains("is-selected")===ids.includes(id),"单景勾选标记错误 "+line.textContent);
        if(ids.includes(id))matched++;
      }
      check(row.classList.contains("is-selected")===(matched===2)&&
        row.classList.contains("is-partial")===(matched===1),"共享影像所在行的状态错误 "+row.textContent);
    }
    check(all("#online-results input:checked").length===ids.length,"主表第一页勾选数不同步");
  }
  async function preview(ids){
    await until(()=>visible(viewport())&&visible($("an-legend"))&&
      ids.every(id=>$("an-legend").textContent.includes(id)),"地图或两景图例缺失 "+ids);
  }
  async function closePreview(){
    click("an-preview-close");
    await until(()=>!visible(viewport()),"关闭位置预览");
  }
  async function selectionList(ids){
    if(!visible($("an-selection-list")))click("an-selection-toggle");
    await until(()=>visible($("an-selection-list"))&&selected().length===ids.length&&
      ids.every(id=>$("an-selection-list").textContent.includes(id)),"跨页已勾选清单不完整 "+ids);
  }
  async function returnToPairs(){
    if(visible($("an-selection-list")))click("an-selection-toggle");
    await until(()=>!visible($("an-selection-list")),"返回像对列表");
  }
  const layerBox=name=>q("[data-layer="+name+"]");
  function mapPage(panel,enabled=true){
    q("[data-section="+panel+"]").click();
    const online=panel==="online-search-panel",local=panel==="input-panel";
    check(!$(panel).hidden&&editor.searchLayer.getVisible()===(online&&enabled)&&
      editor.catalogLayer.getVisible()===(local&&enabled)&&editor.previewLayer.getVisible()===online,
      panel+" 地图足迹图层串页或开关状态丢失");
    check(layerBox("searchLayer").closest("label").hidden===!online&&
      layerBox("catalogLayer").closest("label").hidden===!local,"图层开关与当前页面不符 "+panel);
    const canLocate=enabled&&((local&&catalogPage?.selected)||(online&&editor.searchProducts?.length));
    check($("fit-selected").hidden===!canLocate,"定位入口与当前页面或图层不符 "+panel);
  }
  function toggleLayer(name,enabled){
    click("basemap-button");
    const box=layerBox(name);
    check(visible(box)&&!box.disabled&&box.checked!==enabled,"图层开关不可用 "+name);
    box.click();
    check(editor[name].getVisible()===enabled,"手动开关未生效 "+name);
    click("basemap-button");
  }
  async function localSelection(){
    const localCount=()=>editor.catalogSource.getFeatures().length;
    const onlineCount=()=>editor.searchSource.getFeatures().length;
    mapPage("online-search-panel");
    check(onlineCount()===2,"跨页选择的在线足迹应保留");
    mapPage("input-panel");
    click("catalog-import");
    $("catalog-path").value=fixture.local;
    const submit=q("#catalog-form [type=submit]");
    $("catalog-form").requestSubmit(submit);
    await until(()=>!submit.disabled&&catalogPage?.total===3,"导入临时目录");
    if($("catalog-dialog").open)q("[data-close=catalog-dialog]").click();
    check(!catalogPage.selected&&!q("#products input:checked")&&!localCount(),"新导入的本地影像应默认不勾选");

    // 只显示一景，全选仍应包含隐藏的两景。
    $("catalog-search").value=fixture.first;
    $("catalog-search-form").requestSubmit();
    await until(()=>catalogPage.matched===1&&!$("catalog-select-all").disabled,"筛选本地影像");
    click("catalog-select-all");
    await until(()=>!selectionPending&&catalogPage.selected===3&&localCount()===3,
      "全选应显示两景本地足迹和一景检索补充足迹");
    check(q("#products input:checked")&&/检索补充\s*1/.test($("catalog-summary").textContent),
      "表格勾选或检索补充说明未更新");
    $("catalog-search").value="";
    $("catalog-search-form").requestSubmit();
    await until(()=>all("#products input:checked").length===3&&localCount()===3&&visible($("fit-selected")),
      "取消筛选后应保留全选且可定位");
    click("fit-selected");
    check(editor.viewKey==="south"&&ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),
      editor.catalogSource.getExtent()),"定位后应完整显示三景南极足迹");
    await capture("catalog-selected");

    mapPage("study-panel");
    mapPage("online-search-panel");
    toggleLayer("searchLayer",false);
    mapPage("input-panel");
    toggleLayer("catalogLayer",false);
    mapPage("study-panel");
    mapPage("online-search-panel",false);
    toggleLayer("searchLayer",true);
    mapPage("input-panel",false);
    toggleLayer("catalogLayer",true);
    check(localCount()===3&&onlineCount()===2,"隐藏图层不应清除勾选足迹");
    click("catalog-clear-all");
    await until(()=>!selectionPending&&!catalogPage.selected&&!localCount(),"取消全部本地勾选");
    check(!q("#products input:checked")&&$("fit-selected").hidden&&onlinePage.selected_count===2&&onlineCount()===2,
      "取消本地全选应清空本地标记并保留在线勾选");
  }

  try{
    state.dark=matchMedia("(prefers-color-scheme: dark)").matches;
    state.size=[innerWidth,innerHeight];
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===51&&!onlineBusy,"载入检索");
    const region=JSON.stringify(regionDraft);
    click("online-next");
    await until(()=>!onlineBusy&&onlinePage.offset===50,"翻至第二页");
    check($("online-results").textContent.includes(fixture.other),"第二页缺少预期影像");
    q("#online-results input").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1,"勾选第二页");
    click("online-prev");
    await until(()=>!onlineBusy&&onlinePage.offset===0,"返回第一页");

    click("online-pairs");
    await count(1);
    await review();
    verifyRows([]);
    rows()[0].querySelector(".an-single").click();
    await until(()=>visible(q("#an-dem-map .ol-viewport"))&&$("an-dem-summary").textContent.includes("已知缺口"),"单对预览");
    rows()[0].querySelector(".an-combine").click();
    rows()[1].querySelector(".an-combine").click();
    await until(()=>visible($("an-dem-visual"))&&$("an-dem-members").children.length===2&&
      $("an-dem-layers").textContent.includes("重复覆盖"),"多对联合预览");
    await capture("pairs-dem");
    const quality=$("an-quality");
    quality.value="signal";quality.dispatchEvent(new Event("change"));
    await until(()=>visible($("an-dem-analyze"))&&$("an-dem-layers").textContent.includes("尚未核验"),"缺失分析应单列待核验");
    click("an-complete");
    check(!$("smart-dialog").open&&$("an-dem-status").textContent.includes("先补分析"),"未分析的像对不可直接锁定");
    quality.value="texture";quality.dispatchEvent(new Event("change"));
    await until(()=>visible($("an-dem-visual"))&&!visible($("an-dem-analyze")),"恢复纹理预估");
    click("an-smart");
    check($("smart-dialog").open&&$("sm-mask").value==="texture"&&$("smart-source").textContent.includes("纹理"),"普通选片未继承像对成像要求");
    click("smart-close");
    await new Promise(resolve=>setTimeout(resolve,60));
    click("an-complete");
    check($("smart-dialog").open&&$("sm-lock").value.split(",").length===2&&$("sm-mask").value==="texture","带入锁定组合");
    click("sm-run");
    await until(()=>visible($("sm-dem-switch"))&&$("sm-dem-pair").options.length>=3,"联合补缺");
    $("sm-dem-pair").selectedIndex=1;$("sm-dem-pair").dispatchEvent(new Event("change"));
    await until(()=>$("sm-dem-label").textContent.includes("单对预计"),"智能方案单对地图");
    click("sm-dem-all");
    check(visible($("sm-stats"))&&$("sm-dem-label").textContent.includes("联合预计"),"恢复联合预估");
    click("smart-close");click("an-reset-pairs");
    check(!visible($("an-dem-pane"))&&!q("#an-list .an-combine[aria-pressed=true]"),"清空组合");
    await count(1);
    quality.value="signal";quality.dispatchEvent(new Event("change"));
    check($("an-verify").textContent.includes("3 景"),"自动核验须按景去重");
    $("an-goal").value="78";
    click("an-plan");
    await until(()=>$("smart-dialog").open&&visible($("sm-dem-switch"))&&!$("sm-run").disabled,"自动核验并计算方案");
    check($("sm-mask").value==="signal"&&$("sm-target").valueAsNumber===78&&$("sm-min_overlap").valueAsNumber===30&&
      !$("sm-only").checked&&!$("sm-lock").value,"自动组片条件不符");
    check($("sm-dem-pair").options.length>1&&$("sm-dem-label").textContent.includes("缺口"),"缺少组合或缺口");
    click("smart-close");
    await count(1);
    check($("an-verify").disabled&&$("an-verify").textContent==="已核验","已分析影像应复用");
    const pair=scenes(rows()[0]).map(idOf);
    rows()[0].querySelector("button.an-locate").click();
    await preview(pair);
    await count(1);
    await closePreview();
    verifyRows([]);

    rows()[0].querySelector("button.an-pick").click();
    await count(3);
    await preview(pair);
    verifyRows(pair);
    await capture("pairs-preview");
    click("an-to-manifest");
    await until(()=>$("batch-dialog").open&&!$("batch-save").disabled,"像对窗口进入下载清单");
    check($("batch-results").rows.length===3&&$("batch-results").textContent.includes(fixture.other),
      "保存入口应汇总所有已勾选影像");
    click("batch-start");
    await until(()=>!batchRunning&&downloadCart?.file_count===6,"仅加入三景原片和配套标签");
    check(!downloadManifest&&$("batch-close").textContent==="关闭"&&!$("batch-view").hidden,
      "加入待选后应同时保留关闭和查看清单");
    await capture("pairs-batch");
    click("batch-close");
    await until(()=>!$("batch-dialog").open&&$("analysis-dialog").open,"关闭待选后返回原像对");
    verifyRows(pair);
    click("an-to-manifest");
    await until(()=>$("batch-dialog").open&&!$("batch-save").disabled,"从像对再次打开批量选择");
    click("batch-save");
    await until(()=>!batchRunning&&!downloadBusy&&downloadManifest?.file_count===6&&
      !$("batch-dialog").open,"保存三景原片及标签并关闭批量窗口");
    check($("analysis-dialog").open&&!$("online-search-panel").hidden&&$("manifest-panel").hidden,
      "从立体像对保存后不应跳转或关闭像对窗口");
    check(!$("an-message").hidden&&$("an-message").textContent.includes("已保存下载清单"),
      "应在像对窗口内提示清单已保存");
    check([...pair,fixture.other].every(id=>downloadManifest.files.some(f=>f.filename===id+"E.cub")),
      "保存的清单应包含像对和跨页勾选的原片");
    await count(3);
    await preview(pair);
    verifyRows(pair);
    await closePreview();
    verifyRows(pair);
    await capture("pairs-shared");
    await selectionList([...pair,fixture.other]);
    await capture("pairs-selection");
    const otherRow=selected().find(b=>b.closest("tr").textContent.includes(fixture.other)).closest("tr");
    otherRow.querySelector(".an-locate").click();
    await preview([fixture.other]);
    await closePreview();

    const remove=selected().find(b=>b.closest("tr").textContent.includes(pair[0]));
    check(remove,"清单里无法取消指定影像");
    remove.click();
    await count(2);
    await selectionList([pair[1],fixture.other]);
    await returnToPairs();
    verifyRows([pair[1]]);
    await capture("pairs-partial");
    click("an-close");
    await until(()=>!$("analysis-dialog").open,"关闭分析");
    check(!dirty&&JSON.stringify(regionDraft)===region,"预览不应改动任务或研究区");
    click("online-pairs");
    await count(2);
    await selectionList([pair[1],fixture.other]);
    await returnToPairs();
    await review();
    verifyRows([pair[1]]);
    click("an-close");
    await localSelection();
    check(!dirty&&JSON.stringify(regionDraft)===region,"本地勾选或切换图层不应修改研究区");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
