(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const q=selector=>document.querySelector(selector);
  const visible=element=>element?.getClientRects().length>0;
  const wait=ms=>new Promise(resolve=>setTimeout(resolve,ms));
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  async function until(test,message){
    for(let n=0;n<120;n++){
      if(state.jsError)throw Error(state.jsError);
      if(test())return;
      await wait(50);
    }
    throw Error([message,$("ef-status").textContent,$("status").textContent].join(" · "));
  }
  async function capture(name){
    if(!fixture.snapshots)return;
    await wait(320);
    state.capture="search-"+name;
    await until(()=>!state.capture,"等待截图 "+name);
  }
  async function tab(name){
    const button=q('#search-bar button[data-sq-tab="'+name+'"]');
    check(visible(button),"在线检索入口不可见 "+name);
    button.click();
    await until(()=>visible($("sq-"+name))&&button.getAttribute("aria-pressed")==="true","打开 "+name);
  }
  async function filter(status,count){
    const field=$("online-effective-status");
    field.value=status;
    field.dispatchEvent(new Event("change",{bubbles:true}));
    await until(()=>!onlineBusy&&onlinePage.matched===count,"按分析状态筛选 "+status);
  }
  const hasOverlay=()=>editor.analysisGroup.getVisible()&&
    editor.analysisGroup.getLayers().getArray().some(layer=>layer.getVisible());
  const summary=()=>visible($("sq-results"))&&$("sq-results").textContent.includes("合并有效覆盖")&&
    visible(q("#sq-results button[data-scene]"))&&hasOverlay();
  try{
    window.addEventListener("error",event=>{state.jsError=event.message;});
    state.size=[innerWidth,innerHeight];
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===51&&!onlineBusy,"读取南极检索记录");
    state.search=onlineSession;
    const region=JSON.stringify(regionDraft);
    await tab("query");
    check($("online-directory").value==="auto","默认本地目录优先");
    $("online-directory-open").click();
    await until(()=>visible($("dc-directory"))&&$("dc-directory-list").textContent.includes("LROC NAC"),"读取共享目录");
    check($("dc-directory-list").textContent.includes("ShadowCam"),"双源分开管理");
    q("#dc-directory [data-go]").click();
    await until(()=>visible($("online-submit"))&&!onlineBusy,"返回检索条件");
    check(onlineSession===state.search,"打开目录不能清空检索");
    const submit=$("online-submit").getBoundingClientRect(),box=$("query-panel").getBoundingClientRect();
    check(submit.height>0&&submit.bottom<=box.bottom+1&&submit.top>=box.top,"小窗口中检索按钮不能被折叠");
    await capture("query");
    await tab("filter");
    await filter("partial",1);
    await tab("analysis");
    await until(()=>$("sq-results").textContent.includes("覆盖下限")&&hasOverlay(),"部分结果全区覆盖下限");
    check(!visible($("sq-after"))&&$("online-results").textContent.includes("部分分区"),"缺少完整结果时明确显示部分分区");
    q("#online-results [data-action=locate]").click();
    await until(()=>visible($("sq-detail"))&&editor.analysis?.visible.has("unknown0"),"单景预览区分未查区域");
    $("sq-back").click();
    await tab("filter");
    await filter("known",2);
    await capture("filter");

    $("sq-columns").click();
    const column=()=>q('#sq-column-options input[data-column="5"]');
    const angles=()=>[q("#online-table th:nth-child(5)"),q("#online-results td:nth-child(5)")];
    await until(()=>visible(column()),"显示列选项");
    const original=column().checked;
    column().click();
    await until(()=>angles().every(cell=>visible(cell)!==original),"第五列的表头与数据应一同切换");
    if(!visible(column()))$("sq-columns").click();
    column().click();
    await until(()=>angles().every(cell=>visible(cell)===original),"恢复第五列");
    if(visible(column()))$("sq-columns").click();

    $("sq-page-check").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===2&&$("sq-page-check").checked&&
      editor.searchSource.getFeatures().length===2,"全选本页应勾选两景并同步足迹");
    check(visible($("fit-selected")),"应能定位勾选的在线影像");
    await filter("partial",1);
    check(onlinePage.selected_count===2&&$("sq-selected").textContent.includes("筛选外 2"),"过滤后应保留并标记已选");
    $("sq-selected").click();
    await until(()=>visible($("sq-outside")),"下载准备提示筛选外勾选");
    $("sq-outside").click();
    await until(()=>q("#sq-picks [data-mark]")&&$("sq-picks").textContent.includes("筛选外"),"只核对筛选外勾选");
    check($("sq-picks").querySelectorAll("[data-mark]").length===2,"筛选外勾选数量错误");
    $("sq-outside").click();
    await tab("filter");
    await filter("known",2);
    $("fit-selected").click();
    check(ol.extent.containsExtent(editor.map.getView().calculateExtent(editor.map.getSize()),
      editor.searchSource.getExtent()),"勾选的足迹未完整显示");
    $("fit-region").click();
    await filter("pending",48);
    check(!$("sq-page-check").checked&&!q("#online-results input:checked"),"筛选隐藏的两景不应勾上新页");
    await tab("download");
    await until(()=>fixture.scenes.every(id=>$("sq-picks").textContent.includes(id))&&
      !$("sq-save").disabled,"下载准备应列出被筛选隐藏的两景");
    await capture("download");
    await tab("filter");
    await filter("known",2);
    await tab("analysis");
    await until(summary,"打开分析页应直接显示缓存结果与地图");
    const view=()=>JSON.stringify([editor.viewKey,editor.map.getView().getCenter(),editor.map.getView().getResolution()]);
    const before=view();
    const alpha=q("#sq-results input[type=range]");
    alpha.value="66";alpha.dispatchEvent(new Event("input"));
    check(editor.analysisGroup.getOpacity()===.66,"主图透明度没有更新");
    const valid=q("#sq-results .sq-layer-list input");
    valid.click();
    check(!editor.analysis.visible.has("valid")&&editor.analysis.visible.has("common"),"合并覆盖和重复覆盖应能独立显示");
    valid.click();

    $("ef-scope").value="selected";
    $("ef-scope").dispatchEvent(new Event("change",{bubbles:true}));
    let finished=false;
    window.addEventListener("effective-updated",()=>{finished=true;},{once:true});
    $("ef-run").click();
    await until(()=>finished&&!onlineBusy&&summary(),"分析完成后应自动展示合并覆盖和地图");
    check(before===view()&&editor.analysisGroup.getOpacity()===.66,"分析后丢失地图位置或图层透明度");
    await capture("analysis");
    q("#online-results [data-action=locate]").click();
    await until(()=>visible($("sq-detail"))&&visible($("preview-close"))&&
      editor.previewSource.getFeatures().length===1,"点击影像 ID 应同时打开详情和预览足迹");
    check(onlinePage.selected_count===2&&editor.searchSource.getFeatures().length===2,"预览不能替换勾选");
    await capture("detail");
    $("sq-back").click();
    await until(summary,"从影像详情返回分析汇总");
    check(before===view(),"返回汇总后应恢复查看单景前的范围");
    const mapToggle=()=>q('#sq-legend button[data-toggle-layer="valid"]');
    mapToggle().click();
    check(!q('#sq-results input[data-sq-layer="valid"]').checked&&!editor.analysis.visible.has("valid"),
      "图例和侧栏开关应同步");
    mapToggle().click();
    q("#sq-results button[data-scene]").click();
    await until(()=>visible($("sq-detail"))||$("effective-dialog").open,"从分析结果查看单景");
    if($("effective-dialog").open)$("ef-close").click();
    else $("sq-back").click();
    await until(summary,"查看单景后返回合并覆盖");

    // 复用上面两景的本地掩膜。只检查分区和缓存，后端禁止重新分析或下载。
    const mesh=()=>editor.map.getLayers().getArray().find(l=>l.get("name")==="effective-partitions");
    const blocks=n=>!$("ep-preview").disabled&&visible($("ep-plan"))&&
      mesh()?.getSource().getFeatures().length===n&&$("ep-pick").options.length===n;
    check($("ep-mode").value==="auto"&&!mesh(),"默认自动分区，预览前应保留原有地图");
    $("ep-mode").value="grid";
    $("ep-mode").dispatchEvent(new Event("change"));
    $("ep-preview").click();
    await until(()=>blocks(4),"2×2 等面积分区预览");
    check(["2/2","100%","有效贡献 2 景"].every(label=>$("ep-info").textContent.includes(label)),"分区内应合并两景有效覆盖");
    const pick=id=>{
      const feature=mesh().getSource().getFeatureById(id);
      const coordinate=feature.getGeometry().getInteriorPoint().getCoordinates().slice(0,2);
      editor.map.dispatchEvent({type:"singleclick",coordinate});
    };
    pick("R1C1");pick("R2C2");
    $("ep-merge").click();
    await until(()=>blocks(4)&&$("ep-note").classList.contains("sq-error"),"拒绝相隔的分块合并并保留原有预览");
    pick("R2C2");
    check($("ef-run").textContent.includes("1 块"),"点击地图选块");
    $("ep-split").click();
    await until(()=>blocks(7),"只细分选中分区");
    check($("ep-merge").disabled,"未选中相邻块时禁用合并");
    for(let i=1;i<=4;i++)pick("R1C1."+i);
    $("ep-merge").click();
    await until(()=>blocks(4)&&mesh().getSource().getFeatureById("M2"),"子块重新合并");
    $("ep-undo").click();
    await until(()=>blocks(7),"撤销合并");
    $("ep-undo").click();
    await until(()=>blocks(4)&&mesh().getSource().getFeatureById("R1C1"),"撤销细分");
    pick("R1C1");
    const runRect=$("ef-run").getBoundingClientRect();
    check(runRect.top>=box.top&&runRect.bottom<=box.bottom,"展开分区后分析按钮必须可见");
    await capture("partitions");
    finished=false;
    $("ef-force").checked=true;
    window.addEventListener("effective-updated",()=>{finished=true;},{once:true});
    $("ef-run").click();
    await until(()=>finished&&!onlineBusy&&summary()&&blocks(4),"指定分区分析后刷新本地统计");
    const report=await api(onlineBase()+"/effective");
    check(report.tile_count===1&&report.cached===2&&report.options.mode==="grid","只运行一个分区，复用两景缓存");
    check(report.retained===2&&visible($("ef-status"))&&$("ef-status").textContent.includes("保留原全区结果"),"部分重测不能覆盖原全区结果或隐藏提示");
    $("ef-force").checked=false;
    $("ep-clear").click();
    check($("ef-run").textContent==="分析有效区","取消选块后应能分析全区");
    $("ep-box").click();
    const dragBox=editor.map.getInteractions().getArray().at(-1);
    editor.map.renderSync();
    const center=editor.map.getPixelFromCoordinate(ol.extent.getCenter(mesh().getSource().getExtent()));
    const event=delta=>{
      const pixel=center.map(x=>x+delta);
      return {map:editor.map,originalEvent:{button:0},pixel,coordinate:editor.map.getCoordinateFromPixel(pixel)};
    };
    dragBox.handleDownEvent(event(-10));
    dragBox.handleDragEvent(event(10));
    dragBox.handleUpEvent(event(10));
    check($("ef-run").textContent.includes("4 块")&&$("ep-box").getAttribute("aria-pressed")==="false","框选追加相交分区并退出框选状态");
    $("ep-clear").click();
    $("ef-scope").value="all";
    $("ef-scope").dispatchEvent(new Event("change",{bubbles:true}));
    await until(()=>blocks(4)&&$("ep-info").textContent.includes("/51"),"读取全部候选的分区统计");
    pick("R1C1");
    check(visible($("ep-contributors"))&&!$("ep-contributors").disabled,"所选块可勾选贡献影像");
    $("ep-contributors").click();
    await until(()=>!onlineBusy&&blocks(4)&&onlinePage.selected_count===3&&
      $("ep-selection").textContent.includes("1 景仅部分分析"),"追加勾选本块贡献景并保留跨页选择");
    $("ep-clear").click();
    await tab("filter");
    check(!mesh(),"离开分析页应清除分区图层");
    await tab("analysis");
    await until(()=>blocks(4),"返回后恢复原分区");
    $("ep-box").click();
    check($("ep-box").getAttribute("aria-pressed")==="true","进入框选模式");
    q("[data-section=input-panel]").click();
    await until(()=>visible($("input-panel"))&&!hasOverlay()&&!visible($("sq-legend"))&&
      !editor.searchLayer.getVisible()&&!editor.previewSource.getFeatures().length,"本地输入不能残留在线足迹或有效区");
    check(!dirty&&JSON.stringify(regionDraft)===region&&!downloadManifest,"查看结果不应修改研究区或生成下载清单");
    check(!mesh()&&$("ep-box").getAttribute("aria-pressed")==="false","切换页面清除分区和框选交互");
    check(!state.jsError,state.jsError);
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
