(async()=>{
  const state=window.archiveTest={};
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  const visible=id=>!!$(id).getClientRects().length;
  async function until(test,message){
    for(let n=0;n<110;n++){
      if(state.jsError)throw Error(state.jsError);
      if(!onlineBusy&&test())return;
      await new Promise(resolve=>setTimeout(resolve,40));
    }
    throw Error([message,$("online-status").textContent,$("status").textContent].join(" · "));
  }
  try{
    window.addEventListener("error",e=>{state.jsError=e.message;});
    await openTask(window.archiveFixture.task);
    window.workbenchView.show("online-search-panel");
    await until(()=>onlinePage?.total_loaded===7,"读取旧记录");
    const original=onlineSession;
    $("sq-page-check").click();
    await until(()=>onlinePage.selected_count===7,"旧记录勾选");
    $("query-history").click();
    check(visible("online-history-verify"),"缺少历史核验入口");
    $("online-history-verify").click();
    await until(()=>onlineSession!==original&&onlinePage?.selected_count===4,"核验后沿用仍匹配的勾选");
    const a=onlinePage.footprint_audit;
    check(a.excluded===3&&a.recovered===1&&a.estimated===1&&a.bounds_only===1&&a.remaining===1,
      "核验分类异常 "+JSON.stringify(a));
    check(editor.searchProducts.length===3&&editor.estimatedCount===1&&$("sq-legend").textContent.includes("估算足迹"),
      "勾选足迹应包含估算并跳过外接范围");
    check(editor.searchCenters.length===1&&$("sq-legend").textContent.includes("目录中心"),"足迹缺失时应单独标记目录中心");
    $("online-estimated").click();
    await until(()=>onlinePage.matched===1&&onlinePage.items[0].footprint_audit.status==="estimated","估算足迹筛选");
    check($("online-results").querySelector(".coverage-value").textContent.includes("估算"),"几何覆盖率未标明估算");
    $("online-results").querySelector("[data-action=locate]").click();
    check(editor.previewSource.getFeatures().length===1&&$("preview-title").textContent.includes("估算"),"估算足迹未预览");
    window.searchWorkspace.open("query");
    $("online-pending").click();
    await until(()=>onlinePage.items[0]?.footprint_audit?.status==="pending","未核验筛选");
    await until(()=>!onlineBusy,"等待单景筛选");
    const missing=onlinePage.items[0].id;
    const picked=await api(onlineBase()+"/selection?offset=0");
    await selectOnline(picked.selected_ids.filter(id=>id!==missing),false);
    await until(()=>onlinePage.selected_count===1&&editor.searchCenters.length===1,"勾选待核验单景");
    check(!editor.searchProducts.length&&visible("fit-selected")&&editor.searchSource.getFeatures()[0].getGeometry().getType()==="Point","缺足迹的单景应能定位且不可伪造足迹");
    $("fit-selected").click();
    check(editor.viewKey==="south","单景极区定位");
    $("online-results").querySelector("[data-action=preview]").click();
    check(!$("sq-detail").hidden&&$("sq-scene").textContent.includes("不计入覆盖")&&
      $("sq-scene").textContent.includes("-88°")&&editor.viewKey==="south"&&
      !editor.previewSource.getFeatures().length,"仅定位外接范围时不应生成轮廓");
    window.searchWorkspace.open("query");
    const history=$("online-history");
    history.value=original;history.dispatchEvent(new Event("change"));
    await until(()=>onlineSession===original&&onlinePage?.selected_count===7,"原检索未保留");
    $("query-history").click();
    check(visible("online-verify"),"缺少当前检索核验入口");
    $("online-submit").click();
    await until(()=>onlineSession!==original&&onlinePage?.footprint_audit?.excluded===3,"新检索自动排除非月面");
    check(!onlinePage.selected_count&&onlinePage.total_loaded===4&&history.options.length===3,"新检索应独立保存");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();void 0;
