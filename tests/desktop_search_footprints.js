(async()=>{
  const state=window.archiveTest={},fixture=window.archiveFixture;
  const q=selector=>document.querySelector(selector);
  const visible=element=>element?.getClientRects().length>0;
  const check=(ok,message)=>{if(!ok)throw Error(message);};
  async function until(test,message){
    for(let i=0;i<130;i++){
      if(state.jsError)throw Error(state.jsError);
      if(test())return;
      await new Promise(resolve=>setTimeout(resolve,50));
    }
    throw Error([message,$("status").textContent,$("sq-legend").textContent].join(" · "));
  }
  function bulk(id){
    if(!visible($(id)))q('[aria-controls="online-more"]').click();
    check(visible($(id))&&!$(id).disabled,"无法操作 "+id);
    $(id).click();
  }
  try{
    window.addEventListener("error",event=>{state.jsError=event.message;});
    await openTask(fixture.task);
    q("[data-section=online-search-panel]").click();
    await until(()=>onlinePage?.total_loaded===501&&!onlineBusy,"读取合成轮廓");
    const map=editor.map,region=JSON.stringify(regionDraft);
    const at=(x,y)=>editor.searchImage.getData(map.getPixelFromCoordinate([x,y]));
    let rendered=0;
    editor.searchImage.on("postrender",()=>rendered++);
    bulk("online-select-all");
    await until(()=>!onlineBusy&&editor.searchProducts.length===501&&visible($("fit-selected")),"全选 501 景");
    check(!onlinePage.footprints.length&&onlinePage.footprint_summary.available===501,"勾选足迹应按批读取");
    check(!editor.searchSource.getFeatures().length,"批量渲染不应创建逐景矢量对象");
    $("fit-selected").click();
    map.renderSync();
    await until(()=>rendered&&visible(q("#sq-legend .sq-density")),"显示足迹叠加图与图例");
    check(editor.viewKey==="south"&&ol.extent.containsExtent(map.getView().calculateExtent(map.getSize()),
      editor.searchDistribution.extent),"定位勾选须包含全部足迹");
    // 从实际渲染图层回读。西侧密集、东侧独立，中间无影像。
    state.dense=Array.from(at(-16000,75000));
    state.single=Array.from(at(16000,75000));
    check(state.dense[3]&&state.single[3]&&state.dense[0]>state.single[0]&&!at(0,75000)[3],
      "渲染结果缺少第 501 景、叠加次数不符或误填空白区");
    const view=map.getView(),fitted=view.getResolution();
    view.setCenter([16000,75000]);view.setResolution(fitted/6);
    map.renderSync();
    await until(()=>editor.searchDistribution.detail&&!q("#sq-legend .sq-density"),"放大后应显示轮廓");
    const edge=map.getPixelFromCoordinate([17800,75000]);
    check(!at(16000,75000)[3]&&[-2,-1,0,1,2].some(dx=>editor.searchImage.getData([edge[0]+dx,edge[1]])?.[3]),
      "放大后应绘制末景的边界且无热力填充");
    $("fit-selected").click();
    map.renderSync();
    await until(()=>visible(q("#sq-legend .sq-density")),"缩小恢复足迹分布");
    const source=editor.searchImage.getSource();
    $("online-next").click();
    await until(()=>!onlineBusy&&onlinePage.offset===50,"翻页");
    check(source===editor.searchImage.getSource(),"同一次选择翻页不应重建图层");
    $("online-filter").value=fixture.last;
    $("online-filter-apply").click();
    await until(()=>!onlineBusy&&onlinePage.matched===1&&q("#online-results input:checked"),"筛选最后一景");
    q("#online-results input:checked").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===500&&editor.searchProducts.length===500,
      "取消末景后刷新分布");
    map.renderSync();
    check(!at(16000,75000)[3]&&at(-16000,75000)[3],"取消末景后仍有旧足迹或其他勾选丢失");
    const ask=window.confirm;
    let question="";
    try{
      window.confirm=message=>{question=message;return false;};
      bulk("online-clear-all");
      check(question.includes("500 景")&&question.includes("筛选外")&&onlinePage.selected_count===500,
        "隐藏的 500 景应先确认，取消后保留勾选");
      window.confirm=()=>true;bulk("online-clear-all");
    }finally{window.confirm=ask;}
    await until(()=>!onlineBusy&&!onlinePage.selected_count&&!visible($("fit-selected")),"取消全选");
    check(!editor.searchImage.getSource()&&!editor.searchDistribution&&!q("#sq-legend .sq-density"),
      "取消选择后应释放分布图层并清空图例");
    q("#online-results input").click();
    await until(()=>!onlineBusy&&onlinePage.selected_count===1&&visible($("fit-selected")),"从全选切换至单景");
    check(editor.searchProducts.length===1&&editor.searchSource.getFeatures().length===1&&
      ol.extent.containsCoordinate(editor.searchSource.getExtent(),[16000,75000]),"单独勾选的真实足迹未绘制");
    check(!dirty&&JSON.stringify(regionDraft)===region,"应保留原研究区");
    state.ok=true;
  }catch(error){state.error=error.message;state.stack=error.stack;}
  state.done=true;
})();
